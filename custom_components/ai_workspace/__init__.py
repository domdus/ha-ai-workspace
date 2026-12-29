from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry, ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .agents import ClaudeAgent, CodexAgent, CursorAgent, entry_agents
from .assist_pipelines import async_remove_assist_pipeline
from .const import (
    CONF_CONTEXT_WINDOW,
    CONF_TOOLS_ON_DEMAND,
    context_window_of,
    CONF_CROSS_CHAT,
    CONF_DEFAULT_AGENT,
    CONF_MODEL_SWITCHER,
    CONF_EFFORT_SWITCHER,
    CONF_BUSY_INPUT,
    CONF_APPROVAL_NOTIFY,
    CONF_JOB_FOLLOWUP,
    CONF_PUSH_NOTIFY,
    CONF_PUSH_REPLIES,
    CONF_PUSH_JOBS,
    CONF_PUSH_APPROVALS,
    CONF_PUSH_TARGETS,
    CONF_NEW_CHAT_SUGGEST,
    CONF_NEW_CHAT_BUTTON,
    CONF_SWIPE_UNREAD,
    CONF_FALLBACK_AGENTS,
    CONF_FALLBACK_ENABLED,
    CONF_FALLBACK_RETURN,
    CONF_ENABLE_DICTATE,
    CONF_ENABLE_OVERLAY,
    CONF_ENABLE_SIDEBAR,
    CONF_ALLOW_USERS,
    ASSIST_ADMIN_TOOLS,
    ASSIST_RESTRICTED,
    ASSIST_WITHOUT_USER_ISSUE,
    CONF_ASSIST_WITHOUT_USER,
    assist_without_user_of,
    CONF_HOUSE_MAP,
    CONF_NOTES,
    CONF_SHORTEN_MCP_RESULTS,
    CONF_CHANGE_HISTORY,
    CONF_CHANGE_HISTORY_TTL_DAYS,
    CONF_APPROVAL_TIMEOUT_MINUTES,
    DEFAULT_APPROVAL_TIMEOUT_MINUTES,
    approval_timeout_minutes,
    CONF_CHECK_HOUSE,
    CONF_LOW_TOKEN,
    CONF_PROMPT_CACHE,
    CONF_TRACK_USAGE,
    CONF_SHOW_CHAT_USAGE,
    CONF_HA_USAGE_SENSORS,
    CONF_UI_THEME,
    CONF_KEEP_CHATS,
    CONF_MCP_KIND,
    CONF_TOOL_TIMEOUT,
    tool_timeout_seconds,
    CONF_SPEAK_REPLIES,
    CONF_TTS_NATURAL,
    CONF_STT_ENGINE,
    CONF_STT_FALLBACK,
    CONF_SYSTEM_PROMPT,
    CONF_TTS_ENGINE,
    DEFAULT_CHANGE_HISTORY_TTL_DAYS,
    DEFAULT_KEEP_CHATS,
    change_history_ttl_days,
    DOMAIN,
    MCP_COOLVER,
    MCP_CUSTOM,
    MCP_HA,
    MCP_HA_MCP,
    MODE_API,
    CONF_MODE,
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_API_PROVIDER,
    CONF_USE_CLAUDE_RUNTIME,
    API_ANTHROPIC,
    MODE_CLAUDE,
    MODE_CODEX,
    MODE_CURSOR,
    OVERLAY_JS,
    PANEL_ELEMENT,
    PANEL_JS,
    PANEL_URL,
    STATIC_URL,
    STT_BROWSER,
    STT_FALLBACK_AUTO,
    SUBENTRY_AGENT,
    SUBENTRY_MCP,
    SUBENTRY_USAGE,
    TOKEN_MODE_EXTREME,
    TOKEN_MODE_LIGHT,
    TOKEN_MODE_MEDIUM,
    TOKEN_MODE_OFF,
    TTS_OFF,
    token_mode_of,
    usage_device_ident,
    is_usage_sensor_unique_id,
    ui_theme_of,
)
from .discovery import async_bind_runtime, async_retry_runtime
from .http import register_views
from .mcp_config import mcp_servers_from_saved
from .mcp_resolve import async_resolve_mcp_url, infer_mcp_kind
from .models import Settings
from .panel_options import safe_area_kwargs
from . import yaml_config
from .yaml_config import YAML_STORAGE, async_apply_yaml

CONFIG_SCHEMA = yaml_config.CONFIG_SCHEMA
_LOGGER = logging.getLogger(__name__)
_PLATFORMS = [Platform.CONVERSATION, Platform.SENSOR, Platform.STT, Platform.TTS]


def _merged(entry: ConfigEntry) -> dict:
    return {**entry.data, **entry.options}


def _disabled_subentries(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    """Rows whose service device the user disabled.

    Reloads from `_listen_device_disable` when `disabled_by` changes, then
    `mcp_rows()` drops those subentries so their tools never reach the model.
    Unloading Home Assistant's MCP Server integration is a different path:
    the subentry stays, and the API provider skips local `/api/mcp` until
    `mcp_server` is loaded again.
    """
    registry = dr.async_get(hass)
    return {
        device.config_subentry_id
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
        if device.config_subentry_id and device.disabled_by is not None
    }


def mcp_rows(hass: HomeAssistant, entry: ConfigEntry) -> list[dict]:
    disabled = _disabled_subentries(hass, entry)
    found: list[dict] = []
    for sub in entry.subentries.values():
        if sub.subentry_type != SUBENTRY_MCP or sub.subentry_id in disabled:
            continue
        raw = dict(sub.data)
        name = str(raw.get("name") or sub.title or "").strip()
        url = str(raw.get("url") or "").strip()
        kind = str(raw.get(CONF_MCP_KIND) or "").strip() or infer_mcp_kind(url)
        if not name or (not url and kind == MCP_CUSTOM):
            continue
        found.append(
            {
                "name": name,
                "url": url,
                "token": str(raw.get("token") or "").strip(),
                "kind": kind,
                "primary": bool(raw.get("primary")),
                "timeout": tool_timeout_seconds(raw.get(CONF_TOOL_TIMEOUT)),
            }
        )
    if found and not any(row["primary"] for row in found):
        found[0]["primary"] = True
    return found


def _keep_chats(data: dict) -> int:
    try:
        keep = int(data.get(CONF_KEEP_CHATS, DEFAULT_KEEP_CHATS) or DEFAULT_KEEP_CHATS)
    except (TypeError, ValueError):
        keep = DEFAULT_KEEP_CHATS
    return max(1, min(keep, 500))


async def _notes_text(hass: HomeAssistant) -> str:
    from .notes import async_load_notes

    return await async_load_notes(hass)


async def _build_settings(hass: HomeAssistant, entry: ConfigEntry) -> Settings:
    data = _merged(entry)
    rows = mcp_rows(hass, entry)
    for row in rows:
        if not row["url"]:
            row["url"] = await async_resolve_mcp_url(hass, row["kind"], "", row["token"])
    primary = next((row for row in rows if row["primary"]), None)
    extras = [row for row in rows if row is not primary]
    servers = mcp_servers_from_saved(
        primary["url"] if primary else "",
        primary["token"] if primary else "",
        extras,
        primary["timeout"] if primary else None,
    )
    house_map = bool(data.get(CONF_HOUSE_MAP, False))
    notes = bool(data.get(CONF_NOTES, False))
    token = primary["token"] if primary else ""
    if house_map:
        from .house_map import mcp_server_config

        servers = {**servers, "catalog": mcp_server_config(hass)}
    if notes:
        from .notes import mcp_server_config as notes_mcp_server_config

        servers = {**servers, "notes": notes_mcp_server_config(hass)}
    kind = primary["kind"] if primary else MCP_CUSTOM
    if kind not in {MCP_HA, MCP_HA_MCP, MCP_COOLVER}:
        kind = MCP_CUSTOM
    from .voice import resolved_overlay_tts

    tts = resolved_overlay_tts(hass, str(data.get(CONF_TTS_ENGINE) or TTS_OFF).strip() or TTS_OFF)
    root = Path(hass.config.path(DOMAIN))
    return Settings(
        data_dir=root,
        workspace_dir=root / "workspace",
        state_dir=root / "cursor-state",
        cursor_api_key="",
        model="",
        mcp_kind=kind,
        mcp_token=token,
        mcp_servers=servers,
        mcp_rows=[{key: row[key] for key in ("name", "url", "kind", "primary")} for row in rows],
        enable_overlay=bool(data.get(CONF_ENABLE_OVERLAY, True)),
        enable_sidebar=bool(data.get(CONF_ENABLE_SIDEBAR, True)),
        enable_dictate=bool(data.get(CONF_ENABLE_DICTATE, True)),
        allow_users=bool(data.get(CONF_ALLOW_USERS, False)),
        assist_without_user=assist_without_user_of(data.get(CONF_ASSIST_WITHOUT_USER)),
        house_map=house_map,
        notes=notes,
        notes_text=await _notes_text(hass),
        shorten_mcp_results=bool(data.get(CONF_SHORTEN_MCP_RESULTS, True)),
        change_history=bool(data.get(CONF_CHANGE_HISTORY, True)),
        change_history_ttl_days=change_history_ttl_days(
            data.get(CONF_CHANGE_HISTORY_TTL_DAYS, DEFAULT_CHANGE_HISTORY_TTL_DAYS)
        ),
        approval_timeout_minutes=approval_timeout_minutes(
            data.get(CONF_APPROVAL_TIMEOUT_MINUTES, DEFAULT_APPROVAL_TIMEOUT_MINUTES)
        ),
        track_usage=bool(data.get(CONF_TRACK_USAGE, True)),
        show_chat_usage=bool(data.get(CONF_SHOW_CHAT_USAGE, True)),
        ha_usage_sensors=bool(data.get(CONF_HA_USAGE_SENSORS, False)),
        prompt_cache=_workspace_prompt_cache(entry, data),
        context_window=context_window_of(data.get(CONF_CONTEXT_WINDOW)),
        tools_on_demand=bool(data.get(CONF_TOOLS_ON_DEMAND, True)),
        ui_theme=ui_theme_of(data.get(CONF_UI_THEME)),
        cross_chat=bool(data.get(CONF_CROSS_CHAT, False)),
        default_agent=str(data.get(CONF_DEFAULT_AGENT) or "").strip(),
        model_switcher=bool(data.get(CONF_MODEL_SWITCHER, False)),
        effort_switcher=bool(data.get(CONF_EFFORT_SWITCHER, True)),
        busy_input=_busy_input(data.get(CONF_BUSY_INPUT)),
        approval_notify=_approval_notify(data.get(CONF_APPROVAL_NOTIFY)),
        job_followup=bool(data.get(CONF_JOB_FOLLOWUP, True)),
        push_notify=bool(data.get(CONF_PUSH_NOTIFY, True)),
        push_replies=bool(data.get(CONF_PUSH_REPLIES, True)),
        push_jobs=bool(data.get(CONF_PUSH_JOBS, True)),
        push_approvals=bool(data.get(CONF_PUSH_APPROVALS, True)),
        push_targets=_push_targets(data.get(CONF_PUSH_TARGETS)),
        new_chat_suggest=bool(data.get(CONF_NEW_CHAT_SUGGEST, True)),
        new_chat_button=bool(data.get(CONF_NEW_CHAT_BUTTON, True)),
        swipe_unread=bool(data.get(CONF_SWIPE_UNREAD, True)),
        fallback_enabled=bool(data.get(CONF_FALLBACK_ENABLED, False)),
        fallback_agents=_fallback_agents(data.get(CONF_FALLBACK_AGENTS)),
        fallback_return=_fallback_return(data.get(CONF_FALLBACK_RETURN)),
        keep_chats=_keep_chats(data),
        mode=MODE_API,
        system_prompt=str(data.get(CONF_SYSTEM_PROMPT) or "").strip(),
        stt_engine=str(data.get(CONF_STT_ENGINE) or STT_BROWSER).strip() or STT_BROWSER,
        stt_fallback=str(data.get(CONF_STT_FALLBACK) or STT_FALLBACK_AUTO).strip() or STT_FALLBACK_AUTO,
        tts_engine=tts,
        speak_replies=bool(data.get(CONF_SPEAK_REPLIES, False)) and tts != TTS_OFF,
        tts_natural=bool(data.get(CONF_TTS_NATURAL, True)),
    )


def _fallback_agents(value) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [part for part in value.split(",")]
    if not isinstance(value, (list, tuple)):
        return ()
    out: list[str] = []
    for item in value:
        key = str(item or "").strip()
        if key and key not in out:
            out.append(key)
    return tuple(out)


def _push_targets(value) -> tuple[str, ...]:
    from .push_notify import explicit_targets

    return tuple(explicit_targets(value))


def _approval_notify(value) -> str:
    from .pending_approvals import notify_mode_of

    return notify_mode_of(value)


def _busy_input(value) -> str:
    from .steer import busy_mode_of

    return busy_mode_of(value)


def _fallback_return(value) -> str:
    from .fallback import DEFAULT_RETURN, RETURN_MODES

    key = str(value or "").strip()
    return key if key in RETURN_MODES else DEFAULT_RETURN


def _one_provider(hass: HomeAssistant, settings: Settings, agent, store):
    from .api_provider import ApiProvider

    if agent.mode == MODE_CURSOR:
        return CursorAgent(agent, False, None)
    if agent.mode == MODE_CLAUDE:
        return ClaudeAgent(agent, False, None)
    if agent.mode == MODE_CODEX:
        return CodexAgent(agent, False, None)
    agent_settings = replace(
        settings,
        mode=MODE_API,
        api_provider=agent.provider,
        api_key=agent.api_key,
        api_base=agent.api_base,
        model=agent.model,
        effort=agent.effort,
        token_mode=agent.token_mode,
        prompt_cache=settings.prompt_cache,
        cache_1h=agent.cache_1h,
        check_house=agent.check_house,
        azure_api_version=agent.azure_api_version,
        agent_id=agent.id,
        agent_title=agent.title,
        allow_internet=agent.allow_internet,
    )
    return ApiProvider(hass, agent_settings, store)


def _workspace_prompt_cache(entry: ConfigEntry, data: dict) -> bool:
    if CONF_PROMPT_CACHE in data or CONF_PROMPT_CACHE in (entry.options or {}):
        return bool(data.get(CONF_PROMPT_CACHE, True))
    agents = [agent for agent in entry_agents(entry) if agent.mode not in {MODE_CURSOR, MODE_CLAUDE, MODE_CODEX}]
    if agents and all(not agent.prompt_cache for agent in agents):
        return False
    return True


def _move_tuning_to_agents(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reduce token usage and Check the house used to be workspace-wide. Copy them onto each agent once.

    Cursor agents keep the defaults: the old workspace setting never applied to them.
    """
    old = {**entry.data, **entry.options}
    if CONF_LOW_TOKEN not in old and CONF_CHECK_HOUSE not in old:
        return
    cloud = [agent for agent in entry_agents(entry) if agent.mode not in {MODE_CURSOR, MODE_CLAUDE, MODE_CODEX}]
    # Same fallbacks the old workspace setting used when only one of the two keys was saved.
    if CONF_LOW_TOKEN in old:
        mode = token_mode_of(old.get(CONF_LOW_TOKEN))
    else:
        mode = next((agent.token_mode for agent in cloud if agent.token_mode != TOKEN_MODE_OFF), TOKEN_MODE_OFF)
    if CONF_CHECK_HOUSE in old:
        check = bool(old.get(CONF_CHECK_HOUSE))
    else:
        check = not (cloud and all(not agent.check_house for agent in cloud))
    # Light used to force the check on and Medium/Extreme force it off; keep what each agent did.
    check = {TOKEN_MODE_LIGHT: True, TOKEN_MODE_MEDIUM: False, TOKEN_MODE_EXTREME: False}.get(mode, check)
    for sub in list(entry.subentries.values()):
        if sub.subentry_type != SUBENTRY_AGENT or str(sub.data.get(CONF_MODE) or "") in {MODE_CURSOR, MODE_CLAUDE, MODE_CODEX}:
            continue
        data = {**sub.data, CONF_LOW_TOKEN: mode, CONF_CHECK_HOUSE: check}
        if data != dict(sub.data):
            hass.config_entries.async_update_subentry(entry, sub, data=data)
    moved = {CONF_LOW_TOKEN, CONF_CHECK_HOUSE}
    hass.config_entries.async_update_entry(
        entry,
        data={key: value for key, value in entry.data.items() if key not in moved},
        options={key: value for key, value in entry.options.items() if key not in moved},
    )
    _LOGGER.info("Moved Reduce token usage (%s) and Check the house (%s) onto each agent", mode, check)


def _keep_assist_without_user(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """1.6.7: "Assist without a user". Installs from before keep what they had, and are told once.

    Before 1.6.7 every Assist turn without a signed-in person (voice satellite, conversation.process
    from an automation) got the administrator's tools. New installs start restricted; an existing one
    gets "admin_tools" written once, so its voice satellites keep working, plus a repair notice that
    offers to restrict it. Choosing restricted (here or in the options) removes the notice.
    """
    from homeassistant.helpers import issue_registry as ir

    current = {**entry.data, **entry.options}
    if CONF_ASSIST_WITHOUT_USER not in current:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_ASSIST_WITHOUT_USER: ASSIST_ADMIN_TOOLS}
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            ASSIST_WITHOUT_USER_ISSUE,
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ASSIST_WITHOUT_USER_ISSUE,
        )
        _LOGGER.warning(
            "Assist without a signed-in user keeps the administrator's tools as before 1.6.7. "
            "Review it under Settings → Repairs or in the AI Workspace options (Assist without a user)"
        )
        return
    if assist_without_user_of(current.get(CONF_ASSIST_WITHOUT_USER)) == ASSIST_RESTRICTED:
        ir.async_delete_issue(hass, DOMAIN, ASSIST_WITHOUT_USER_ISSUE)


_TUNING_SIMPLE = "agent_tuning_simple"


def _migrate_unified_claude_agent(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """One Claude (Anthropic) provider row; runtime SDK agents keep mode=claude on that provider."""
    for sub in list(entry.subentries.values()):
        if sub.subentry_type != SUBENTRY_AGENT:
            continue
        data = dict(sub.data)
        prov = str(data.get(CONF_API_PROVIDER) or "")
        mode = str(data.get(CONF_MODE) or "")
        changed = False
        if prov == MODE_CLAUDE or (mode == MODE_CLAUDE and prov != API_ANTHROPIC):
            data[CONF_API_PROVIDER] = API_ANTHROPIC
            data[CONF_MODE] = MODE_CLAUDE
            data[CONF_USE_CLAUDE_RUNTIME] = True
            data[CONF_API_KEY] = ""
            data[CONF_API_BASE] = ""
            changed = True
        elif prov == API_ANTHROPIC and mode == MODE_CLAUDE and not data.get(CONF_USE_CLAUDE_RUNTIME):
            data[CONF_USE_CLAUDE_RUNTIME] = True
            changed = True
        if changed:
            hass.config_entries.async_update_subentry(entry, sub, data=data)


def _simplify_agent_tuning(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """1.5: Look at Home Assistant first is always on and no longer on the agent form. Clear old choices once.

    A YAML agent can still set check_house; YAML is applied again on every start.
    """
    if entry.data.get(_TUNING_SIMPLE):
        return
    for sub in list(entry.subentries.values()):
        if sub.subentry_type != SUBENTRY_AGENT or CONF_CHECK_HOUSE not in sub.data:
            continue
        data = {key: value for key, value in sub.data.items() if key != CONF_CHECK_HOUSE}
        hass.config_entries.async_update_subentry(entry, sub, data=data)
    hass.config_entries.async_update_entry(entry, data={**entry.data, _TUNING_SIMPLE: True})


def _ensure_usage_subentry(hass: HomeAssistant, entry: ConfigEntry) -> str | None:
    """Nest workspace sensors under a Usage subentry so HA does not use the leftover-devices heading."""
    for sub in entry.subentries.values():
        if sub.subentry_type == SUBENTRY_USAGE:
            return sub.subentry_id
    sub = ConfigSubentry(
        data=MappingProxyType({}),
        subentry_type=SUBENTRY_USAGE,
        title="Usage",
        unique_id="usage",
    )
    hass.config_entries.async_add_subentry(entry, sub)
    return sub.subentry_id


def _remove_ha_usage_sensors(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop usage sensors, the Usage device, and its subentry when the option is off."""
    entities = er.async_get(hass)
    for row in list(er.async_entries_for_config_entry(entities, entry.entry_id)):
        if row.domain != "sensor" or row.platform != DOMAIN:
            continue
        if not is_usage_sensor_unique_id(row.unique_id):
            continue
        entities.async_remove(row.entity_id)
    registry = dr.async_get(hass)
    usage_ident = (DOMAIN, usage_device_ident(entry.entry_id))
    for device in list(dr.async_entries_for_config_entry(registry, entry.entry_id)):
        if usage_ident in device.identifiers:
            registry.async_remove_device(device.id)
    sub_id = next((sub.subentry_id for sub in entry.subentries.values() if sub.subentry_type == SUBENTRY_USAGE), None)
    if not sub_id:
        return
    remover = getattr(hass.config_entries, "async_remove_subentry", None)
    if not callable(remover):
        return
    try:
        remover(entry, sub_id, reload_after=False)
    except TypeError:
        remover(entry, sub_id)


def _sync_subentry_devices(hass: HomeAssistant, entry: ConfigEntry, *, ha_usage_sensors: bool) -> None:
    """One service device per connection and agent row, so each row can be disabled on its own."""
    if ha_usage_sensors:
        _ensure_usage_subentry(hass, entry)
    else:
        _remove_ha_usage_sensors(hass, entry)
    registry = dr.async_get(hass)
    wanted: set[str] = set()
    usage_ident = (DOMAIN, usage_device_ident(entry.entry_id))
    for sub in entry.subentries.values():
        if sub.subentry_type == SUBENTRY_MCP:
            ident, model, name = f"mcp:{sub.subentry_id}", "Connection", str(sub.title or "Connection")
        elif sub.subentry_type == SUBENTRY_AGENT:
            ident, model, name = f"agent:{agent_device_key(sub)}", "Agent", str(sub.title or "Agent")
        elif sub.subentry_type == SUBENTRY_USAGE:
            if not ha_usage_sensors:
                continue
            ident, model, name = usage_device_ident(entry.entry_id), "Usage", "AI Workspace"
        else:
            continue
        wanted.add(sub.subentry_id)
        identifiers = {(DOMAIN, ident)}
        existing = next(
            (
                device
                for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
                if identifiers & set(device.identifiers)
            ),
            None,
        )
        if existing is not None:
            updates = {}
            if not existing.name_by_user and existing.name != name:
                updates["name"] = name
            if existing.config_subentry_id != sub.subentry_id:
                updates["new_config_subentry_id"] = sub.subentry_id
            if updates:
                registry.async_update_device(existing.id, **updates)
            continue
        registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=sub.subentry_id,
            identifiers=identifiers,
            name=name,
            manufacturer="AI Workspace",
            model=model,
            entry_type=dr.DeviceEntryType.SERVICE,
        )
    for device in list(dr.async_entries_for_config_entry(registry, entry.entry_id)):
        if ha_usage_sensors and usage_ident in device.identifiers:
            continue
        if not device.config_subentry_id or device.config_subentry_id not in wanted:
            for entity_id in _conversation_entities(hass, device_id=device.id):
                hass.async_create_task(async_remove_assist_pipeline(hass, entity_id))
            registry.async_remove_device(device.id)


def _conversation_entities(hass: HomeAssistant, *, device_id: str | None = None, entry_id: str | None = None) -> list[str]:
    entities = er.async_get(hass)
    if device_id:
        rows = er.async_entries_for_device(entities, device_id, include_disabled_entities=True)
    else:
        rows = er.async_entries_for_config_entry(entities, entry_id or "")
    return [row.entity_id for row in rows if row.domain == "conversation" and row.platform == DOMAIN]


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Deleting AI Workspace also deletes the Assist pipelines it created."""
    for entity_id in _conversation_entities(hass, entry_id=entry.entry_id):
        await async_remove_assist_pipeline(hass, entity_id)


def agent_device_key(sub) -> str:
    from .const import CONF_AGENT_ID

    return str(sub.data.get(CONF_AGENT_ID) or sub.unique_id or sub.subentry_id)


def _listen_device_disable(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Disabling a row's device takes that connection or agent out of the chat."""
    entry_id = entry.entry_id

    async def _updated(event) -> None:
        if event.data.get("action") != "update" or "disabled_by" not in (event.data.get("changes") or {}):
            return
        device = dr.async_get(hass).async_get(event.data.get("device_id"))
        if device is None or entry_id not in device.config_entries:
            return
        hass.config_entries.async_schedule_reload(entry_id)

    entry.async_on_unload(hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _updated))


async def _register_frontend(hass: HomeAssistant, settings: Settings) -> None:
    if not hass.data.get(f"{DOMAIN}_static"):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "www"), False)]
        )
        hass.data[f"{DOMAIN}_static"] = True
    if not hass.data.get(f"{DOMAIN}_http"):
        register_views(hass)
        hass.data[f"{DOMAIN}_http"] = True
    _remove_panel(hass)
    await panel_custom.async_register_panel(
        hass,
        webcomponent_name=PANEL_ELEMENT,
        frontend_url_path=PANEL_URL,
        sidebar_title="AI Workspace" if settings.enable_sidebar else None,
        sidebar_icon="mdi:robot" if settings.enable_sidebar else None,
        module_url=PANEL_JS,
        embed_iframe=False,
        require_admin=True,
        **safe_area_kwargs(panel_custom.async_register_panel),
    )
    _set_overlay_js(hass, settings.enable_overlay)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Import optional configuration.yaml. The UI still works without it."""
    from .tasks import async_register_services

    # Registered once, without an entry too, so automations that use it stay valid.
    async_register_services(hass)
    conf = config.get(DOMAIN)
    if conf:
        hass.data[YAML_STORAGE] = conf
        if not hass.config_entries.async_entries(DOMAIN):
            hass.async_create_task(
                hass.config_entries.flow.async_init(
                    DOMAIN, context={"source": SOURCE_IMPORT}, data=dict(conf)
                )
            )
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Every released version uses entry version 2; older test builds cannot be converted."""
    if entry.version == 2:
        return True
    _LOGGER.error(
        "AI Workspace entry version %s is not supported by this release. "
        "Delete AI Workspace under Settings → Devices & services and add it again",
        entry.version,
    )
    return False


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from .house_map import async_setup_house_map
    from .http import _prune_all_chats
    from .store import Store

    yaml_conf = hass.data.get(YAML_STORAGE)
    if yaml_conf:
        await async_apply_yaml(hass, entry, yaml_conf)
    _move_tuning_to_agents(hass, entry)
    _migrate_unified_claude_agent(hass, entry)
    _simplify_agent_tuning(hass, entry)
    _keep_assist_without_user(hass, entry)
    settings = await _build_settings(hass, entry)
    await hass.async_add_executor_job(settings.ensure_dirs)
    store = await hass.async_add_executor_job(Store, settings.data_dir / "ai-workspace.sqlite")
    bucket: dict = {
        "entry": entry,
        "settings": settings,
        "store": store,
        "providers": {},
        "locks": {},
        "chat_jobs": set(),
        "runtime_url": "",
        "runtime_token": "",
    }
    hass.data[DOMAIN] = bucket
    _sync_subentry_devices(hass, entry, ha_usage_sensors=settings.ha_usage_sensors)
    _listen_device_disable(hass, entry)
    disabled = _disabled_subentries(hass, entry)
    bucket["providers"] = {
        agent.id: _one_provider(hass, settings, agent, store)
        for agent in entry_agents(entry)
        if agent.subentry_id not in disabled
    }
    from .plan_quota_store import async_init_plan_quota

    await async_init_plan_quota(hass)
    await async_bind_runtime(hass, bucket, force=True)
    hass.async_create_background_task(async_retry_runtime(hass, bucket), "ai_workspace_runtime")
    _heal_ha_mcp_after_start(hass, entry)
    await _register_frontend(hass, settings)
    await async_setup_house_map(hass, store, settings.house_map)
    await _prune_all_chats(hass, store, settings.keep_chats)
    entry.async_on_unload(entry.add_update_listener(_reload))
    _watch_model_lifecycle(hass, entry)
    from .pending_approvals import start as start_pending_approvals, stop as stop_pending_approvals

    start_pending_approvals(hass)
    entry.async_on_unload(lambda: stop_pending_approvals(hass))
    from .push_notify import start as start_push, stop as stop_push

    start_push(hass)
    entry.async_on_unload(lambda: stop_push(hass))
    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
    from .voice import resolved_overlay_tts

    settings.tts_engine = resolved_overlay_tts(hass, settings.tts_engine)
    if settings.tts_engine == TTS_OFF:
        settings.speak_replies = False
    _LOGGER.info("AI Workspace agents: %s", ", ".join(bucket["providers"]) or "none yet")
    return True


def _watch_model_lifecycle(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """A repair per agent on a deprecated or retired model; checked at setup and once a day."""
    from datetime import timedelta

    from homeassistant.helpers.event import async_track_time_interval

    from .model_lifecycle import update_issues

    @callback
    def _check(_now=None) -> None:
        try:
            update_issues(hass, entry)
        except Exception:  # noqa: BLE001 - a repair notice must never break setup
            _LOGGER.debug("model lifecycle check failed", exc_info=True)

    _check()
    entry.async_on_unload(async_track_time_interval(hass, _check, timedelta(hours=24)))


def _heal_ha_mcp_after_start(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Check HA-MCP rows once Home Assistant runs, so HA-MCP inside Core has started too."""
    from homeassistant.helpers.start import async_at_started

    from .mcp_resolve import async_heal_ha_mcp

    async def _started(_hass: HomeAssistant) -> None:
        entry.async_create_background_task(
            hass, async_heal_ha_mcp(hass, entry, SUBENTRY_MCP), "ai_workspace_heal_ha_mcp"
        )

    entry.async_on_unload(async_at_started(hass, _started))


# A reload cancels running chat replies. A saved setting waits this long for them to finish.
RELOAD_WAIT_SECONDS = 600


async def wait_for_replies(data: dict, limit: float = RELOAD_WAIT_SECONDS) -> None:
    """Return once no chat reply runs, or after `limit` seconds. Replies started meanwhile count too."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    while True:
        running = [job for job in list(data.get("chat_jobs") or ()) if not job.done()]
        left = deadline - loop.time()
        if not running or left <= 0:
            return
        _LOGGER.info("AI Workspace: settings apply when %s running chat repl%s finish", len(running), "y" if len(running) == 1 else "ies")
        await asyncio.wait(running, timeout=left)


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    data = hass.data.get(DOMAIN)
    if isinstance(data, dict):
        # Several saves while a reply runs make one reload once it is done.
        if data.get("reload_waiting"):
            return
        data["reload_waiting"] = True
        await wait_for_replies(data)
        if hass.data.get(DOMAIN) is not data:
            # Reloaded or removed some other way in the meantime.
            return
    await hass.config_entries.async_reload(entry.entry_id)


def _remove_panel(hass: HomeAssistant) -> None:
    panels = hass.data.get("frontend_panels")
    if not isinstance(panels, dict) or PANEL_URL not in panels:
        return
    try:
        frontend.async_remove_panel(hass, PANEL_URL)
    except (KeyError, ValueError, AttributeError):
        pass


def _set_overlay_js(hass: HomeAssistant, enabled: bool) -> None:
    try:
        frontend.remove_extra_js_url(hass, OVERLAY_JS)
    except (KeyError, ValueError):
        pass
    if enabled:
        frontend.add_extra_js_url(hass, OVERLAY_JS)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
    if not unloaded:
        return False
    data = hass.data.pop(DOMAIN, None) or {}
    jobs = list(data.get("chat_jobs") or ())
    for job in jobs:
        job.cancel()
    if jobs:
        await asyncio.gather(*jobs, return_exceptions=True)
    unsub = data.get("house_map_unsub")
    if callable(unsub):
        unsub()
    _set_overlay_js(hass, False)
    _remove_panel(hass)
    store = data.get("store")
    if store is not None:
        await hass.async_add_executor_job(store.close)
    return True

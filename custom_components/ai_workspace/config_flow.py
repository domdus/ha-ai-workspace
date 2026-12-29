from __future__ import annotations

import logging
from urllib.parse import urlparse

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    Selector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .agent_flow import AgentSubentryFlow
from .agents import entry_agents
from .const import (
    APPROVAL_TIMEOUT_MAX_MINUTES,
    APPROVAL_TIMEOUT_MIN_MINUTES,
    CONF_APPROVAL_TIMEOUT_MINUTES,
    DEFAULT_APPROVAL_TIMEOUT_MINUTES,
    approval_timeout_minutes,
    CONF_ALLOW_USERS,
    ASSIST_WITHOUT_USER_MODES,
    CONF_ASSIST_WITHOUT_USER,
    assist_without_user_of,
    CONF_CROSS_CHAT,
    CONF_DEFAULT_AGENT,
    CONF_FALLBACK_AGENTS,
    CONF_FALLBACK_ENABLED,
    CONF_FALLBACK_RETURN,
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
    CONF_ENABLE_DICTATE,
    CONF_ENABLE_OVERLAY,
    CONF_ENABLE_SIDEBAR,
    CONF_HOUSE_MAP,
    CONF_NOTES,
    CONF_NOTES_TEXT,
    CONF_SHORTEN_MCP_RESULTS,
    CONF_CHANGE_HISTORY,
    CONF_CHANGE_HISTORY_TTL_DAYS,
    CONF_TRACK_USAGE,
    CONF_SHOW_CHAT_USAGE,
    CONF_HA_USAGE_SENSORS,
    CONF_PROMPT_CACHE,
    CONF_UI_THEME,
    CONF_KEEP_CHATS,
    CONF_MCP_KIND,
    CONF_MCP_TOKEN,
    CONF_MCP_URL,
    CONF_RUNTIME_TOKEN,
    CONF_RUNTIME_URL,
    CONF_SPEAK_REPLIES,
    CONF_STT_ENGINE,
    CONF_STT_FALLBACK,
    CONF_SYSTEM_PROMPT,
    CONF_TTS_ENGINE,
    CONF_TTS_NATURAL,
    CHANGE_HISTORY_TTL_MAX_DAYS,
    CHANGE_HISTORY_TTL_MIN_DAYS,
    DEFAULT_CHANGE_HISTORY_TTL_DAYS,
    DEFAULT_KEEP_CHATS,
    change_history_ttl_days,
    DEFAULT_SYSTEM_PROMPT,
    DOMAIN,
    MCP_CONNECTION_TITLES,
    MCP_COOLVER,
    MCP_CUSTOM,
    MCP_HA,
    MCP_KINDS,
    MODE_CLAUDE,
    MODE_CURSOR,
    STT_BROWSER,
    STT_FALLBACK_AUTO,
    SUBENTRY_AGENT,
    SUBENTRY_MCP,
    SUBENTRY_USAGE,
    TTS_OFF,
    UI_THEME_HA_COMPONENTS,
    mcp_kind_options,
    ui_theme_of,
)
from .mcp_config import server_slug
from .mcp_flow import McpConnectionFlow
from .mcp_resolve import async_detect_mcp_kinds, async_resolve_mcp_url, default_mcp_url, mcp_kind_of
from .voice import async_speech_engines, stt_fallback_options

_LOGGER = logging.getLogger(__name__)

SECTION_MCP = "mcp"
SECTION_PROMPT = "prompt"
SECTION_VOICE = "voice"
SECTION_CHAT = "chat"
SECTION_COST = "cost"
SECTION_HOUSE = "house"
SECTION_FALLBACK = "fallback"
SECTION_PUSH = "push"
# The "Last used" choice of the Default agent field. Stored as "", like before 1.6.1.
LAST_USED = "last_used"
_SHARED_KEYS = (
    CONF_APPROVAL_TIMEOUT_MINUTES,
    CONF_SYSTEM_PROMPT,
    CONF_RUNTIME_URL,
    CONF_RUNTIME_TOKEN,
    CONF_ENABLE_OVERLAY,
    CONF_ENABLE_SIDEBAR,
    CONF_ENABLE_DICTATE,
    CONF_ALLOW_USERS,
    CONF_ASSIST_WITHOUT_USER,
    CONF_HOUSE_MAP,
    CONF_NOTES,
    CONF_SHORTEN_MCP_RESULTS,
    CONF_CHANGE_HISTORY,
    CONF_CHANGE_HISTORY_TTL_DAYS,
    CONF_TRACK_USAGE,
    CONF_SHOW_CHAT_USAGE,
    CONF_HA_USAGE_SENSORS,
    CONF_PROMPT_CACHE,
    CONF_UI_THEME,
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
    CONF_FALLBACK_ENABLED,
    CONF_FALLBACK_AGENTS,
    CONF_FALLBACK_RETURN,
    CONF_KEEP_CHATS,
    CONF_SPEAK_REPLIES,
    CONF_STT_ENGINE,
    CONF_TTS_ENGINE,
    CONF_TTS_NATURAL,
)


def _stored_shared(values: dict) -> dict:
    """Keep YAML-only keys such as prompt_cache when they were already set."""
    return {
        key: values[key]
        for key in _SHARED_KEYS
        if key in values and values[key] is not None
    }


_URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
_TOKEN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
_PROMPT_SELECTOR = TextSelector(TextSelectorConfig(multiline=True))
def _same_url(left: str, right: str) -> bool:
    return str(left or "").strip().rstrip("/") == str(right or "").strip().rstrip("/")


def _looks_detected_mcp(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    path = (parsed.path or "").lower()
    host = (parsed.hostname or "").lower()
    if "webhook" in path or "/api/mcp" in path:
        return True
    return parsed.port in {8086, 9583, 9584} or host in {"ha-mcp"}


def _mcp_url_note(url: str, auto: bool, none_found: bool = False, language: str = "") -> str:
    from .local_text import MCP_FORM, pick

    hint, nothing, hamcp, builtin, other, _mark = pick(MCP_FORM, language)
    if none_found:
        return nothing
    if not auto:
        return hint
    path = (urlparse(url).path or "").lower()
    if "webhook" in path:
        return hamcp
    if "/api/mcp" in path:
        return builtin
    return other


def _form_placeholders(
    *, mcp_url: str = "", mcp_auto: bool = False, none_found: bool = False, language: str = ""
) -> dict[str, str]:
    from .local_text import MCP_FORM, pick

    return {
        "mcp_url_mark": pick(MCP_FORM, language)[5] if mcp_auto else "",
        "mcp_url_note": _mcp_url_note(mcp_url, mcp_auto, none_found, language),
    }


def _default_agent_field(current: dict, agents: list) -> dict:
    """Agent new chats start with. "Last used" (stored as "") keeps the agent last picked in this browser.

    The translation key translates "Last used"; agent names have no translation and keep their label.
    """
    if not agents:
        return {}
    options = [{"value": LAST_USED, "label": "Last used"}]
    options.extend({"value": agent.id, "label": agent.title} for agent in agents)
    saved = str(current.get(CONF_DEFAULT_AGENT) or "")
    if saved not in {item["value"] for item in options}:
        saved = LAST_USED
    return {
        vol.Optional(CONF_DEFAULT_AGENT, default=saved): SelectSelector(
            SelectSelectorConfig(options=options, mode="dropdown", translation_key="default_agent")
        )
    }


class ReorderableSelectSelector(SelectSelector):
    """A multiple select whose chips can be dragged into a new order.

    The Home Assistant frontend (ha-selector-select, 2025.12+) renders `reorder: true` with a drag
    handle on every chip (ha-sortable: mouse and touch). The core SelectSelector schema does not list
    `reorder` yet and rejects it, so the flag is added after the normal validation.
    """

    def __init__(self, config: SelectSelectorConfig | None = None) -> None:
        config = dict(config or {})
        reorder = bool(config.pop("reorder", True))
        super().__init__(config)
        self.config = {**self.config, "reorder": reorder and bool(self.config.get("multiple"))}


def _fallback_schema(current: dict, agents: list) -> vol.Schema:
    """Fallback: off by default. When on, the ordered list replaces the Default agent (first = preferred)."""
    from .fallback import DEFAULT_RETURN, RETURN_MODES

    ids = [agent.id for agent in agents]
    saved = [item for item in (current.get(CONF_FALLBACK_AGENTS) or []) if item in ids]
    if not saved:
        # Only a suggestion until saved (an unsaved list is never used): the Default agent on top,
        # then the Runtime agents (Claude, Cursor, Codex), then the other agents in their order.
        first = str(current.get(CONF_DEFAULT_AGENT) or "")
        rank = {kind: place for place, kind in enumerate(("claude", "cursor", "codex"))}
        rest = sorted(
            (agent for agent in agents if agent.id != first),
            key=lambda agent: rank.get(str(getattr(agent, "mode", "") or ""), len(rank)),
        )
        saved = ([first] if first in ids else []) + [agent.id for agent in rest]
    back = str(current.get(CONF_FALLBACK_RETURN) or DEFAULT_RETURN)
    if back not in RETURN_MODES:
        back = DEFAULT_RETURN
    return vol.Schema(
        {
            vol.Optional(CONF_FALLBACK_ENABLED, default=bool(current.get(CONF_FALLBACK_ENABLED, False))): cv.boolean,
            vol.Optional(CONF_FALLBACK_AGENTS, default=saved): ReorderableSelectSelector(
                SelectSelectorConfig(
                    options=[{"value": agent.id, "label": agent.title} for agent in agents],
                    # Chips in the saved order; drag a chip to move it (the saved list keeps that order).
                    multiple=True,
                    mode="dropdown",
                )
            ),
            vol.Optional(CONF_FALLBACK_RETURN, default=back): SelectSelector(
                SelectSelectorConfig(options=list(RETURN_MODES), mode="dropdown", translation_key="fallback_return")
            ),
        }
    )


def _chat_schema(current: dict, agents: list | None = None) -> vol.Schema:
    from .pending_approvals import NOTIFY_MODES, notify_mode_of
    from .steer import BUSY_MODES, busy_mode_of

    return vol.Schema(
        {
            **_default_agent_field(current, agents or []),
            vol.Optional(CONF_MODEL_SWITCHER, default=bool(current.get(CONF_MODEL_SWITCHER, False))): cv.boolean,
            vol.Optional(CONF_EFFORT_SWITCHER, default=bool(current.get(CONF_EFFORT_SWITCHER, True))): cv.boolean,
            vol.Optional(CONF_BUSY_INPUT, default=busy_mode_of(current.get(CONF_BUSY_INPUT))): SelectSelector(
                SelectSelectorConfig(options=list(BUSY_MODES), mode="dropdown", translation_key="busy_input")
            ),
            vol.Optional(CONF_APPROVAL_NOTIFY, default=notify_mode_of(current.get(CONF_APPROVAL_NOTIFY))): SelectSelector(
                SelectSelectorConfig(options=list(NOTIFY_MODES), mode="dropdown", translation_key="approval_notify")
            ),
            vol.Optional(CONF_JOB_FOLLOWUP, default=bool(current.get(CONF_JOB_FOLLOWUP, True))): cv.boolean,
            vol.Optional(CONF_NEW_CHAT_SUGGEST, default=bool(current.get(CONF_NEW_CHAT_SUGGEST, True))): cv.boolean,
            vol.Optional(CONF_NEW_CHAT_BUTTON, default=bool(current.get(CONF_NEW_CHAT_BUTTON, True))): cv.boolean,
            vol.Optional(CONF_SWIPE_UNREAD, default=bool(current.get(CONF_SWIPE_UNREAD, True))): cv.boolean,
            vol.Optional(CONF_ENABLE_SIDEBAR, default=current.get(CONF_ENABLE_SIDEBAR, True)): cv.boolean,
            vol.Optional(CONF_ENABLE_OVERLAY, default=current.get(CONF_ENABLE_OVERLAY, True)): cv.boolean,
            vol.Optional(CONF_ENABLE_DICTATE, default=current.get(CONF_ENABLE_DICTATE, True)): cv.boolean,
            vol.Optional(CONF_ALLOW_USERS, default=current.get(CONF_ALLOW_USERS, False)): cv.boolean,
            # Assist turns without a signed-in person (voice satellites, automations): restricted unless
            # the administrator allows their tools (const.CONF_ASSIST_WITHOUT_USER).
            vol.Optional(
                CONF_ASSIST_WITHOUT_USER, default=assist_without_user_of(current.get(CONF_ASSIST_WITHOUT_USER))
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(ASSIST_WITHOUT_USER_MODES), mode="dropdown", translation_key="assist_without_user"
                )
            ),
            vol.Optional(
                CONF_UI_THEME,
                default=ui_theme_of(current.get(CONF_UI_THEME)) == UI_THEME_HA_COMPONENTS,
            ): cv.boolean,
            vol.Optional(CONF_CROSS_CHAT, default=current.get(CONF_CROSS_CHAT, False)): cv.boolean,
            vol.Optional(
                CONF_KEEP_CHATS,
                default=int(current.get(CONF_KEEP_CHATS, DEFAULT_KEEP_CHATS) or DEFAULT_KEEP_CHATS),
            ): NumberSelector(NumberSelectorConfig(min=1, max=500, mode="box", step=1)),
        }
    )


def _notify_services(hass: HomeAssistant | None) -> list[str]:
    if hass is None:
        return []
    try:
        return sorted(hass.services.async_services().get("notify", {}))
    except Exception:  # noqa: BLE001 - the form still opens without the list
        return []


def _push_schema(current: dict, services: list[str] | None = None) -> vol.Schema:
    """Push to the companion app for chats nobody looks at (push_notify.py): on by default."""
    from .push_notify import explicit_targets

    saved = explicit_targets(current.get(CONF_PUSH_TARGETS))
    names = list(services or [])
    names += [name for name in saved if name not in names]
    return vol.Schema(
        {
            vol.Optional(CONF_PUSH_NOTIFY, default=bool(current.get(CONF_PUSH_NOTIFY, True))): cv.boolean,
            vol.Optional(CONF_PUSH_REPLIES, default=bool(current.get(CONF_PUSH_REPLIES, True))): cv.boolean,
            vol.Optional(CONF_PUSH_JOBS, default=bool(current.get(CONF_PUSH_JOBS, True))): cv.boolean,
            vol.Optional(CONF_PUSH_APPROVALS, default=bool(current.get(CONF_PUSH_APPROVALS, True))): cv.boolean,
            vol.Optional(CONF_PUSH_TARGETS, default=saved): SelectSelector(
                SelectSelectorConfig(
                    options=[{"value": name, "label": f"notify.{name}"} for name in names],
                    multiple=True,
                    mode="dropdown",
                )
            ),
        }
    )


def _cost_schema(current: dict) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(CONF_TRACK_USAGE, default=current.get(CONF_TRACK_USAGE, True)): cv.boolean,
            vol.Optional(CONF_SHOW_CHAT_USAGE, default=current.get(CONF_SHOW_CHAT_USAGE, True)): cv.boolean,
            vol.Optional(
                CONF_HA_USAGE_SENSORS, default=bool(current.get(CONF_HA_USAGE_SENSORS, False))
            ): cv.boolean,
        }
    )


def _house_schema(current: dict) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(CONF_HOUSE_MAP, default=current.get(CONF_HOUSE_MAP, False)): cv.boolean,
            vol.Optional(
                CONF_SHORTEN_MCP_RESULTS, default=current.get(CONF_SHORTEN_MCP_RESULTS, True)
            ): cv.boolean,
            vol.Optional(CONF_CHANGE_HISTORY, default=current.get(CONF_CHANGE_HISTORY, True)): cv.boolean,
            vol.Optional(
                CONF_CHANGE_HISTORY_TTL_DAYS,
                default=change_history_ttl_days(
                    current.get(CONF_CHANGE_HISTORY_TTL_DAYS, DEFAULT_CHANGE_HISTORY_TTL_DAYS)
                ),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=CHANGE_HISTORY_TTL_MIN_DAYS,
                    max=CHANGE_HISTORY_TTL_MAX_DAYS,
                    mode="box",
                    step=1,
                    unit_of_measurement="d",
                )
            ),
            vol.Optional(
                CONF_APPROVAL_TIMEOUT_MINUTES,
                default=approval_timeout_minutes(
                    current.get(CONF_APPROVAL_TIMEOUT_MINUTES, DEFAULT_APPROVAL_TIMEOUT_MINUTES)
                ),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=APPROVAL_TIMEOUT_MIN_MINUTES,
                    max=APPROVAL_TIMEOUT_MAX_MINUTES,
                    mode="box",
                    step=1,
                    unit_of_measurement="min",
                )
            ),
        }
    )


def _mcp_url_for_form(current: dict, hass: HomeAssistant | None = None) -> str:
    value = str(current.get(CONF_MCP_URL) or "").strip()
    return value or default_mcp_url(hass, mcp_kind_of(current))


def _normalize(user_input: dict, hass: HomeAssistant | None = None) -> dict:
    out = dict(user_input)
    kind = str(out.get(CONF_MCP_KIND) or "").strip()
    if kind not in MCP_KINDS:
        kind = mcp_kind_of(out)
    out[CONF_MCP_KIND] = kind
    out[CONF_MCP_TOKEN] = str(out.get(CONF_MCP_TOKEN) or "").strip()
    url = str(out.get(CONF_MCP_URL) or "").strip()
    parsed = urlparse(url)
    if kind == MCP_HA and "/api/mcp" not in (parsed.path or ""):
        url = default_mcp_url(hass, kind)
    elif kind == MCP_COOLVER and parsed.port != 8099:
        url = default_mcp_url(hass, kind)
    out[CONF_MCP_URL] = url
    if CONF_KEEP_CHATS in out:
        try:
            keep = int(out[CONF_KEEP_CHATS])
        except (TypeError, ValueError):
            keep = DEFAULT_KEEP_CHATS
        out[CONF_KEEP_CHATS] = max(1, min(keep, 500))
    if CONF_CHANGE_HISTORY_TTL_DAYS in out:
        out[CONF_CHANGE_HISTORY_TTL_DAYS] = change_history_ttl_days(out[CONF_CHANGE_HISTORY_TTL_DAYS])
    if CONF_APPROVAL_TIMEOUT_MINUTES in out:
        out[CONF_APPROVAL_TIMEOUT_MINUTES] = approval_timeout_minutes(out[CONF_APPROVAL_TIMEOUT_MINUTES])
    if CONF_UI_THEME in out:
        out[CONF_UI_THEME] = ui_theme_of(out.get(CONF_UI_THEME))
    if out.get(CONF_DEFAULT_AGENT) == LAST_USED:
        out[CONF_DEFAULT_AGENT] = ""
    if CONF_FALLBACK_AGENTS in out:
        raw = out.get(CONF_FALLBACK_AGENTS) or []
        if isinstance(raw, str):
            raw = [raw]
        out[CONF_FALLBACK_AGENTS] = list(dict.fromkeys(str(item) for item in raw if str(item or "").strip()))
    if CONF_PUSH_TARGETS in out:
        from .push_notify import explicit_targets

        out[CONF_PUSH_TARGETS] = explicit_targets(out.get(CONF_PUSH_TARGETS))
    return out


async def _restore_auto_mcp(hass: HomeAssistant, out: dict) -> dict:
    """Store an empty MCP URL when the submitted one is still the auto-detected one."""
    kind = str(out.get(CONF_MCP_KIND) or "").strip()
    submitted = str(out.get(CONF_MCP_URL) or "").strip()
    if kind and kind != MCP_CUSTOM:
        detected = await async_resolve_mcp_url(hass, kind, "", str(out.get(CONF_MCP_TOKEN) or ""))
        if not submitted or _same_url(submitted, detected):
            out[CONF_MCP_URL] = ""
    return out


def _explicit_mcp_kind(current: dict) -> str:
    kind = str(current.get(CONF_MCP_KIND) or "").strip()
    if kind in MCP_KINDS:
        return kind
    url = str(current.get(CONF_MCP_URL) or "").strip()
    return mcp_kind_of({CONF_MCP_URL: url}) if url else ""


def _default_mcp_kind(current: dict, kinds: list[str]) -> str:
    explicit = _explicit_mcp_kind(current)
    if explicit in kinds:
        return explicit
    return next((kind for kind in kinds if kind != MCP_CUSTOM), MCP_CUSTOM)


def _mcp_schema(current: dict, hass: HomeAssistant | None, kinds: list[str]) -> vol.Schema:
    kind = _default_mcp_kind(current, kinds)
    fields: dict = {
        vol.Required(CONF_MCP_KIND, default=kind): SelectSelector(
            SelectSelectorConfig(options=kinds, mode="dropdown", translation_key="mcp_kind")
        ),
        vol.Optional(CONF_MCP_URL, default=_mcp_url_for_form(current, hass)): _URL_SELECTOR,
    }
    if kind in {MCP_CUSTOM, MCP_COOLVER} or str(current.get(CONF_MCP_TOKEN) or "").strip():
        fields[vol.Optional(CONF_MCP_TOKEN, default="")] = _TOKEN_SELECTOR
    return vol.Schema(fields)


async def _prepare_mcp_form(hass: HomeAssistant, current: dict) -> tuple[dict, bool, list[str]]:
    detected = await async_detect_mcp_kinds(hass)
    kinds = mcp_kind_options(detected, _explicit_mcp_kind(current))
    data = dict(current)
    if not _explicit_mcp_kind(data):
        data[CONF_MCP_KIND] = _default_mcp_kind(data, kinds)
    kind = mcp_kind_of(data)
    saved = str(data.get(CONF_MCP_URL) or "").strip()
    found = await async_resolve_mcp_url(hass, kind, "", str(data.get(CONF_MCP_TOKEN) or ""))
    auto = kind != MCP_CUSTOM and (not saved or _same_url(saved, found))
    if auto and found:
        data[CONF_MCP_URL] = found
    mcp_auto = auto and bool(data.get(CONF_MCP_URL)) and _looks_detected_mcp(str(data.get(CONF_MCP_URL) or ""))
    return data, mcp_auto, kinds


def _prompt_schema(current: dict, notes_text: str = "") -> vol.Schema:
    value = str(current.get(CONF_SYSTEM_PROMPT) or "").strip() or DEFAULT_SYSTEM_PROMPT
    return vol.Schema(
        {
            vol.Optional(CONF_SYSTEM_PROMPT, default=value): _PROMPT_SELECTOR,
            vol.Optional(CONF_NOTES, default=bool(current.get(CONF_NOTES, False))): cv.boolean,
            # Prefilled, not a default: HA leaves an emptied field out, and a default would put
            # the old notes back.
            vol.Optional(CONF_NOTES_TEXT, description={"suggested_value": notes_text}): _PROMPT_SELECTOR,
        }
    )


def _flatten(user_input: dict) -> dict:
    out = dict(user_input)
    prompt = out.get(SECTION_PROMPT)
    if isinstance(prompt, dict) and CONF_NOTES_TEXT not in prompt:
        # The notes field was emptied.
        out[CONF_NOTES_TEXT] = ""
    for key in (SECTION_MCP, SECTION_CHAT, SECTION_FALLBACK, SECTION_PUSH, SECTION_VOICE, SECTION_COST, SECTION_HOUSE, SECTION_PROMPT):
        nested = out.pop(key, None)
        if isinstance(nested, dict):
            out.update(nested)
    if str(out.get(CONF_SYSTEM_PROMPT) or "").strip() == DEFAULT_SYSTEM_PROMPT.strip():
        out[CONF_SYSTEM_PROMPT] = ""
    return out


async def _persist_notes(hass: HomeAssistant, flat: dict, shown: str | None = None) -> dict:
    """Notes text lives in storage so an agent write does not reload the integration.

    shown is the text the form opened with. An untouched field keeps what an agent wrote meanwhile.
    """
    if CONF_NOTES_TEXT not in flat:
        return flat
    from .notes import async_save_form_notes

    await async_save_form_notes(hass, str(flat.pop(CONF_NOTES_TEXT) or ""), shown)
    return flat


class _SideBySide(Selector):
    """Two fields on one row. The form stores them under the field name."""

    selector_type = "grid"
    CONFIG_SCHEMA = vol.Schema({})

    def __init__(self, nested: vol.Schema, column_min_width: str = "240px") -> None:
        super().__init__({})
        self._nested = nested
        self._width = column_min_width

    def __call__(self, value):
        if not isinstance(value, dict):
            value = {}
        return self._nested(value)

    def serialize(self) -> dict:
        try:
            from probatio import to_field_list
        except ImportError:
            # Home Assistant before 2026.9 ships voluptuous-serialize instead.
            from voluptuous_serialize import convert as to_field_list

        return {
            "type": "grid",
            "column_min_width": self._width,
            "schema": to_field_list(self._nested, custom_serializer=cv.custom_serializer),
        }


def _voice_schema(defaults: dict, stt: list, tts: list) -> vol.Schema:
    fallback = stt_fallback_options(stt)
    return vol.Schema(
        {
            vol.Optional(CONF_STT_ENGINE, default=str(defaults.get(CONF_STT_ENGINE) or STT_BROWSER)): SelectSelector(
                SelectSelectorConfig(options=stt, mode="dropdown")
            ),
            # Used only while "Speech to text" is the browser and the browser cannot dictate (Brave).
            vol.Optional(
                CONF_STT_FALLBACK, default=str(defaults.get(CONF_STT_FALLBACK) or STT_FALLBACK_AUTO)
            ): SelectSelector(SelectSelectorConfig(options=fallback, mode="dropdown", translation_key="stt_fallback")),
            vol.Optional(CONF_TTS_ENGINE, default=str(defaults.get(CONF_TTS_ENGINE) or TTS_OFF)): SelectSelector(
                SelectSelectorConfig(options=tts, mode="dropdown")
            ),
            vol.Optional(CONF_SPEAK_REPLIES, default=bool(defaults.get(CONF_SPEAK_REPLIES, False))): cv.boolean,
            vol.Optional(CONF_TTS_NATURAL, default=bool(defaults.get(CONF_TTS_NATURAL, True))): cv.boolean,
        }
    )


async def _shared_form(
    hass: HomeAssistant,
    defaults: dict,
    kinds: list[str] | None,
    *,
    include_mcp: bool,
    agents: list | None = None,
    notes_text: str | None = None,
) -> vol.Schema:
    stt = await async_speech_engines(hass, "stt")
    tts = await async_speech_engines(hass, "tts")
    saved_tts = str(defaults.get(CONF_TTS_ENGINE) or TTS_OFF)
    tts_ids = {item.get("value") for item in tts}
    if saved_tts not in tts_ids:
        saved_tts = TTS_OFF
    saved_fallback = str(defaults.get(CONF_STT_FALLBACK) or STT_FALLBACK_AUTO)
    if saved_fallback not in {item.get("value") for item in stt_fallback_options(stt)}:
        saved_fallback = STT_FALLBACK_AUTO
    voice = {
        CONF_STT_ENGINE: str(defaults.get(CONF_STT_ENGINE) or STT_BROWSER),
        CONF_STT_FALLBACK: saved_fallback,
        CONF_TTS_ENGINE: saved_tts,
        CONF_SPEAK_REPLIES: bool(defaults.get(CONF_SPEAK_REPLIES, False)),
        CONF_TTS_NATURAL: bool(defaults.get(CONF_TTS_NATURAL, True)),
    }
    fields: dict = {}
    if include_mcp:
        fields[vol.Required(SECTION_MCP)] = section(_mcp_schema(defaults, hass, kinds or []), {"collapsed": False})
    fields[vol.Required(SECTION_CHAT)] = section(_chat_schema(defaults, agents), {"collapsed": False})
    if agents:
        fields[vol.Required(SECTION_FALLBACK)] = section(_fallback_schema(defaults, agents), {"collapsed": True})
    fields[vol.Required(SECTION_PUSH)] = section(
        _push_schema(defaults, _notify_services(hass)), {"collapsed": True}
    )
    fields[vol.Optional(SECTION_VOICE, default=voice)] = _SideBySide(_voice_schema(voice, stt, tts))
    fields[vol.Required(SECTION_COST)] = section(_cost_schema(defaults), {"collapsed": True})
    fields[vol.Required(SECTION_HOUSE)] = section(_house_schema(defaults), {"collapsed": True})
    if notes_text is None:
        from .notes import async_load_notes

        notes_text = await async_load_notes(hass)
    fields[vol.Required(SECTION_PROMPT)] = section(_prompt_schema(defaults, notes_text), {"collapsed": True})
    return vol.Schema(fields, extra=vol.ALLOW_EXTRA)


def _mcp_errors(flat: dict) -> dict:
    errors = {}
    kind = str(flat.get(CONF_MCP_KIND) or "")
    if kind == MCP_CUSTOM and not str(flat.get(CONF_MCP_URL) or "").strip():
        errors[CONF_MCP_URL] = "required"
    if kind == MCP_COOLVER and not str(flat.get(CONF_MCP_TOKEN) or "").strip():
        errors[CONF_MCP_TOKEN] = "required"
    return errors


def _usage_subentry() -> dict:
    return {
        "subentry_type": SUBENTRY_USAGE,
        "title": "Usage",
        "unique_id": "usage",
        "data": {},
    }


def _primary_connection(flat: dict) -> dict:
    kind = str(flat.get(CONF_MCP_KIND) or MCP_CUSTOM)
    url = str(flat.get(CONF_MCP_URL) or "")
    title = MCP_CONNECTION_TITLES.get(kind) or (urlparse(url).hostname or "MCP")
    return {
        "subentry_type": SUBENTRY_MCP,
        "title": title,
        "unique_id": server_slug(title, url) or "home-assistant",
        "data": {
            "name": server_slug(title, url) or "home-assistant",
            "url": url,
            "token": str(flat.get(CONF_MCP_TOKEN) or ""),
            CONF_MCP_KIND: kind,
            "primary": True,
        },
    }


class AiWorkspaceConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2

    async def async_on_create_entry(self, result):
        """Ask for the first agent right after the integration is added."""
        from homeassistant.config_entries import SOURCE_USER, FlowType

        if self.source == SOURCE_IMPORT:
            return result

        created = result.get("result")
        flow_type = getattr(FlowType, "CONFIG_SUBENTRIES_FLOW", None)
        if created is None or flow_type is None:
            return result
        try:
            started = await self.hass.config_entries.subentries.async_init(
                (created.entry_id, SUBENTRY_AGENT),
                context={"source": SOURCE_USER},
            )
        except Exception:
            _LOGGER.debug("First agent form skipped", exc_info=True)
            return result
        result["next_flow"] = (flow_type, started["flow_id"])
        return result

    async def async_step_import(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        from .yaml_config import entry_from_yaml

        options, subentries = entry_from_yaml(user_input or {})
        return self.async_create_entry(
            title="AI Workspace",
            data={},
            options=options,
            subentries=subentries,
        )

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        errors: dict[str, str] = {}
        saved: dict = {}
        if user_input is not None:
            flat = _normalize(_flatten(user_input), self.hass)
            errors = _mcp_errors(flat)
            if not errors:
                flat = await _restore_auto_mcp(self.hass, flat)
                flat = await _persist_notes(self.hass, flat)
                await self.async_set_unique_id(DOMAIN)
                subentries = [_primary_connection(flat)]
                if bool(flat.get(CONF_HA_USAGE_SENSORS, False)):
                    subentries.append(_usage_subentry())
                return self.async_create_entry(
                    title="AI Workspace",
                    data={},
                    options=_stored_shared(flat),
                    subentries=subentries,
                )
            saved = flat
        defaults, mcp_auto, kinds = await _prepare_mcp_form(self.hass, saved)
        placeholders = _form_placeholders(
            mcp_url=str(defaults.get(CONF_MCP_URL) or ""),
            mcp_auto=mcp_auto,
            none_found=list(kinds or []) == [MCP_CUSTOM],
            language=str(getattr(self.hass.config, "language", "") or ""),
        )
        return self.async_show_form(
            step_id="user",
            data_schema=await _shared_form(self.hass, defaults, kinds, include_mcp=True),
            errors=errors,
            description_placeholders=placeholders,
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {
            SUBENTRY_MCP: McpConnectionFlow,
            SUBENTRY_AGENT: AgentSubentryFlow,
        }

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return AiWorkspaceOptionsFlow()


class AiWorkspaceOptionsFlow(config_entries.OptionsFlow):
    def _current(self) -> dict:
        return {**self.config_entry.data, **self.config_entry.options}

    async def async_step_init(self, user_input=None):
        current = self._current()
        if CONF_PROMPT_CACHE not in current:
            agents = [
                agent
                for agent in entry_agents(self.config_entry)
                if agent.mode not in {MODE_CURSOR, MODE_CLAUDE}
            ]
            if agents and all(not agent.prompt_cache for agent in agents):
                current[CONF_PROMPT_CACHE] = False
        if user_input is not None:
            flat = _normalize(_flatten(user_input), self.hass)
            flat = await _persist_notes(self.hass, flat, getattr(self, "_notes_shown", None))
            merged = {**current, **flat}
            return self.async_create_entry(title="", data=_stored_shared(merged))
        from .notes import async_load_notes

        self._notes_shown = await async_load_notes(self.hass)
        return self.async_show_form(
            step_id="init",
            data_schema=await _shared_form(
                self.hass,
                current,
                None,
                include_mcp=False,
                agents=entry_agents(self.config_entry),
                notes_text=self._notes_shown,
            ),
        )

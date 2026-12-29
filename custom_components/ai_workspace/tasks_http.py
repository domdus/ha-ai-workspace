"""Endpoints of the Tasks page (admin only).

The page saves and deletes the automation itself through Home Assistant's automation config API
(``/api/config/automation/config/<id>``, the automation editor's own path). These endpoints only
list the labelled automations, build the config for a task form, and put the label on.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr

from .const import DOMAIN
from .tasks import (
    TASK_LABEL,
    TASK_LABEL_ICON,
    STATUS_RUNNING,
    agent_web_allowed,
    build_automation,
    has_task_step,
    new_automation_id,
    parse_automation,
    task_key,
    task_state,
)

_LOGGER = logging.getLogger(__name__)
_LABEL_WAIT = 15.0


def task_label_id(hass: HomeAssistant, create: bool = False) -> str:
    registry = lr.async_get(hass)
    found = registry.async_get_label_by_name(TASK_LABEL)
    if found is None and create:
        found = registry.async_create(TASK_LABEL, icon=TASK_LABEL_ICON, color="primary")
    return found.label_id if found is not None else ""


def labelled_automations(hass: HomeAssistant, label_id: str) -> list[er.RegistryEntry]:
    """Exactly the automations with the AI Workspace label."""
    if not label_id:
        return []
    return [
        row
        for row in er.async_entries_for_label(er.async_get(hass), label_id)
        if row.domain == "automation"
    ]


def _raw_config(hass: HomeAssistant, entity_id: str) -> dict[str, Any] | None:
    try:
        from homeassistant.components.automation import DATA_COMPONENT
    except ImportError:  # older Home Assistant
        DATA_COMPONENT = "automation"
    component = hass.data.get(DATA_COMPONENT)
    entity = component.get_entity(entity_id) if component is not None else None
    raw = getattr(entity, "raw_config", None)
    return dict(raw) if isinstance(raw, dict) else None


def task_rows(hass: HomeAssistant) -> list[dict[str, Any]]:
    state = task_state(hass)
    rows: list[dict[str, Any]] = []
    for entry in labelled_automations(hass, task_label_id(hass)):
        config = _raw_config(hass, entry.entity_id)
        parsed = parse_automation(config)
        live = hass.states.get(entry.entity_id)
        key = task_key(parsed.get("task_name") or parsed.get("name") or "") if parsed.get("has_task") else ""
        last = state.get(key) if key else {}
        rows.append(
            {
                "id": str((config or {}).get("id") or entry.unique_id or ""),
                "entity_id": entry.entity_id,
                "name": parsed.get("name") or (live.name if live else entry.entity_id),
                "enabled": bool(live and live.state == "on"),
                "available": live is not None and live.state != "unavailable",
                "last_triggered": str((live.attributes.get("last_triggered") if live else "") or ""),
                "last_run": last.get("last_run"),
                "last_status": STATUS_RUNNING if key and key in state.running else last.get("last_status"),
                "last_error": last.get("last_error") or "",
                "last_duration": last.get("last_duration"),
                "last_agent": last.get("last_agent") or "",
                "chat_id": last.get("chat_id") or "",
                **{name: value for name, value in parsed.items() if name != "name"},
            }
        )
    rows.sort(key=lambda row: str(row.get("name") or "").casefold())
    return rows


def _agents(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Agents for the form. web: the agent's Allow internet (off disables the task's web search)."""
    data = hass.data.get(DOMAIN) or {}
    found = []
    for provider in (data.get("providers") or {}).values():
        info = getattr(provider, "info", None)
        if info is None:
            continue
        row = {"id": str(info.id), "label": str(info.title or info.label or info.id), "web": agent_web_allowed(provider)}
        # Effort levels of the agent's own model; none (no field): the form hides the Effort field.
        efforts = _efforts(hass, data, provider)
        if efforts:
            row["efforts"] = efforts
        found.append(row)
    return found


def _efforts(hass: HomeAssistant, data: dict[str, Any], provider: Any) -> list[str]:
    from .http import _effort_choices

    try:
        return list((_effort_choices(hass, data, provider, []).get("efforts") or {}).get("", []))
    except Exception:  # noqa: BLE001 - only a hint for the form
        return []


def _default_efforts(hass: HomeAssistant) -> list[str]:
    """Effort levels of the agent a task without `agent` starts with."""
    from .tasks import task_default_agent

    data = hass.data.get(DOMAIN)
    if not isinstance(data, dict):
        return []
    try:
        agent = task_default_agent(hass, data)
    except Exception:  # noqa: BLE001 - only a hint for the form
        return []
    return _efforts(hass, data, agent) if agent is not None else []


def _default_web(hass: HomeAssistant) -> bool:
    """Whether the agent a task without `agent` starts with has Allow internet on."""
    from .tasks import task_default_agent

    data = hass.data.get(DOMAIN)
    if not isinstance(data, dict):
        return False
    try:
        agent = task_default_agent(hass, data)
    except Exception:  # noqa: BLE001 - only a hint for the form
        return True
    return agent_web_allowed(agent) if agent is not None else True


_SKIP_NOTIFY = {"send_message", "notify", "persistent_notification"}


def notify_options(
    services: list[str],
    devices: list[dict[str, str]],
    entities: list[tuple[str, str]],
    user_id: str = "",
) -> list[dict[str, str]]:
    """Push targets for the task form, labelled by name.

    services: notify service names (without "notify."); devices: one dict per companion app
    (``service``, ``name``, ``user_id``, ``owner``); entities: (entity_id, name) of notify entities.
    Order: the current user's phones, other people's phones, other notify services, notify
    entities, then Home Assistant's persistent notification.
    """
    known = set(services)
    mine: list[dict[str, str]] = []
    others: list[dict[str, str]] = []
    seen: set[str] = set()
    for device in devices:
        service = str(device.get("service") or "")
        if not service or service in seen or service not in known:
            continue
        seen.add(service)
        name = str(device.get("name") or service)
        if user_id and device.get("user_id") == user_id:
            mine.append({"id": f"notify.{service}", "label": name, "group": "mine"})
        else:
            owner = str(device.get("owner") or "")
            label = f"{name} ({owner})" if owner else name
            others.append({"id": f"notify.{service}", "label": label, "group": "mobile"})
    mine.sort(key=lambda row: row["label"].casefold())
    others.sort(key=lambda row: row["label"].casefold())
    rest = [
        {"id": f"notify.{name}", "label": f"notify.{name}", "group": "service"}
        for name in sorted(known)
        if name not in _SKIP_NOTIFY and name not in seen
    ]
    found = [
        {"id": entity_id, "label": str(name or entity_id), "group": "entity"}
        for entity_id, name in sorted(entities, key=lambda row: str(row[1] or row[0]).casefold())
    ]
    persistent = [{"id": "notify.persistent_notification", "label": "Home Assistant (persistent notification)", "group": "other"}]
    return [*mine, *others, *rest, *found, *persistent]


async def _notify_targets(hass: HomeAssistant, user_id: str = "") -> list[dict[str, str]]:
    from homeassistant.helpers import device_registry as dr

    from .push_notify import _slug

    services = list(hass.services.async_services_for_domain("notify"))
    devices: list[dict[str, str]] = []
    try:
        registry = dr.async_get(hass)
    except Exception:  # noqa: BLE001 - names are a nicety
        registry = None
    owners: dict[str, str] = {}
    for entry in hass.config_entries.async_entries("mobile_app"):
        data = getattr(entry, "data", None) or {}
        raw = str(data.get("device_name") or "").strip()
        if not raw:
            continue
        name = raw
        if registry is not None:
            for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
                name = str(device.name_by_user or device.name or raw)
                break
        owner_id = str(data.get("user_id") or "")
        if owner_id and owner_id != user_id and owner_id not in owners:
            user = await hass.auth.async_get_user(owner_id)
            owners[owner_id] = str(getattr(user, "name", "") or "")
        devices.append(
            {"service": f"mobile_app_{_slug(raw)}", "name": name, "user_id": owner_id, "owner": owners.get(owner_id, "")}
        )
    entities = [(state.entity_id, str(state.name or state.entity_id)) for state in hass.states.async_all("notify")]
    return notify_options(services, devices, entities, user_id)


def _admin(request: web.Request) -> HomeAssistant:
    from .http import _hass

    user = request.get("hass_user")
    if user is None or not user.is_admin:
        raise web.HTTPUnauthorized()
    return _hass(request)


def _user_id(request: web.Request) -> str:
    user = request.get("hass_user")
    return str(getattr(user, "id", "") or "")


class TasksView(HomeAssistantView):
    url = "/api/ai_workspace/tasks"
    name = "api:ai_workspace:tasks"

    async def get(self, request: web.Request) -> web.Response:
        hass = _admin(request)
        await task_state(hass).load()
        return self.json(
            {
                "tasks": task_rows(hass),
                "agents": _agents(hass),
                "default_web": _default_web(hass),
                "default_efforts": _default_efforts(hass),
                "notify": await _notify_targets(hass, _user_id(request)),
                "label": TASK_LABEL,
            }
        )


class TaskNotifyView(HomeAssistantView):
    """Push targets for the task form: the user's phones first, by device name."""

    url = "/api/ai_workspace/tasks/notify_targets"
    name = "api:ai_workspace:tasks:notify_targets"

    async def get(self, request: web.Request) -> web.Response:
        hass = _admin(request)
        return self.json({"notify": await _notify_targets(hass, _user_id(request))})


class TaskBuildView(HomeAssistantView):
    """The automation config for a task form. The page then saves it through the editor's API."""

    url = "/api/ai_workspace/tasks/build"
    name = "api:ai_workspace:tasks:build"

    async def post(self, request: web.Request) -> web.Response:
        hass = _admin(request)
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid JSON.") from None
        form = body.get("form") if isinstance(body, dict) else None
        if not isinstance(form, dict):
            raise web.HTTPBadRequest(text="Missing form.")
        automation_id = str(body.get("id") or "").strip()
        existing = None
        if automation_id:
            entity_id = er.async_get(hass).async_get_entity_id("automation", "automation", automation_id)
            existing = _raw_config(hass, entity_id) if entity_id else None
        try:
            config = build_automation(form, existing)
        except ValueError as exc:
            return self.json({"error": str(exc)}, status_code=400)
        return self.json({"id": automation_id or new_automation_id(), "config": config})


class TaskLabelView(HomeAssistantView):
    """Put the AI Workspace label on a task's automation once Home Assistant loaded it."""

    url = "/api/ai_workspace/tasks/{automation_id}/label"
    name = "api:ai_workspace:tasks:label"

    async def post(self, request: web.Request, automation_id: str) -> web.Response:
        hass = _admin(request)
        registry = er.async_get(hass)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _LABEL_WAIT
        entity_id = registry.async_get_entity_id("automation", "automation", automation_id)
        while entity_id is None and loop.time() < deadline:
            await asyncio.sleep(0.25)
            entity_id = registry.async_get_entity_id("automation", "automation", automation_id)
        if entity_id is None:
            return self.json({"error": "The automation did not load. Check it in the automation editor."}, status_code=404)
        label_id = task_label_id(hass, create=True)
        row = registry.async_get(entity_id)
        if row is not None and label_id not in row.labels:
            registry.async_update_entity(entity_id, labels={*row.labels, label_id})
        return self.json({"entity_id": entity_id, "label_id": label_id})


def label_new_task(hass: HomeAssistant, entity_id: str) -> bool:
    """Label a newly created automation whose actions run an AI Workspace task.

    Covers automations an agent writes in chat. Only new ones: a user who later takes the label
    off an existing task keeps it off.
    """
    if not entity_id.startswith("automation."):
        return False
    if not has_task_step(_raw_config(hass, entity_id)):
        return False
    registry = er.async_get(hass)
    row = registry.async_get(entity_id)
    if row is None:
        return False
    label_id = task_label_id(hass, create=True)
    if not label_id or label_id in row.labels:
        return False
    registry.async_update_entity(entity_id, labels={*row.labels, label_id})
    return True


def track_new_tasks(hass: HomeAssistant) -> None:
    """Watch the entity registry for new automations and label the ones that are tasks."""

    async def _created(event) -> None:
        data = event.data or {}
        entity_id = str(data.get("entity_id") or "")
        if data.get("action") != "create" or not entity_id.startswith("automation."):
            return
        # The registry entry comes a moment before the entity is in the automation component.
        for _ in range(8):
            if _raw_config(hass, entity_id) is not None:
                break
            await asyncio.sleep(0.25)
        try:
            label_new_task(hass, entity_id)
        except Exception:  # noqa: BLE001 - a label is a nicety, never break the save
            _LOGGER.debug("Could not label task automation %s", entity_id, exc_info=True)

    hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _created)


def register_task_views(hass: HomeAssistant) -> None:
    for view in (TasksView, TaskNotifyView, TaskBuildView, TaskLabelView):
        hass.http.register_view(view())
    track_new_tasks(hass)

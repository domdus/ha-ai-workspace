"""Tool step names for the chat page and the stored reply.

The Claude SDK reports a tool's result without the tool's name (``ToolResultBlock`` has only the
call id), so the Runtime sends ``{"name": "tool", "text": "Finished"}`` for every end. The chat
then showed "tool" for the step. Here the end gets the name of its start event (same call id),
and the start gets a short target (the entity) from its arguments.
"""

from __future__ import annotations

import re
from typing import Any

GENERIC_NAMES = frozenset({"", "tool", "tools", "mcp", "callmcptool", "call_mcp_tool", "call-mcp-tool"})

_ENTITY = re.compile(r'"entity_ids?"\s*:\s*\[?\s*"([a-z_][a-z0-9_]*\.[A-Za-z0-9_]+)"')
_TARGET_CHARS = 60


def is_generic_tool_name(name: Any) -> bool:
    return str(name or "").strip().lower() in GENERIC_NAMES


def tool_target(detail: Any) -> str:
    """The first entity id in a tool call's (shortened JSON) arguments, else ""."""
    found = _ENTITY.search(str(detail or ""))
    return found.group(1)[:_TARGET_CHARS] if found else ""


def name_tool_event(event: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    """The event with its call's real name; remembers start names by call id in ``names``."""
    name = str(event.get("name") or "").strip()
    call_id = str(event.get("id") or event.get("call_id") or "")
    if not is_generic_tool_name(name):
        if call_id:
            names[call_id] = name
        if event.get("phase") == "start" and not event.get("target"):
            target = tool_target(event.get("detail"))
            if target:
                return {**event, "target": target}
        return event
    known = names.get(call_id) if call_id else None
    if not known:
        return event
    text = str(event.get("text") or "")
    if event.get("phase") == "end" or not text:
        failed = bool(event.get("failed")) or "failed" in text.lower()
        text = f"{known} failed" if failed else f"Finished {known}"
    return {**event, "name": known, "text": text}

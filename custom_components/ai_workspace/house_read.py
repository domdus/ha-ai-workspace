"""Read-only Home Assistant tools for users who are not administrators (floating chat).

Since 1.6.8 a non-admin chat never gets Home Assistant's own MCP server (/api/mcp), whose Assist
tools also switch devices and run scripts. It gets this server instead: the tools of Home
Assistant's Assist LLM API that only read (live states, date and time, timer status, templates),
called in process with the user's own context, so Home Assistant checks the user's own rights
and only entities exposed to Assist are seen.

What counts as reading is decided here, in Home Assistant, not by the agent or the prompt:

* A tool Home Assistant annotates (2026.x: ``Tool.annotations``) reads only when it says
  ``read_only``. Home Assistant's default for a tool that declares nothing is "writes".
* Older Home Assistant versions have no annotations: the tool's name decides (task_guard.py,
  the rules of read-only agent tasks); unknown names count as writes.
* Scripts exposed to Assist are never offered: a script can do anything, whatever its name says.

A call to any other tool is refused, also when the agent guesses a name it was not offered.
Cloud agents call ``HouseReadClient`` in process; Claude, Codex and Cursor on the Runtime reach
the same tools over MCP at ``/api/ai_workspace/house/mcp`` with the user's own login.
"""

from __future__ import annotations

import json
import logging
from dataclasses import fields
from typing import Any

from .task_guard import is_read_tool, loop_refusal

logger = logging.getLogger(__name__)

SERVER_NAME = "mcp"
MCP_PATH = "/api/ai_workspace/house/mcp"
API_ID = "assist"
REFUSED = (
    "AI Workspace refused {tool!r}: this user is not a Home Assistant administrator, so this chat "
    "can only read Home Assistant. Say so briefly; the user can use Home Assistant's own controls "
    "or ask an administrator for changes."
)
# Tool classes that run something whatever the tool is called (scripts exposed to Assist).
_ACTION_CLASSES = frozenset({"ActionTool", "ScriptTool", "CallActionTool"})
# Namespaces (Home Assistant 2026.x: "<domain>__<tool>") that never read only.
_ACTION_DOMAINS = frozenset({"script", "automation", "scene", "ai_workspace"})


def is_house_read_tool(tool: Any) -> bool:
    """Whether a tool of Home Assistant's LLM API only reads."""
    name = str(getattr(tool, "name", "") or "")
    domain = name.split("__", 1)[0].lower() if "__" in name else ""
    if not name or type(tool).__name__ in _ACTION_CLASSES or domain in _ACTION_DOMAINS or loop_refusal(name):
        return False
    hints = getattr(tool, "annotations", None)
    if hints is not None and isinstance(getattr(hints, "read_only", None), bool):
        return bool(hints.read_only)
    return is_read_tool(name)


def _llm_context(hass, user_id: str):
    from homeassistant.core import Context
    from homeassistant.helpers import llm

    values = {
        "platform": "ai_workspace",
        "context": Context(user_id=str(user_id or "") or None),
        "language": "*",
        "assistant": "conversation",
        "device_id": None,
        "user_prompt": None,
        "agent_id": None,
    }
    known = {item.name for item in fields(llm.LLMContext)}
    return llm.LLMContext(**{key: value for key, value in values.items() if key in known})


async def read_api(hass, user_id: str):
    """Home Assistant's Assist API for this user, reduced to the tools that read. None when missing."""
    if hass is None or not user_id:
        return None
    from homeassistant.helpers import llm

    try:
        api = await llm.async_get_api(hass, API_ID, _llm_context(hass, user_id))
    except Exception:  # noqa: BLE001 - no Assist API (very old core, conversation not loaded)
        logger.debug("read-only Home Assistant tools unavailable", exc_info=True)
        return None
    api.tools = [tool for tool in list(api.tools or []) if is_house_read_tool(tool)]
    return api


def _schema(tool: Any, serializer: Any) -> dict[str, Any]:
    parameters = getattr(tool, "parameters", None)
    converted: dict[str, Any] = {}
    try:
        import probatio  # Home Assistant 2026.x

        converted = probatio.to_openapi(parameters, custom_serializer=serializer, openapi_version="3.1.0")
    except ImportError:
        try:
            from voluptuous_openapi import convert

            converted = convert(parameters, custom_serializer=serializer)
        except Exception:  # noqa: BLE001
            converted = {}
    except Exception:  # noqa: BLE001
        converted = {}
    schema: dict[str, Any] = {"type": "object", "properties": dict((converted or {}).get("properties") or {})}
    if (converted or {}).get("required"):
        schema["required"] = list(converted["required"])
    return schema


def tool_definition(tool: Any, serializer: Any = None) -> dict[str, Any]:
    return {
        "name": str(tool.name),
        "description": str(getattr(tool, "description", "") or ""),
        "inputSchema": _schema(tool, serializer),
        "annotations": {"readOnlyHint": True},
    }


class HouseReadClient:
    """In-process MCP-like client (same shape as McpHttpClient) for one user's read-only tools."""

    def __init__(self, hass, user_id: str) -> None:
        self.hass = hass
        self.user_id = str(user_id or "")

    async def initialize(self) -> dict[str, Any]:
        return {}

    async def list_tools(self) -> list[dict[str, Any]]:
        api = await read_api(self.hass, self.user_id)
        if api is None:
            return []
        serializer = getattr(api, "custom_serializer", None)
        return [tool_definition(tool, serializer) for tool in api.tools]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """The tool's result as MCP content. Refused (isError) unless it is one of the read tools."""
        wanted = str(name or "")
        api = await read_api(self.hass, self.user_id)
        if api is None or not any(str(tool.name) == wanted for tool in api.tools):
            logger.warning("Refused %s for a user who is not an administrator", wanted)
            return _content(REFUSED.format(tool=wanted), error=True)
        from homeassistant.helpers import llm

        try:
            result = await api.async_call_tool(llm.ToolInput(tool_name=wanted, tool_args=dict(arguments or {})))
        except Exception as exc:  # noqa: BLE001 - HomeAssistantError, invalid arguments
            return _content(f"Error calling tool: {exc}"[:500], error=True)
        data = getattr(result, "data", result)
        return _content(json.dumps(data, ensure_ascii=False, default=str), error=bool(getattr(result, "error", False)))


def _content(text: str, *, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": bool(error)}


def house_mcp_url(hass) -> str:
    from .notes import notes_mcp_url

    return notes_mcp_url(hass).replace("/api/ai_workspace/notes/mcp", MCP_PATH)


def mcp_server_config(hass) -> dict[str, Any]:
    return {"type": "http", "url": house_mcp_url(hass)}

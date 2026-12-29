from __future__ import annotations

import asyncio
from contextvars import ContextVar
import json
import logging
import re
import time
from collections import OrderedDict
from typing import Any, AsyncIterator, Callable

from aiohttp import ClientError, ClientResponse, ClientSession, ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .bps_key import note_guide, prepare_write
from .images import anthropic_user_content, openai_user_content
from .chat_scope import clip_keeping_excerpt, with_prior_excerpt
from .context import as_messages, history_for, tool_call_note
from .local_text import CHAT_ONLY, pick
from .ollama_info import MIN_TOOL_WINDOW, OllamaModel, async_ollama_model
from .local_time import house_zone, stamped_now, time_rule, with_local_offset
from .tool_loading import LOAD_TOOLS, pick_tools, used_tool_names
from .const import (
    CONF_TOOL_TIMEOUT,
    approval_timeout_minutes,
    tool_timeout_seconds,
    MCP_HA_MCP,
    API_ANTHROPIC,
    API_AZURE,
    API_COMPATIBLE,
    API_DEEPSEEK,
    API_GEMINI,
    API_OLLAMA,
    API_OPENAI,
    API_OPENROUTER,
    API_SHORT_LABELS,
    API_XAI,
    DEFAULT_AZURE_API_VERSION,
    workspace_system_prompt,
    READ_ONLY_USER_RULES,
    DOMAIN,
    LOW_TOKEN_PROMPT,
    LOW_TOKEN_MEDIUM_PROMPT,
    TOKEN_MODE_EXTREME,
    TOKEN_MODE_MEDIUM,
    TOKEN_MODE_OFF,
    settings_token_mode,
    token_mode_allows_files,
    token_mode_allows_tools,
    token_mode_checks_house,
    token_mode_clip_user,
    token_mode_history_limit,
    token_mode_reply_limit,
    EFFORT_FAST,
    EFFORT_HIGH,
    EFFORT_HIGH_FAST,
    MCP_COOLVER,
    MCP_CUSTOM,
    MCP_HA,
    default_api_base,
    default_api_model,
    ui_link_instructions,
    with_language_rule,
    with_time_rule,
)
from .coolver import CoolverClient
from .mcp_client import McpError, McpHttpClient, ha_mcp_trouble, with_accept_language
from .mcp_config import (
    OPENAI_TOOL_NAME_MAX,
    is_local_hass_mcp_url,
    openai_tool_name_errors,
    public_tool_names,
    with_mcp_auth,
)
from .mcp_resolve import ha_hosts, ha_mcp_setup_hint, hass_mcp_server_url
from .models import ProviderInfo, Settings
from .redact import redact
from .small_talk import wants_house_tools
from .steer import steer_event, steer_off, steer_ready, take_steers
from .store import Session, Store
from .titles import clean_title, title_prompt
from .mcp_observe import note_mcp_result
from .tool_result import shorten_tool_result
from .usage_cost import TokenUsage, estimate_cost, parse_usage, usage_payload
from .write_guard import block_message, placeholder_write
from .task_guard import task_refusal, task_tool_offered
from .worker_usage import worker_usage_event

logger = logging.getLogger(__name__)

_IDENTITY = (
    "You are {label}, model {model}, in Home Assistant AI Workspace. "
    "If asked which model or provider you are, answer with that provider and that exact model id. "
    "Do not claim to be a different model."
)
_MAX_ROUNDS = 15
_DESC_MAX = 180
_DESC_MAX_MEDIUM = 100
# Writes whose rules live in the description. Matched by name too, because the key only
# appears while HA-MCP's strict mode is on.
_FULL_DESC_TOOL = re.compile(r"ha_config_set_(automation|dashboard|helper|scene|script)$")
# Labels only. Everything else in a schema decides what a valid call looks like.
_SCHEMA_LABELS = frozenset({"title", "$schema", "$comment", "examples"})
_SCHEMA_MAPS = frozenset({"properties", "patternProperties", "$defs", "definitions"})
_SCHEMA_LISTS = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})
_SCHEMA_NODES = frozenset({"items", "additionalProperties", "propertyNames", "contains", "not", "if", "then", "else"})
# HA-MCP hides the acknowledgment key inside ha_get_skill_guide and puts the
# "call that tool" sentence at the end of a long write-tool description. A
# 180-character trim drops it, and the model then asks the user for BestPracticeKey.
_BPS_PARAM = (
    "Call ha_get_skill_guide, copy the acknowledgment key from the top of the result, "
    "and pass it here. Do not ask the user."
)
_BPS_NOTE = (
    " Call ha_get_skill_guide and pass its acknowledgment key as BestPracticeKey. Do not ask the user."
)
_WAIT = re.compile(r"try again in ([\d.]+)\s*(ms|s)", re.I)
_ANTHROPIC_VERSION = "2023-06-01"
_REASONING_EFFORT = {API_OPENAI, API_AZURE, API_GEMINI, API_XAI, API_DEEPSEEK}
_EFFORT_KEYS = ("reasoning_effort", "reasoning", "output_config")
EFFORT_LEVELS = frozenset({"minimal", "low", "medium", "high", "xhigh", "max"})
_CACHE_BODY_KEYS = ("cache_control", "prompt_cache_key", "prompt_cache_options", "prompt_cache_retention")
_CACHE_MARK = {"type": "ephemeral"}
_MCP_TTL = 600.0
_CLOUD_TIMEOUT = 120
_LOCAL_TIMEOUT = 600
# Windows below this get only the core tools at the start.
SMALL_WINDOW = 32_000
# Per chat turn: an Ollama model that cannot use tools runs this turn chat only.
_MODE_OVERRIDE: ContextVar[str] = ContextVar("ai_workspace_mode_override", default="")
# Tool limits of an agent task run (task_guard). None in a normal chat.
_TOOL_POLICY: ContextVar[dict | None] = ContextVar("ai_workspace_tool_policy", default=None)
# The chat this turn belongs to, sent with every MCP tools/call in _meta.
_CONVERSATION: ContextVar[str] = ContextVar("ai_workspace_conversation", default="")
# The chat's user, who answers questions of MCP servers (elicitation) in the chat.
_CHAT_USER: ContextVar[str] = ContextVar("ai_workspace_chat_user", default="")
# A chat of a user who is not an administrator (floating chat): Home Assistant tools that only read.
_READ_ONLY: ContextVar[bool] = ContextVar("ai_workspace_read_only", default=False)


def tool_failed(result: Any) -> bool:
    """True for an MCP tool result that reports an error (isError), the same as a refused call."""
    return isinstance(result, dict) and result.get("isError") is True


def read_only_hint(annotations: Any) -> bool:
    """The server marks the tool as only reading (MCP readOnlyHint, and not destructiveHint)."""
    if not isinstance(annotations, dict):
        return False
    return annotations.get("readOnlyHint") is True and annotations.get("destructiveHint") is not True


def progress_text(params: dict[str, Any]) -> str:
    """What the chat shows for an MCP notifications/progress: its message, else n/total."""
    message = str(params.get("message") or "").strip()
    if message:
        return message[:200]
    progress, total = params.get("progress"), params.get("total")
    if isinstance(progress, (int, float)) and isinstance(total, (int, float)) and total > 0:
        return f"{progress:g}/{total:g}"
    return ""
_MCP_CACHE_MAX = 32
_MCP_CACHE = f"{DOMAIN}_mcp_cache"
_LOCAL_TOOLS = {"catalog", "house-map", "web", "notes", "chats"}
_ERRORS = (McpError, ClientError, TimeoutError, OSError, json.JSONDecodeError, RuntimeError)


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class _StreamUnsupported(Exception):
    pass


def _failure_hints(exc: BaseException) -> dict:
    """What failed, for the agent fallback (fallback.py): the provider's HTTP status, or no connection.

    MCP tool errors carry nothing: a failing tool is never a reason to try another agent.
    """
    if isinstance(exc, McpError):
        return {"tool_error": True}
    if isinstance(exc, ApiError):
        return {"status": exc.status}
    if isinstance(exc, TimeoutError):
        return {"timeout": True}
    if isinstance(exc, (ClientError, OSError)):
        return {"connection": True}
    return {}


def _friendly_api_error(status: int, text: str) -> str:
    """The provider's own message, not the response body around it."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    # Gemini wraps the error object in a list.
    if isinstance(data, list) and data and isinstance(data[0], dict):
        data = data[0]
    err = data.get("error") if isinstance(data, dict) else None
    message = ""
    code = ""
    if isinstance(err, dict):
        message = str(err.get("message") or "")
        code = str(err.get("code") or err.get("type") or "")
    elif isinstance(err, str):
        message = err
    elif isinstance(data, dict):
        message = str(data.get("message") or data.get("detail") or "")
    low = f"{code} {message}".lower()
    if "rate_limit" in low or "rate limit" in low:
        return (
            "The model provider hit a short rate limit. Wait a second and send again. "
            "New OpenAI accounts are often capped at 30,000 tokens per minute; "
            "Home Assistant MCP tool lists use a lot of that budget."
        )
    if message:
        return message.split("Visit https://")[0].strip()
    raw = str(text or "").strip()
    if not raw or data is not None or raw.startswith("<"):
        return f"The model provider returned HTTP {status}."
    return raw[:400]


def _retry_wait(resp, text: str) -> float | None:
    header = resp.headers.get("Retry-After")
    if header:
        try:
            return min(float(header), 5.0)
        except ValueError:
            pass
    match = _WAIT.search(text or "")
    if match:
        value = float(match.group(1))
        if match.group(2).lower() == "ms":
            value /= 1000.0
        return min(value + 0.05, 5.0)
    if resp.status == 429:
        return 0.5
    if resp.status == 503:
        return 1.0
    return None


def _clip(text: str, limit: int) -> str:
    raw = str(text or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1].rstrip() + "…"


def _slim_schema(schema: Any, limit: int | None = _DESC_MAX) -> Any:
    """Shorten descriptions only. Parameters, types, enums and required fields stay as they are."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _SCHEMA_LABELS:
            continue
        if key == "description" and isinstance(value, str):
            out[key] = _clip(value, limit) if limit else value
        elif key in _SCHEMA_MAPS and isinstance(value, dict):
            out[key] = {name: _slim_schema(item, limit) for name, item in value.items()}
        elif key in _SCHEMA_LISTS and isinstance(value, list):
            out[key] = [_slim_schema(item, limit) for item in value]
        elif key in _SCHEMA_NODES:
            out[key] = _slim_schema(value, limit)
        else:
            out[key] = value
    return out


def _gemini_schema(schema: Any) -> Any:
    """Gemini takes a subset of JSON Schema: same parameters and types, without the rest."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in {"default", "additionalProperties", "propertyNames"}:
            continue
        if key == "const":
            out["enum"] = [value]
        elif key in _SCHEMA_MAPS and isinstance(value, dict):
            out[key] = {name: _gemini_schema(item) for name, item in value.items()}
        elif key in _SCHEMA_LISTS and isinstance(value, list):
            out[key] = [_gemini_schema(item) for item in value if not _is_null_schema(item)]
        elif key in _SCHEMA_NODES:
            out[key] = _gemini_schema(value)
        else:
            out[key] = value
    union = out.get("anyOf")
    if isinstance(union, list) and len(union) == 1 and isinstance(union[0], dict):
        del out["anyOf"]
        out = {**union[0], **out}
    return out


def _is_null_schema(schema: Any) -> bool:
    return isinstance(schema, dict) and schema.get("type") == "null"


def _full_description(name: str, schema: dict[str, Any]) -> bool:
    props = schema.get("properties")
    if name == LOAD_TOOLS:
        return True
    return bool(_FULL_DESC_TOOL.search(name)) or (isinstance(props, dict) and "BestPracticeKey" in props)


def _slim_mcp_tools(mcp_tools: list[dict], limit: int = _DESC_MAX) -> list[dict]:
    out = []
    for tool in mcp_tools:
        name = str(tool.get("name") or "")
        if not name:
            continue
        schema = tool.get("inputSchema") or tool.get("input_schema")
        schema = schema if isinstance(schema, dict) else {}
        full = _full_description(name, schema)
        slim = {"type": "object", "properties": {}, **_slim_schema(schema, None if full else limit)}
        description = str(tool.get("description") or name).strip()
        props = slim["properties"]
        if isinstance(props, dict) and isinstance(props.get("BestPracticeKey"), dict):
            props["BestPracticeKey"] = {**props["BestPracticeKey"], "description": _BPS_PARAM}
            description += _BPS_NOTE
        elif not full:
            description = _clip(description, limit)
        out.append(
            {
                "name": name,
                "description": description,
                "inputSchema": slim,
            }
        )
    return out


# Long enough for a status sentence, short enough that an answer still streams soon.
_HOLD_CHARS = 400


class _ReplyText:
    """Shows the first status sentence, then hides text that only leads into another tool call.

    The model keeps that text in its own context; the user sees one status line and the answer.
    """

    def __init__(self, said: list[str]) -> None:
        self._said = said
        self._gap = bool(said)
        self._hold = bool(said)
        self._held: list[str] = []

    def add(self, value: str) -> list[str]:
        if not self._hold:
            return self._show(value)
        self._held.append(value)
        if sum(len(part) for part in self._held) < _HOLD_CHARS:
            return []
        return self._release()

    def finish(self, more_tools: bool) -> list[str]:
        if more_tools:
            self._held.clear()
            return []
        return self._release()

    def _release(self) -> list[str]:
        self._hold = False
        value = "".join(self._held)
        self._held.clear()
        return self._show(value) if value else []

    def _show(self, value: str) -> list[str]:
        out = ["\n\n", value] if self._gap else [value]
        self._gap = False
        self._said.extend(out)
        return out


def tool_end_event(
    name: str, label: str, note: Any, failed: bool, jobs: list[str] | None = None
) -> dict[str, Any]:
    """The chat step for a finished tool call; failed (isError, refused, unreachable) marks it red.

    ``jobs``: marks of the ended / approval-waiting worker jobs the result showed (job_followup.py).
    """
    event: dict[str, Any] = {"type": "tool", "name": name, "phase": "end", "text": f"Finished {label}", "note": note}
    if failed:
        event["failed"] = True
    if jobs:
        event["jobs"] = list(jobs)
    return event


def job_marks_of(name: str, result: Any) -> list[str]:
    """Marks of the worker job states a job tool's full result shows (before it is shortened)."""
    from .job_followup import is_job_tool, marks_in_result

    if not is_job_tool(name):
        return []
    try:
        return marks_in_result(result)
    except Exception:  # noqa: BLE001 - only a notice more
        return []


class McpBundle:
    """One call_tool for every connected MCP server."""

    def __init__(self) -> None:
        self._clients: dict[str, Any] = {}
        self._routes: dict[str, tuple[str, str]] = {}
        self._groups: list[tuple[str, list[str]]] = []
        self._pending: list[tuple[str, list[dict]]] = []
        self._hints: dict[str, dict] = {}
        self.tools: list[dict] = []
        self.picker = None

    def add(self, server: str, client: Any, tools: list[dict]) -> None:
        names = [str(tool.get("name") or "") for tool in tools if tool.get("name")]
        self._clients[server] = client
        self._groups.append((server, names))
        self._pending.append((server, tools))

    def finish(self) -> None:
        self._routes = public_tool_names(self._groups)
        lookup = {route: name for name, route in self._routes.items()}
        merged: list[dict] = []
        truncated = 0
        for server, tools in self._pending:
            for tool in tools:
                raw = str(tool.get("name") or "")
                public = lookup.get((server, raw), raw)
                copied = dict(tool)
                copied["name"] = public
                if isinstance(tool.get("annotations"), dict):
                    self._hints[public] = dict(tool["annotations"])
                if public != raw:
                    note = f"From {server}. "
                    copied["description"] = note + str(copied.get("description") or "")
                if len(raw) > OPENAI_TOOL_NAME_MAX:
                    truncated += 1
                merged.append(copied)
        self.tools = merged
        if truncated:
            logger.info("MCP tools truncated to the OpenAI %s-character name limit: %s", OPENAI_TOOL_NAME_MAX, truncated)

    def original_name(self, name: str) -> str:
        route = self._routes.get(name)
        return route[1] if route else name

    def hints(self, name: str) -> dict:
        """The tool's MCP annotations from tools/list (readOnlyHint, destructiveHint, ...)."""
        return dict(self._hints.get(name) or {})

    @property
    def names(self) -> list[str]:
        return list(self._clients)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None, **extra: Any) -> Any:
        """extra (timeout, on_progress, conversation_id, elicit) only reaches real MCP connections.

        elicit(server, params) asks the user an elicitation/create of this call.
        """
        route = self._routes.get(name)
        if route is None:
            raise McpError(f"No connection has a tool named {name}.")
        server, raw = route
        client = self._clients[server]
        if extra and isinstance(client, McpServer):
            options = dict(extra)
            elicit = options.pop("elicit", None)
            if callable(elicit):

                async def on_elicit(params: dict[str, Any]) -> dict[str, Any]:
                    return await elicit(server, params)

                options["on_elicit"] = on_elicit
            return await client.call_tool(raw, arguments or {}, **options)
        return await client.call_tool(raw, arguments or {})


class McpServer:
    """One open MCP connection, shared by chats and reopened once when its session expires."""

    def __init__(self, http: ClientSession, kind: str, url: str, headers: dict[str, str]) -> None:
        self._http = http
        self._kind = kind
        self._url = url
        self._headers = headers
        self._client: Any = None
        self.tools: list[dict] = []
        self.expires = 0.0
        # Seconds a tool call may stay silent (no answer, no progress); set per connection.
        self.tool_timeout: int | None = None

    async def open(self) -> None:
        if self._kind == MCP_COOLVER:
            client: Any = CoolverClient(self._http, self._url, self._headers)
        else:
            client = McpHttpClient(self._http, self._url, self._headers)
        await client.initialize()
        self.tools = await client.list_tools()
        self._client = client
        self.expires = time.monotonic() + _MCP_TTL

    async def _call(self, name: str, arguments: dict[str, Any], extra: dict[str, Any]) -> Any:
        client = self._client
        if isinstance(client, McpHttpClient):
            options = {
                key: value for key, value in extra.items() if key in {"on_progress", "conversation_id", "on_elicit"}
            }
            options["timeout"] = extra.get("timeout") or self.tool_timeout
            try:
                return await client.call_tool(name, arguments, **options)
            finally:
                if client.tools_changed:
                    # notifications/tools/list_changed: list the tools again on the next turn.
                    self.expires = 0.0
        return await client.call_tool(name, arguments)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None, **extra: Any) -> Any:
        try:
            return await self._call(name, arguments or {}, extra)
        except McpError as exc:
            # Streamable HTTP answers 404 (or 400) once the server forgot our session.
            if exc.status not in {400, 404}:
                raise
        await self.open()
        return await self._call(name, arguments or {}, extra)


async def async_mcp_server(
    hass: HomeAssistant, http: ClientSession, kind: str, url: str, headers: dict[str, str]
) -> McpServer:
    # Server-made texts (approval prompts, elicitation fields) in Home Assistant's language.
    headers = with_accept_language(headers, str(getattr(hass.config, "language", "") or ""))
    cache: OrderedDict = hass.data.setdefault(_MCP_CACHE, OrderedDict())
    key = (kind, url.rstrip("/"), tuple(sorted(headers.items())))
    found = cache.get(key)
    if found is not None and found.expires > time.monotonic():
        cache.move_to_end(key)
        return found
    server = McpServer(http, kind, url, headers)
    await server.open()
    cache[key] = server
    cache.move_to_end(key)
    while len(cache) > _MCP_CACHE_MAX:
        cache.popitem(last=False)
    return server


async def async_check_api_key(
    hass: HomeAssistant,
    provider: str,
    api_key: str,
    api_base: str = "",
    azure_api_version: str = "",
) -> str | None:
    """None when the provider accepts the key, else a form error key."""
    base = (str(api_base or "").strip() or default_api_base(provider)).rstrip("/")
    if not base:
        return None
    key = str(api_key or "").strip()
    headers: dict[str, str] = {}
    url = f"{base}/models"
    if provider == API_ANTHROPIC:
        headers = {"x-api-key": key, "anthropic-version": _ANTHROPIC_VERSION}
    elif provider == API_AZURE:
        version = str(azure_api_version or DEFAULT_AZURE_API_VERSION).strip()
        url = f"{base}/openai/models?api-version={version}"
        headers = {"api-key": key}
    elif provider == API_OPENROUTER:
        url = f"{base}/key"
        headers = {"Authorization": f"Bearer {key}"}
    elif key:
        headers = {"Authorization": f"Bearer {key}"}
    try:
        resp = await async_get_clientsession(hass).get(url, headers=headers, timeout=ClientTimeout(total=10))
        status = resp.status
        resp.release()
    except (ClientError, TimeoutError, OSError):
        return "cannot_connect"
    if status in {401, 403}:
        return "invalid_auth"
    return None


# Gateways answer a model the key may not use with 400, 403 or 404 and say so in the body.
_MODEL_WORDS = re.compile(r"model|deployment|not (?:allowed|permitted|enabled)|access", re.IGNORECASE)


def _server_message(body: Any, raw: str) -> str:
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        text = error.get("message") or error.get("code") or ""
    elif isinstance(error, str):
        text = error
    elif isinstance(body, dict):
        text = body.get("message") or body.get("detail") or ""
    else:
        text = ""
    text = str(text or raw or "").strip()
    return re.sub(r"\s+", " ", text)[:300]


async def async_check_model(
    hass: HomeAssistant, provider: str, api_key: str, api_base: str, model: str
) -> str | None:
    """None when the server takes one tiny chat turn with this model, else the server's own words.

    Only a rejection that names the model counts. Anything else (network, odd limits) is left to the
    first real chat, so a server with unusual rules never blocks saving.
    """
    base = (str(api_base or "").strip() or default_api_base(provider)).rstrip("/")
    model = str(model or "").strip()
    if not base or not model:
        return None
    key = str(api_key or "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    payload = {"model": model, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 16}
    try:
        async with async_get_clientsession(hass).post(
            f"{base}/chat/completions", json=payload, headers=headers, timeout=ClientTimeout(total=20)
        ) as resp:
            if resp.status < 400 or resp.status not in {400, 401, 403, 404, 422}:
                return None
            raw = await resp.text()
    except (ClientError, TimeoutError, OSError):
        return None
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    message = _server_message(body, raw)
    if not message or not _MODEL_WORDS.search(message):
        return None
    return message


def _tool_label(name: str) -> str:
    raw = str(name or "tool").strip() or "tool"
    if raw.lower() == "mcp":
        return "MCP"
    return raw


def _openai_tools(mcp_tools: list[dict], limit: int = _DESC_MAX, gemini: bool = False) -> list[dict]:
    out = []
    for tool in _slim_mcp_tools(mcp_tools, limit):
        out.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": _gemini_schema(tool["inputSchema"]) if gemini else tool["inputSchema"],
                },
            }
        )
    bad = openai_tool_name_errors([str((item.get("function") or {}).get("name") or "") for item in out])
    if bad:
        logger.error(
            "OpenAI tool names invalid (max %s characters, [A-Za-z0-9_-]): %s",
            OPENAI_TOOL_NAME_MAX,
            ", ".join(bad),
        )
        raise McpError(
            "An MCP tool name is longer than OpenAI allows (64 characters). "
            "Disable one MCP connection or shorten its title."
        )
    return out


def _mark_last_tool(tools: list[dict], mark: dict | None = None) -> list[dict]:
    if not tools:
        return tools
    out = [dict(item) for item in tools]
    out[-1] = {**out[-1], "cache_control": dict(mark or _CACHE_MARK)}
    return out


def _cached_text_block(text: str, mark: dict | None = None) -> dict[str, Any]:
    return {"type": "text", "text": text, "cache_control": dict(mark or _CACHE_MARK)}


def _openai_output_limit_key(model: str) -> str:
    """GPT-5 / o-series Chat Completions reject max_tokens."""
    ident = str(model or "").rsplit("/", 1)[-1].lower().strip()
    if ident.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4", "codex")):
        return "max_completion_tokens"
    return "max_tokens"


def _apply_openai_reply_limit(payload: dict[str, Any], model: str, limit: int | None) -> None:
    """Cap visible length on classic Chat Completions. Skip GPT-5 / o-series:

    Those models count hidden reasoning against max_completion_tokens, so a
    256/1024 brevity cap finishes the turn with tools billed and no text.
    """
    if not limit:
        return
    key = _openai_output_limit_key(model)
    if key == "max_completion_tokens":
        return
    payload[key] = limit


def _rewrite_output_limit(body: dict, text: str) -> bool:
    """Swap max_tokens / max_completion_tokens when the model names the other one."""
    low = text.lower()
    if "max_tokens" in body and "max_completion_tokens" in low:
        body["max_completion_tokens"] = body.pop("max_tokens")
        return True
    if "max_completion_tokens" in body and (
        "unknown" in low or "unsupported" in low or "unrecognized" in low or "not supported" in low
    ) and "use 'max_completion_tokens'" not in low and "use max_completion_tokens" not in low:
        body["max_tokens"] = body.pop("max_completion_tokens")
        return True
    return False


_CACHE_HOUR = {"type": "ephemeral", "ttl": "1h"}


class _Spent:
    """What a turn has used so far, so a stopped or failed turn still counts what it spent."""

    def __init__(self) -> None:
        self.usage: TokenUsage | None = None
        self.reported = False

    def take(self) -> TokenUsage | None:
        if self.reported or self.usage is None or self.usage.empty():
            return None
        self.reported = True
        return self.usage


def _cache_marks(body: dict) -> list[dict]:
    marks: list[dict] = []
    for tool in body.get("tools") or []:
        if isinstance(tool, dict) and isinstance(tool.get("cache_control"), dict):
            marks.append(tool["cache_control"])
    system = body.get("system")
    for block in system if isinstance(system, list) else []:
        if isinstance(block, dict) and isinstance(block.get("cache_control"), dict):
            marks.append(block["cache_control"])
    return marks


def _strip_cache_ttl(body: dict) -> bool:
    """Fall back from the 1-hour cache to the default 5 minutes. True when a ttl was removed."""
    changed = False
    for mark in _cache_marks(body):
        if mark.pop("ttl", None) is not None:
            changed = True
    return changed


def _strip_prompt_cache(body: dict) -> bool:
    """Drop cache markers in place. True when something was removed."""
    changed = False
    for key in _CACHE_BODY_KEYS:
        if key in body:
            body.pop(key)
            changed = True
    tools = body.get("tools")
    if isinstance(tools, list):
        for tool in tools:
            if isinstance(tool, dict) and tool.pop("cache_control", None) is not None:
                changed = True
    system = body.get("system")
    if isinstance(system, list):
        for block in system:
            if isinstance(block, dict) and block.pop("cache_control", None) is not None:
                changed = True
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.pop("cache_control", None) is not None:
                    changed = True
    return changed


def _anthropic_tools(mcp_tools: list[dict], limit: int = _DESC_MAX) -> list[dict]:
    out = []
    for tool in _slim_mcp_tools(mcp_tools, limit):
        out.append(
            {
                "name": tool["name"],
                "description": tool["description"],
                "input_schema": tool["inputSchema"],
            }
        )
    return out


def _failed_reply(row) -> bool:
    if row.role != "assistant":
        return False
    try:
        events = json.loads(row.events or "[]")
    except json.JSONDecodeError:
        return False
    if not isinstance(events, list):
        return False
    errors = [str(item.get("message") or "") for item in events if isinstance(item, dict) and item.get("type") == "error"]
    if not errors:
        return False
    content = str(row.content or "").strip()
    return not content or content in errors


def _history_messages(
    rows, mode: str, model: str = "", settings=None, window: int = 0, zone=None
) -> list[dict[str, str]]:
    """Earlier turns sized to the model's context window, see context.py."""
    history = history_for(
        rows,
        mode=mode,
        model=model,
        provider=str(getattr(settings, "api_provider", "") or ""),
        manual_window=window or int(getattr(settings, "context_window", 0) or 0),
        zone=zone,
    )
    if history.dropped:
        logger.debug("history left out %s older turn(s) behind a digest", history.dropped)
    return as_messages(history)


def chat_only_note(model: str, local: OllamaModel, language: str = "") -> str:
    """Why an Ollama model answers without tools, or "" when it can use them."""
    no_tools, small = pick(CHAT_ONLY, language)
    if local.tools is False:
        return no_tools.format(model=model)
    if local.tools and local.running and local.running < MIN_TOOL_WINDOW:
        return small.format(model=model, size=f"{local.running:,}".replace(",", "."))
    return ""


def _said_before(rows, note: str) -> bool:
    return any(
        str(getattr(row, "role", "")) == "assistant" and note in str(getattr(row, "content", "") or "")
        for row in rows or []
    )


async def _sse(resp: ClientResponse) -> AsyncIterator[tuple[str, str]]:
    """(event, data) pairs from a server-sent event stream."""
    event = ""
    data: list[str] = []
    buffer = b""

    def line_of(raw: bytes) -> str:
        return raw.decode("utf-8", errors="replace").rstrip("\r")

    async for chunk in resp.content.iter_any():
        buffer += chunk
        while b"\n" in buffer:
            raw, buffer = buffer.split(b"\n", 1)
            line = line_of(raw)
            if not line:
                if data:
                    yield event, "\n".join(data)
                event, data = "", []
            elif line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip())
    tail = line_of(buffer)
    if tail.startswith("data:"):
        data.append(tail[5:].lstrip())
    if data:
        yield event, "\n".join(data)


def _clean_blocks(blocks: list[dict]) -> list[dict]:
    """Anthropic rejects empty text blocks when they are sent back."""
    return [block for block in blocks if block.get("type") != "text" or str(block.get("text") or "")]


class ApiProvider:
    def __init__(self, hass: HomeAssistant, settings: Settings, store: Store) -> None:
        self.hass = hass
        self.settings = settings
        self.store = store
        self._stream = True
        self._effort = True
        self._force = True
        self._prompt_cache = True
        self._unbilled: dict[str, TokenUsage] = {}
        self._cache_hour = bool(getattr(settings, "cache_1h", False)) and settings.api_provider == API_ANTHROPIC
        reason = None
        needs_key = settings.api_provider not in {API_OLLAMA, API_COMPATIBLE}
        if needs_key and not settings.api_key:
            reason = "Add an API key on this agent."
        elif settings.api_provider == API_AZURE and not (settings.api_base and settings.model):
            reason = "Azure needs the endpoint and the deployment name."
        elif self.settings.mcp_kind == MCP_CUSTOM and not settings.mcp_servers:
            reason = "Add an MCP connection on the AI Workspace integration."
        elif self.settings.mcp_kind == MCP_COOLVER and not settings.mcp_token:
            reason = "Set the Vibecode Agent Key on the AI Workspace integration."
        label = settings.agent_title or f"{self._label()} ({self._model()})"
        self.info = ProviderInfo(
            id=settings.agent_id or "api",
            label=label,
            available=reason is None,
            reason=reason,
            title=settings.agent_title or self._label(),
            model=self._model(),
            provider=settings.api_provider,
        )

    def _label(self) -> str:
        return API_SHORT_LABELS.get(self.settings.api_provider, "OpenAI")

    def _tool_body(self, result: Any, name: str = "") -> str:
        text, kind = shorten_tool_result(
            result, enabled=bool(getattr(self.settings, "shorten_mcp_results", True))
        )
        note_mcp_result(self.hass, tool=name, kind=kind, agent=self._label())
        return text

    def _http(self) -> ClientSession:
        return async_get_clientsession(self.hass)

    def _base(self) -> str:
        configured = (self.settings.api_base or "").strip().rstrip("/")
        if configured:
            return configured
        return default_api_base(self.settings.api_provider) or "https://api.openai.com/v1"

    def _chat_url(self) -> str:
        if self.settings.api_provider == API_AZURE:
            version = (self.settings.azure_api_version or DEFAULT_AZURE_API_VERSION).strip()
            return (
                f"{self._base()}/openai/deployments/{self._model()}/chat/completions"
                f"?api-version={version}"
            )
        return f"{self._base()}/chat/completions"

    def _auth_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        key = self.settings.api_key
        if not key:
            return headers
        if self.settings.api_provider == API_AZURE:
            headers["api-key"] = key
        else:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _anthropic_headers(self) -> dict[str, str]:
        return {
            "x-api-key": self.settings.api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
            "Content-Type": "application/json",
        }

    def _effort_body(self, payload: dict[str, Any]) -> None:
        effort = (self.settings.effort or "").strip().lower()
        if not self._effort or not effort:
            return
        if effort in {EFFORT_FAST, EFFORT_HIGH, EFFORT_HIGH_FAST}:
            # The older agent choices: Fast is low, High and High fast are high.
            level = "low" if effort == EFFORT_FAST else "high"
        elif effort in EFFORT_LEVELS:
            level = effort
        else:
            return
        provider = self.settings.api_provider
        if provider == API_ANTHROPIC:
            # Claude has no minimal: low is its lowest level.
            payload["output_config"] = {"effort": "low" if level == "minimal" else level}
        elif provider == API_OPENROUTER:
            payload["reasoning"] = {"effort": level}
        elif provider in _REASONING_EFFORT:
            payload["reasoning_effort"] = level

    def _model(self) -> str:
        model = (self.settings.model or "").strip()
        if model:
            return model
        return default_api_model(self.settings.api_provider)

    def _token_mode(self) -> str:
        return _MODE_OVERRIDE.get() or settings_token_mode(self.settings)

    def _tool_text_limit(self) -> int:
        return _DESC_MAX_MEDIUM if self._token_mode() == TOKEN_MODE_MEDIUM else _DESC_MAX

    def _wants_prompt_cache(self) -> bool:
        return (
            bool(self._prompt_cache)
            and bool(getattr(self.settings, "prompt_cache", True))
            and self.settings.api_provider != API_OLLAMA
        )

    def _prompt_cache_key(self) -> str:
        agent = str(getattr(self.settings, "agent_id", "") or self.settings.api_provider)
        return f"ai-workspace:{agent}:{self.settings.api_provider}"

    def _apply_prompt_cache(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._wants_prompt_cache():
            return payload
        provider = self.settings.api_provider
        if provider == API_ANTHROPIC:
            # Tools and the system prompt are the same on every turn. With the 1-hour option
            # they stay cached over a coffee break; the growing chat after them keeps the
            # default 5 minutes (Anthropic wants the longer cache first, which this order is).
            mark = dict(_CACHE_HOUR) if self._cache_hour else dict(_CACHE_MARK)
            payload["cache_control"] = dict(_CACHE_MARK)
            system = payload.get("system")
            if isinstance(system, str) and system.strip():
                payload["system"] = [_cached_text_block(system, mark)]
            if payload.get("tools"):
                payload["tools"] = _mark_last_tool(payload["tools"], mark)
            return payload
        payload["prompt_cache_key"] = self._prompt_cache_key()
        if provider == API_OPENROUTER:
            if payload.get("tools"):
                payload["tools"] = _mark_last_tool(payload["tools"])
            messages = payload.get("messages")
            if isinstance(messages, list) and messages:
                first = messages[0]
                if isinstance(first, dict) and first.get("role") == "system" and isinstance(first.get("content"), str):
                    messages[0] = {"role": "system", "content": [_cached_text_block(first["content"])]}
        return payload

    def _system(self, origin: str = "", language: str = "", admin: bool = True) -> str:
        return with_time_rule(self._system_text(origin, language, admin), time_rule(house_zone(self.hass)))

    def _system_text(self, origin: str, language: str, admin: bool) -> str:
        mode = self._token_mode()
        if mode == TOKEN_MODE_EXTREME:
            return with_language_rule(LOW_TOKEN_PROMPT, language)
        if mode == TOKEN_MODE_MEDIUM:
            from .notes import notes_prompt

            extra = notes_prompt(self.settings, admin=admin, write=admin)
            if _READ_ONLY.get():
                extra = f"{extra}\n\n{READ_ONLY_USER_RULES}".strip()
            head = f"{LOW_TOKEN_MEDIUM_PROMPT}\n\n{extra}".strip() if extra else LOW_TOKEN_MEDIUM_PROMPT
            text = f"{head}\n\n{ui_link_instructions(origin)}"
            return with_language_rule(text, language)
        identity = _IDENTITY.format(label=self._label(), model=self._model())
        body = workspace_system_prompt(self.settings, admin=admin, read_only=_READ_ONLY.get())
        text = f"{identity}\n\n{body}\n\n{ui_link_instructions(origin)}"
        return with_language_rule(text, language)

    def _public(self, exc: BaseException) -> str:
        text = str(exc).strip()
        if isinstance(exc, TimeoutError):
            return "The provider did not answer in time. Try again, or pick a faster model."
        if not text:
            text = type(exc).__name__
        return redact(text, [self.settings.api_key, self.settings.cursor_api_key, self.settings.mcp_token])

    def _servers(self, access_token: str, admin: bool, read_only: bool = False) -> dict[str, dict[str, Any]]:
        if read_only:
            # Never Home Assistant's own /api/mcp (it switches devices): HouseReadClient instead.
            return {}
        if admin:
            servers = dict(self.settings.mcp_servers)
        elif self.hass is not None and "mcp_server" in self.hass.config.components:
            servers = {"mcp": {"type": "http", "url": hass_mcp_server_url(self.hass)}}
        else:
            servers = {}
        signed = with_mcp_auth(servers, access_token=access_token, ha_hosts=ha_hosts(self.hass))
        return {name: cfg for name, cfg in signed.items() if not self._skip_unloaded_hass_mcp(name, cfg)}

    def _skip_unloaded_hass_mcp(self, name: str, cfg: dict[str, Any]) -> bool:
        """Built-in /api/mcp is gone when the mcp_server integration is not loaded."""
        if self.hass is None:
            return False
        url = str((cfg or {}).get("url") or "")
        if not is_local_hass_mcp_url(url, ha_hosts(self.hass)):
            return False
        if "mcp_server" in self.hass.config.components:
            return False
        logger.info("MCP connection %s skipped: Home Assistant MCP Server is not loaded", name)
        return True

    def _server_kind(self, name: str, admin: bool) -> str:
        if name == "mcp":
            return str(self.settings.mcp_kind or "") if admin else MCP_HA
        for row in self.settings.mcp_rows:
            if row.get("name") == name and not row.get("primary"):
                return str(row.get("kind") or "")
        return MCP_CUSTOM

    async def _open_tools(
        self,
        http: ClientSession,
        access_token: str,
        admin: bool,
        user_id: str = "",
        session_id: str = "",
        read_only: bool = False,
    ) -> tuple[McpBundle, list[str], str]:
        """read_only (a user who is not an administrator): Home Assistant tools that only read, run
        with the user's own rights (house_read.py), and the user's own chats. Nothing else."""
        bundle = McpBundle()
        skipped: list[str] = []
        first_error = ""
        if read_only:
            admin = False
            if user_id and self.hass is not None:
                from .house_read import HouseReadClient

                house = HouseReadClient(self.hass, user_id)
                bundle.add("home-assistant", house, await house.list_tools())
        for name, cfg in self._servers(access_token, admin, read_only).items():
            url = str(cfg.get("url") or "")
            if name in _LOCAL_TOOLS or not url:
                continue
            label = "home-assistant" if name == "mcp" else name
            kind = self._server_kind(name, admin)
            try:
                server = await async_mcp_server(self.hass, http, kind, url, dict(cfg.get("headers") or {}))
                server.tool_timeout = tool_timeout_seconds(cfg.get(CONF_TOOL_TIMEOUT))
            except _ERRORS as exc:
                reason = self._public(exc)
                if kind == MCP_HA_MCP:
                    reason = f"{reason} {ha_mcp_trouble(exc, ha_mcp_setup_hint(self.hass))}".strip()
                logger.warning("MCP connection %s skipped: %s", label, reason)
                skipped.append(label)
                first_error = first_error or reason
                continue
            bundle.add(label, server, server.tools)
        if admin and self.settings.house_map:
            from .house_map import HouseMapClient

            local = HouseMapClient(self.hass, self.store)
            bundle.add("catalog", local, await local.list_tools())
        if admin and self.settings.notes:
            from .notes import NotesClient

            notes = NotesClient(self.hass, admin=admin)
            bundle.add("notes", notes, await notes.list_tools())
        if user_id and self.store is not None and self.hass is not None:
            from .chat_tools import ChatsClient

            chats = ChatsClient(self.hass, self.store, user_id, session_id, admin=admin and not read_only)
            bundle.add("chats", chats, await chats.list_tools())
        if admin and self.settings.allow_internet:
            from .web_tools import WebClient

            web = WebClient(self.hass)
            bundle.add("web", web, await web.list_tools())
        bundle.finish()
        return bundle, skipped, first_error

    async def _invoke_tool(self, mcp, name: str, args: Any, on_tool: Callable | None, extra: dict | None = None):
        payload = args if isinstance(args, dict) else {}
        # Progress, timeout and conversation id are for real MCP connections (through McpBundle).
        extra = dict(extra or {}) if isinstance(mcp, McpBundle) else {}
        original = mcp.original_name(name)
        hints = mcp.hints(name) if isinstance(mcp, McpBundle) else {}
        refused = task_refusal(original, payload, _TOOL_POLICY.get(), hints)
        if refused:
            logger.warning("Task run refused %s", name)
            return {"content": [{"type": "text", "text": refused}], "isError": True}
        blocked = placeholder_write(original, payload)
        if blocked:
            logger.warning("Refused %s: placeholder %r the user did not ask for", name, blocked)
            return {"content": [{"type": "text", "text": block_message(blocked)}], "isError": True}
        prepared = prepare_write(original, payload)
        if prepared is not payload:
            logger.debug("Passed the guide key on to %s", name)
            payload = prepared
        timed = with_local_offset(payload, house_zone(self.hass))
        if timed is not payload:
            logger.debug("Added the house's UTC offset to the times in %s", name)
            payload = timed
        if on_tool is None or read_only_hint(hints):
            # readOnlyHint: the server says the tool changes nothing, so no Change History snapshot.
            result = await (mcp.call_tool(name, payload, **extra) if extra else mcp.call_tool(name, payload))
        else:

            async def call(_tool_name: str, tool_args: dict) -> Any:
                return await (mcp.call_tool(name, tool_args, **extra) if extra else mcp.call_tool(name, tool_args))

            result = await on_tool(original, payload, call)
        note_guide(original, result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str))
        return result

    def _elicitor(self) -> Callable | None:
        """Ask the chat's user what an MCP server wants to know (elicitation), with a chat card.

        None for agent task runs (nobody watches them; the server gets cancel) and without a chat.
        """
        session_id = _CONVERSATION.get()
        user_id = _CHAT_USER.get()
        if self.hass is None or self.store is None or not session_id or not user_id or _TOOL_POLICY.get():
            return None
        hass = self.hass
        timeout = approval_timeout_minutes(getattr(self.settings, "approval_timeout_minutes", None)) * 60

        async def elicit(server: str, params: dict[str, Any]) -> dict[str, Any]:
            from .approvals import ask

            return await ask(
                hass, session_id=session_id, user_id=user_id, server=server, params=params, timeout=timeout
            )

        return elicit

    async def _tool_steps(
        self, mcp, name: str, args: Any, on_tool: Callable | None, outcome: dict[str, Any]
    ) -> AsyncIterator[dict]:
        """Run one tool call and yield its MCP progress for the chat; the result lands in outcome.

        Stopping the chat cancels the call, and the MCP client tells the server (notifications/cancelled).
        """
        queue: asyncio.Queue = asyncio.Queue()

        def on_progress(params: dict[str, Any]) -> None:
            text = progress_text(params)
            if text:
                queue.put_nowait({"text": text, "progress": params.get("progress"), "total": params.get("total")})

        extra: dict[str, Any] = {"on_progress": on_progress, "conversation_id": _CONVERSATION.get()}
        elicit = self._elicitor()
        if elicit is not None:
            extra["elicit"] = elicit
        task = asyncio.ensure_future(self._invoke_tool(mcp, name, args, on_tool, extra))
        try:
            while True:
                getter = asyncio.ensure_future(queue.get())
                done, _pending = await asyncio.wait({task, getter}, return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    step = getter.result()
                    yield {"type": "tool_progress", "name": name, **step}
                else:
                    getter.cancel()
                if task in done:
                    break
        finally:
            if not task.done():
                task.cancel()
        outcome["result"] = task.result()

    async def send(
        self,
        session: Session,
        message: str,
        on_agent_id: Callable[[str], None],
        access_token: str | None = None,
        frontend_origin: str | None = None,
        images: list[dict] | None = None,
        language: str = "",
        tools: bool | None = None,
        admin: bool = True,
        force_tools: bool = False,
        on_tool: Callable | None = None,
        tool_policy: dict | None = None,
        read_only: bool = False,
    ) -> AsyncIterator[dict]:
        """force_tools makes the first round call a tool, so house answers come from live data.

        tool_policy: limits of an agent task run (see task_guard); the model never sees refused tools.
        read_only: a chat of a user who is not an administrator (house_read.py): read tools only.
        """
        if read_only:
            admin = False
        _READ_ONLY.set(bool(read_only))
        _TOOL_POLICY.set(dict(tool_policy) if tool_policy else None)
        _CONVERSATION.set(str(getattr(session, "id", "") or ""))
        _CHAT_USER.set(str(getattr(session, "user_id", "") or ""))
        origin = str(frontend_origin or "").strip()
        language = str(language or "")
        pictures = list(images or [])
        on_agent_id(self.info.id)
        if not self.info.available:
            yield {"type": "error", "message": self.info.reason}
            return
        http = self._http()
        mode = self._token_mode()
        window = int(getattr(self.settings, "context_window", 0) or 0)
        note = ""
        if self.settings.api_provider == API_OLLAMA and self.hass is not None:
            local = await async_ollama_model(self.hass, self._base(), self._model())
            window = window or int(local.window or 0)
            note = chat_only_note(self._model(), local, language) if mode != TOKEN_MODE_EXTREME else ""
            if note:
                # Chat only for this turn: tools would not work or would not fit.
                mode = TOKEN_MODE_EXTREME
                _MODE_OVERRIDE.set(mode)
        clip = token_mode_clip_user(mode)
        if clip:
            # An excerpt from another chat comes after the message and is never clipped with it.
            message = clip_keeping_excerpt(message, clip, _clip)
        if not token_mode_allows_files(mode):
            pictures = []
        use_tools = (wants_house_tools(message) if tools is None else bool(tools)) or bool(pictures)
        history = []
        rows: list = []
        bundle = McpBundle()
        if self.hass is not None and self.store is not None and (token_mode_history_limit(mode) or note):
            rows = await self.hass.async_add_executor_job(self.store.list_messages, session.id)
        if token_mode_history_limit(mode) and rows:
            history = _history_messages(rows, mode, self._model(), self.settings, window, house_zone(self.hass))
            if not tool_policy:
                # Not for task runs (tool_policy): no excerpt from another chat, not even an earlier one.
                history = with_prior_excerpt(history, rows, message)
        yield {"type": "status", "text": "Working"}
        if note and not _said_before(rows, note):
            # Once per chat, so the user knows why the agent cannot see the house.
            yield {"type": "text", "delta": f"{note}\n\n"}
        if use_tools and token_mode_allows_tools(mode):
            bundle, skipped, first_error = await self._open_tools(
                http,
                str(access_token or ""),
                admin,
                str(getattr(session, "user_id", "") or ""),
                session.id,
                read_only=bool(read_only),
            )
            if skipped and not bundle.names:
                yield {"type": "error", "message": first_error}
                return
            if skipped:
                yield {"type": "status", "text": f"Not reachable, continuing without: {', '.join(skipped)}"}
            if tool_policy:
                bundle.tools = [
                    tool for tool in bundle.tools if task_tool_offered(
                        bundle.original_name(tool["name"]), tool_policy, tool.get("annotations")
                    )
                ]
        logger.info(
            "api chat provider=%s model=%s mcp=%s tools=%s token_mode=%s prompt_cache=%s",
            self.settings.api_provider,
            self._model(),
            ", ".join(bundle.names) or "none",
            len(bundle.tools),
            mode,
            int(self._wants_prompt_cache()),
        )
        if bundle.tools:
            logger.debug("MCP OpenAI tool names: %s", ", ".join(tool["name"] for tool in bundle.tools))
        if bundle.tools and bool(getattr(self.settings, "tools_on_demand", True)):
            recent = " ".join(str(item.get("content") or "") for item in history[-2:] if item.get("role") == "user")
            bundle.picker = pick_tools(
                bundle.tools, f"{message}\n{recent}", used_tool_names(rows), small=bool(window) and window < SMALL_WINDOW
            )
            if bundle.picker is not None:
                logger.info(
                    "tools on demand: %s of %s sent at start", len(bundle.picker.visible()) - 1, len(bundle.tools)
                )
        loop = self._anthropic if self.settings.api_provider == API_ANTHROPIC else self._openai
        force = bool(force_tools) and token_mode_checks_house(mode, self.settings.check_house) and not pictures
        # Stamped like the history turns, so this message reads the same when it is history next turn.
        sent = stamped_now(message, house_zone(self.hass))
        from .notes import remember_nudge

        nudge = remember_nudge(self.settings, message, admin=admin)
        if nudge:
            sent = f"{sent}\n\n{nudge}"
        spent = _Spent()
        try:
            async for event in loop(
                http, history, sent, bundle, origin, pictures, language, admin, force, on_tool, spent=spent
            ):
                yield event
        except _ERRORS as exc:
            logger.warning("api provider failed: %s", self._public(exc))
            # The requests that finished before the failure were billed.
            unbilled = spent.take()
            if unbilled is not None:
                yield usage_payload(unbilled)
            yield {"type": "error", "message": self._public(exc), **_failure_hints(exc)}
        finally:
            # A fallback agent or the next turn decides for itself whether it can be steered.
            steer_off()
            if note:
                _MODE_OVERRIDE.set("")
            # Stopped, or failed outside the handled errors: keep it for the caller to record.
            left = spent.take()
            if left is not None:
                self._unbilled[session.id] = left
                while len(self._unbilled) > 50:
                    self._unbilled.pop(next(iter(self._unbilled)))

    def take_unbilled(self, session_id: str) -> TokenUsage | None:
        """Usage of finished requests in a turn that was stopped before it reported them."""
        return self._unbilled.pop(str(session_id or ""), None)

    async def suggest_title(self, user: str, assistant: str = "") -> str | None:
        if not self.info.available or self._token_mode() != TOKEN_MODE_OFF:
            return None
        prompt = title_prompt(user, assistant)
        system = "You write short chat titles. Reply with the title only."
        http = self._http()
        try:
            if self.settings.api_provider == API_ANTHROPIC:
                data = await self._post(
                    http,
                    f"{self._base()}/messages",
                    self._anthropic_headers(),
                    {
                        "model": self._model(),
                        "max_tokens": 32,
                        "system": system,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                    timeout=8,
                    attempts=1,
                )
                blocks = data.get("content") or []
                raw = "".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")
            else:
                limit_key = _openai_output_limit_key(self._model())
                title_limit = 256 if limit_key == "max_completion_tokens" else 32
                data = await self._post(
                    http,
                    self._chat_url(),
                    self._auth_headers(),
                    {
                        "model": self._model(),
                        limit_key: title_limit,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": prompt},
                        ],
                    },
                    timeout=8,
                    attempts=1,
                )
                raw = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        except Exception:
            logger.debug("title generation failed", exc_info=True)
            return None
        return clean_title(raw) or None

    async def _openai(
        self,
        http: ClientSession,
        history,
        message: str,
        mcp: McpBundle,
        origin: str,
        images: list[dict],
        language: str,
        admin: bool,
        force: bool = False,
        on_tool: Callable | None = None,
        spent: "_Spent | None" = None,
    ) -> AsyncIterator[dict]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._system(origin, language, admin)}]
        messages.extend(history)
        messages.append({"role": "user", "content": openai_user_content(message, images)})
        picker = getattr(mcp, "picker", None)

        def tool_list() -> list[dict]:
            shown_tools = picker.visible() if picker is not None else mcp.tools
            return _openai_tools(shown_tools, self._tool_text_limit(), self.settings.api_provider == API_GEMINI)

        tools = tool_list()
        if tools:
            # Messages sent while this turn runs come in after a tool step (steer.py).
            steer_ready()
        url = self._chat_url()
        headers = self._auth_headers()
        said: list[str] = []
        usage = TokenUsage(model=self._model())
        reply_limit = token_mode_reply_limit(self._token_mode())
        for round_no in range(_MAX_ROUNDS + 1):
            last = round_no == _MAX_ROUNDS
            payload: dict[str, Any] = {"model": self._model(), "messages": messages}
            if reply_limit:
                _apply_openai_reply_limit(payload, self._model(), reply_limit)
            else:
                self._effort_body(payload)
            if tools:
                payload["tools"] = tools
                if last:
                    payload["tool_choice"] = "none"
                else:
                    if round_no == 0 and force and self._force:
                        payload["tool_choice"] = "required"
                    if self.settings.api_provider == API_OPENAI:
                        payload["parallel_tool_calls"] = False
            payload = self._apply_prompt_cache(payload)
            reply: dict[str, Any] = {}
            shown = _ReplyText(said)
            async for kind, value in self._openai_round(http, url, headers, payload):
                if kind == "usage":
                    # Priced per request: a long-context rate depends on this request's size.
                    usage = usage.add(estimate_cost(value, model=self._model()))
                    if spent is not None:
                        spent.usage = usage
                    continue
                if kind == "message":
                    reply = value
                    continue
                for delta in shown.add(value):
                    yield {"type": "text", "delta": delta}
            calls = reply.get("tool_calls") or []
            for delta in shown.finish(bool(calls) and not last):
                yield {"type": "text", "delta": delta}
            if calls and not last:
                messages.append({"role": "assistant", "content": reply.get("content") or None, "tool_calls": calls})
                for call in calls:
                    fn = call.get("function") or {}
                    name = str(fn.get("name") or "tool")
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    if picker is not None and name == LOAD_TOOLS:
                        messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": picker.load(args)})
                        tools = tool_list()
                        continue
                    if picker is not None and picker.add(name):
                        tools = tool_list()
                    label = _tool_label(mcp.original_name(name))
                    yield {"type": "tool", "name": name, "phase": "start", "text": f"Calling {label}..."}
                    worker = None
                    failed = False
                    seen_jobs: list[str] = []
                    try:
                        outcome: dict[str, Any] = {}
                        async for step in self._tool_steps(mcp, name, args, on_tool, outcome):
                            yield step
                        result = outcome["result"]
                        failed = tool_failed(result)
                        # Read before shortening: the worker's usage sits in the full result.
                        worker = worker_usage_event(mcp.original_name(name), args, result)
                        seen_jobs = job_marks_of(mcp.original_name(name), result)
                        body = self._tool_body(result, name)
                    except _ERRORS as exc:
                        failed = True
                        body = self._public(exc)
                    yield tool_end_event(
                        name, label, tool_call_note(mcp.original_name(name), args, body), failed, seen_jobs
                    )
                    if worker is not None:
                        yield worker
                    messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": body})
                for event in self._openai_steers(messages):
                    yield event
                continue
            break
        text = "".join(said).strip()
        billed = estimate_cost(usage, model=self._model())
        if spent is not None:
            spent.reported = True
        if not billed.empty():
            yield usage_payload(billed)
        if not text:
            yield {
                "type": "error",
                "message": (
                    "The model kept calling tools without finishing."
                    if last
                    else "The model finished without a reply. Try sending again."
                ),
            }
            return
        yield {"type": "result", "text": text, "status": "finished"}

    def _steer_text(self, text: str) -> str:
        """A message the user sent while this turn ran, stamped like the turn's own message."""
        return stamped_now(str(text or ""), house_zone(self.hass))

    def _openai_steers(self, messages: list[dict[str, Any]]) -> list[dict]:
        """Pending steer messages into the chat after the tool results, before the next model call.

        A user message after the tool messages is fine for chat completions. Gemini's compatible
        endpoint wants the function responses to stay one turn, so there it joins the last tool
        result. Only appended: earlier messages (and the prompt cache) stay as they are.
        """
        steered = take_steers()
        if not steered:
            return []
        texts = [self._steer_text(item.text) for item in steered]
        last = messages[-1] if messages else None
        if self.settings.api_provider == API_GEMINI and last is not None and last.get("role") == "tool":
            note = "\n\n".join(f"[Message from the user, sent while you were working]\n{text}" for text in texts)
            last["content"] = f"{last.get('content') or ''}\n\n{note}"
        else:
            for text in texts:
                messages.append({"role": "user", "content": text})
        return [steer_event(item, "injected") for item in steered]

    async def _openai_round(
        self, http: ClientSession, url: str, headers: dict, payload: dict
    ) -> AsyncIterator[tuple[str, Any]]:
        if self._stream:
            try:
                async for item in self._openai_stream(http, url, headers, payload):
                    yield item
                return
            except _StreamUnsupported:
                logger.info("%s does not stream; using plain replies", self._label())
                self._stream = False
        data = await self._post(http, url, headers, payload)
        reply = ((data.get("choices") or [{}])[0].get("message")) or {}
        content = str(reply.get("content") or "")
        if content:
            yield "text", content
        piece = parse_usage(data, model=self._model())
        if not piece.empty():
            yield "usage", piece
        yield "message", reply

    async def _openai_stream(
        self, http: ClientSession, url: str, headers: dict, payload: dict
    ) -> AsyncIterator[tuple[str, Any]]:
        body = {**payload, "stream": True, "stream_options": {"include_usage": True}}
        resp = await self._open(http, url, headers, body, stream=True)
        parts: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        usage = TokenUsage(model=self._model())
        try:
            async for _event, raw in _sse(resp):
                if raw == "[DONE]":
                    break
                try:
                    chunk = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    raise ApiError(resp.status, _friendly_api_error(resp.status, raw))
                piece = parse_usage(chunk, model=self._model())
                if not piece.empty():
                    usage = usage.add(piece)
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    text = delta.get("content")
                    if isinstance(text, str) and text:
                        parts.append(text)
                        yield "text", text
                    for position, call in enumerate(delta.get("tool_calls") or []):
                        index = call.get("index", position)
                        slot = calls.setdefault(
                            index,
                            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                        )
                        if call.get("id"):
                            slot["id"] = call["id"]
                        fn = call.get("function") or {}
                        if fn.get("name") and not slot["function"]["name"]:
                            slot["function"]["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += str(fn["arguments"])
        finally:
            resp.release()
        reply: dict[str, Any] = {"role": "assistant", "content": "".join(parts) or None}
        if calls:
            ordered = [calls[index] for index in sorted(calls)]
            for number, call in enumerate(ordered):
                call["id"] = call["id"] or f"call_{number}"
            reply["tool_calls"] = ordered
        if not usage.empty():
            yield "usage", usage
        yield "message", reply

    async def _anthropic(
        self,
        http: ClientSession,
        history,
        message: str,
        mcp: McpBundle,
        origin: str,
        images: list[dict],
        language: str,
        admin: bool,
        force: bool = False,
        on_tool: Callable | None = None,
        spent: "_Spent | None" = None,
    ) -> AsyncIterator[dict]:
        messages: list[dict[str, Any]] = list(history)
        messages.append({"role": "user", "content": anthropic_user_content(message, images)})
        picker = getattr(mcp, "picker", None)

        def tool_list() -> list[dict]:
            return _anthropic_tools(picker.visible() if picker is not None else mcp.tools, self._tool_text_limit())

        tools = tool_list()
        if tools:
            steer_ready()
        url = f"{self._base()}/messages"
        headers = self._anthropic_headers()
        said: list[str] = []
        usage = TokenUsage(model=self._model())
        mode = self._token_mode()
        reply_limit = token_mode_reply_limit(mode) or 4096
        for round_no in range(_MAX_ROUNDS + 1):
            last = round_no == _MAX_ROUNDS
            payload: dict[str, Any] = {
                "model": self._model(),
                "max_tokens": reply_limit,
                "system": self._system(origin, language, admin),
                "messages": messages,
            }
            if token_mode_reply_limit(mode) is None:
                self._effort_body(payload)
            if tools:
                payload["tools"] = tools
                if last:
                    payload["tool_choice"] = {"type": "none"}
                elif round_no == 0 and force and self._force:
                    payload["tool_choice"] = {"type": "any"}
            payload = self._apply_prompt_cache(payload)
            blocks: list[dict] = []
            shown = _ReplyText(said)
            async for kind, value in self._anthropic_round(http, url, headers, payload):
                if kind == "usage":
                    # Priced per request: a long-context rate depends on this request's size.
                    usage = usage.add(estimate_cost(value, model=self._model()))
                    if spent is not None:
                        spent.usage = usage
                    continue
                if kind == "message":
                    blocks = value
                    continue
                for delta in shown.add(value):
                    yield {"type": "text", "delta": delta}
            uses = [block for block in blocks if block.get("type") == "tool_use"]
            for delta in shown.finish(bool(uses) and not last):
                yield {"type": "text", "delta": delta}
            if uses and not last:
                messages.append({"role": "assistant", "content": _clean_blocks(blocks)})
                results = []
                for block in uses:
                    name = str(block.get("name") or "tool")
                    args = block.get("input") if isinstance(block.get("input"), dict) else {}
                    if picker is not None and name == LOAD_TOOLS:
                        results.append(
                            {"type": "tool_result", "tool_use_id": block.get("id"), "content": picker.load(args)}
                        )
                        tools = tool_list()
                        continue
                    if picker is not None and picker.add(name):
                        tools = tool_list()
                    label = _tool_label(mcp.original_name(name))
                    yield {"type": "tool", "name": name, "phase": "start", "text": f"Calling {label}..."}
                    worker = None
                    failed = False
                    seen_jobs: list[str] = []
                    try:
                        outcome: dict[str, Any] = {}
                        async for step in self._tool_steps(mcp, name, args, on_tool, outcome):
                            yield step
                        result = outcome["result"]
                        failed = tool_failed(result)
                        # Read before shortening: the worker's usage sits in the full result.
                        worker = worker_usage_event(mcp.original_name(name), args, result)
                        seen_jobs = job_marks_of(mcp.original_name(name), result)
                        body = self._tool_body(result, name)
                    except _ERRORS as exc:
                        failed = True
                        body = self._public(exc)
                    yield tool_end_event(
                        name, label, tool_call_note(mcp.original_name(name), args, body), failed, seen_jobs
                    )
                    if worker is not None:
                        yield worker
                    results.append({"type": "tool_result", "tool_use_id": block.get("id"), "content": body})
                steered = take_steers()
                for item in steered:
                    # tool_result blocks must come first in the user turn after tool_use: the
                    # message goes after them, in the same turn (append only, the cache stays valid).
                    results.append({"type": "text", "text": self._steer_text(item.text)})
                messages.append({"role": "user", "content": results})
                for item in steered:
                    yield steer_event(item, "injected")
                continue
            break
        text = "".join(said).strip()
        billed = estimate_cost(usage, model=self._model())
        if spent is not None:
            spent.reported = True
        if not billed.empty():
            yield usage_payload(billed)
        if not text:
            yield {
                "type": "error",
                "message": (
                    "The model kept calling tools without finishing."
                    if last
                    else "The model finished without a reply. Try sending again."
                ),
            }
            return
        yield {"type": "result", "text": text, "status": "finished"}

    async def _anthropic_round(
        self, http: ClientSession, url: str, headers: dict, payload: dict
    ) -> AsyncIterator[tuple[str, Any]]:
        if self._stream:
            try:
                async for item in self._anthropic_stream(http, url, headers, payload):
                    yield item
                return
            except _StreamUnsupported:
                self._stream = False
        data = await self._post(http, url, headers, payload)
        blocks = list(data.get("content") or [])
        for block in blocks:
            if block.get("type") == "text" and block.get("text"):
                yield "text", str(block["text"])
        piece = parse_usage(data, model=self._model())
        if not piece.empty():
            yield "usage", piece
        yield "message", blocks

    async def _anthropic_stream(
        self, http: ClientSession, url: str, headers: dict, payload: dict
    ) -> AsyncIterator[tuple[str, Any]]:
        resp = await self._open(http, url, headers, {**payload, "stream": True}, stream=True)
        blocks: dict[int, dict[str, Any]] = {}
        partial: dict[int, list[str]] = {}
        usage = TokenUsage(model=self._model())
        try:
            async for event, raw in _sse(resp):
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                kind = str(data.get("type") or event)
                index = int(data.get("index") or 0)
                if kind == "content_block_start":
                    block = dict(data.get("content_block") or {})
                    blocks[index] = block
                    if block.get("type") == "text" and block.get("text"):
                        yield "text", str(block["text"])
                elif kind == "content_block_delta":
                    delta = data.get("delta") or {}
                    block = blocks.setdefault(index, {"type": "text", "text": ""})
                    dtype = delta.get("type")
                    if dtype == "text_delta":
                        piece = str(delta.get("text") or "")
                        block["text"] = str(block.get("text") or "") + piece
                        if piece:
                            yield "text", piece
                    elif dtype == "input_json_delta":
                        partial.setdefault(index, []).append(str(delta.get("partial_json") or ""))
                    elif dtype == "thinking_delta":
                        block["thinking"] = str(block.get("thinking") or "") + str(delta.get("thinking") or "")
                    elif dtype == "signature_delta":
                        block["signature"] = str(block.get("signature") or "") + str(delta.get("signature") or "")
                elif kind == "content_block_stop":
                    block = blocks.get(index) or {}
                    if block.get("type") == "tool_use":
                        raw_input = "".join(partial.pop(index, [])).strip()
                        try:
                            block["input"] = json.loads(raw_input) if raw_input else {}
                        except json.JSONDecodeError:
                            block["input"] = {}
                elif kind in {"message_start", "message_delta"}:
                    blob = data.get("usage") or (data.get("message") or {}).get("usage")
                    piece = parse_usage(blob, model=self._model())
                    if not piece.empty():
                        usage = usage.update(piece)
                elif kind == "error":
                    err = data.get("error") or {}
                    raise ApiError(resp.status, str(err.get("message") or "The model provider failed."))
                elif kind == "message_stop":
                    break
        finally:
            resp.release()
        if not usage.empty():
            yield "usage", usage
        yield "message", [blocks[index] for index in sorted(blocks)]

    async def _open(
        self,
        http: ClientSession,
        url: str,
        headers: dict,
        payload: dict,
        *,
        timeout: float = 120,
        attempts: int = 4,
        stream: bool = False,
    ) -> ClientResponse:
        """A successful response; retries 429/503 and drops effort the model refuses."""
        if self.settings.api_provider == API_OLLAMA and timeout >= _CLOUD_TIMEOUT:
            # A NAS or CPU reads a long prompt for minutes before the first word.
            timeout = _LOCAL_TIMEOUT
        body = dict(payload)
        last = ""
        last_status = 0
        retries = max(1, attempts)
        attempt = 0
        while attempt < retries:
            attempt += 1
            resp = await http.post(
                url,
                json=body,
                headers=headers,
                timeout=ClientTimeout(total=None, sock_connect=30, sock_read=timeout)
                if stream
                else ClientTimeout(total=timeout),
            )
            if resp.status < 400:
                return resp
            text = await resp.text()
            resp.release()
            last = text
            last_status = resp.status
            low = text.lower()
            if resp.status in {429, 503}:
                wait = _retry_wait(resp, text)
                if wait is not None and attempt < retries:
                    why = "rate limited" if resp.status == 429 else "unavailable"
                    logger.warning("api %s, retry in %.2fs", why, wait)
                    await asyncio.sleep(wait)
                    continue
            if resp.status == 400 and any(key in body for key in _EFFORT_KEYS) and (
                "effort" in low or "reasoning" in low or "output_config" in low
            ):
                logger.info("%s refused the effort setting; sending without it", self._label())
                self._effort = False
                for key in _EFFORT_KEYS:
                    body.pop(key, None)
                attempt -= 1
                continue
            if resp.status in {400, 422} and body.get("tool_choice") not in (None, "none", {"type": "none"}) and (
                "tool_choice" in low or "tool choice" in low or "tool_use" in low or "thinking" in low
            ):
                logger.info("%s refused a forced tool call; letting the model choose", self._label())
                self._force = False
                body.pop("tool_choice", None)
                attempt -= 1
                continue
            if resp.status in {400, 422} and "ttl" in low and _strip_cache_ttl(body):
                logger.info("%s refused the 1-hour cache; using the 5-minute cache", self._label())
                self._cache_hour = False
                attempt -= 1
                continue
            if resp.status in {400, 422} and (
                "cache_control" in low or "prompt_cache" in low or "caching" in low
            ) and _strip_prompt_cache(body):
                logger.info("%s refused prompt cache; sending without it", self._label())
                self._prompt_cache = False
                attempt -= 1
                continue
            if resp.status in {400, 422} and _rewrite_output_limit(body, text):
                logger.info("%s refused the output-length field; retrying with the one it asked for", self._label())
                attempt -= 1
                continue
            if stream and resp.status in {400, 422} and body.get("stream_options") and (
                "stream_options" in low or "include_usage" in low or "stream" in low
            ):
                body.pop("stream_options", None)
                attempt -= 1
                continue
            if stream and resp.status in {400, 404, 415, 422} and "stream" in low:
                raise _StreamUnsupported
            from .model_lifecycle import with_gone_hint

            # A shut-down model: name its replacement (the agent's repair can switch to it).
            raise ApiError(resp.status, with_gone_hint(self._model(), resp.status, _friendly_api_error(resp.status, text)))
        raise ApiError(last_status or 429, _friendly_api_error(last_status or 429, last))

    async def _post(
        self,
        http: ClientSession,
        url: str,
        headers: dict,
        payload: dict,
        timeout: float = 120,
        attempts: int = 4,
    ) -> dict:
        resp = await self._open(http, url, headers, payload, timeout=timeout, attempts=attempts)
        try:
            text = await resp.text()
        finally:
            resp.release()
        return json.loads(text)

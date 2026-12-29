"""Claude Agent SDK provider (Claude Code CLI via claude-agent-sdk).

Credentials: Claude Code's own sign-in (``claude auth login`` in the Runtime's CLAUDE_CONFIG_DIR, billed
to the Claude plan; the CLI keeps the login, this code never sees it) or an Anthropic API key
(``sk-ant-api…``, billed as API credits). A CLAUDE_CODE_OAUTH_TOKEN the user sets on the container and
old Plan tokens from before 1.6.6b2 keep working (see ``runtime_credential``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from typing import Any, AsyncIterator, Callable

from app.events import _resolved_tool_name, _tool_event, _tool_label
from app.mcp_config import (
    McpConfigError,
    load_mcp_servers,
    merge_mcp_servers,
    servers_from_chat_mcp,
    servers_with_language,
)
from app.mcp_proxy import ENGINE_TOOL_CEILING
from app.providers.base import ProviderInfo
from app.plan_quota import (
    CLAUDE_PLAN_REJECTED_CODE,
    credential_id,
    is_plan_rejection,
    plan_events_from_sdk,
    plan_rejection_error,
)
from app.providers.cursor import CursorRuntime, _take_worker_usage, apply_handoff, apply_standing
from app.redact import redact
from app.settings import Settings
from app.small_talk import wants_house_tools
from app.steer import STEER_READY, steer_hub
from app.store import Session
from app.titles import clean_title, title_prompt

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-sonnet-5-5"
# Chat titles: a few words, so the smallest model (Claude Code resolves the alias).
TITLE_MODEL = "haiku"
TITLE_SYSTEM = "You write short chat titles. Reply with the title only."
API_KEY_URL = "https://console.anthropic.com/settings/keys"

MISSING_KEY = (
    "No Claude credential is set for Claude SDK. Open the agent in Home Assistant and use Sign in with "
    "Claude plan (Claude Code's own login), or paste an Anthropic API key there. Docker runtimes can set "
    f"ANTHROPIC_API_KEY. API keys: {API_KEY_URL}"
)
# Expired or revoked sign-in / key. The integration shows its own translation for this code.
AUTH_FAILED_CODE = "claude_auth_failed"
AUTH_FAILED = (
    "Anthropic no longer accepts this Claude sign-in or key: it has expired or was revoked. Open the agent's "
    "settings in Home Assistant and sign in with Claude again, or replace the API key there."
)
# What Claude Code and the Anthropic API say when the credential is refused. Strong phrases only: a bare
# "401 Unauthorized" can also be an MCP server and must not send people to sign in again.
_AUTH_TEXT = re.compile(
    r"authentication_error|authentication_failed|invalid[\s_-]*(?:x-)?api[\s_-]*key|invalid bearer token"
    r"|oauth token (?:has )?(?:expired|been revoked)|token (?:has )?been revoked|token has expired"
    r"|api error:?\s*401|please run /login|not logged in|invalid_grant",
    re.IGNORECASE,
)
# Assistant message errors from Claude Code → what the chat shows instead of the CLI's own hint.
API_ERRORS = {
    "authentication_failed": AUTH_FAILED,
    "billing_error": (
        "Anthropic refused the request for billing reasons. Check the Claude plan, or the credits of the "
        "API key's account in the Claude Console."
    ),
    "rate_limit": "This Claude credential hit its usage or rate limit. Try again later.",
}
NOT_INSTALLED = "Claude Agent SDK is not installed in this runtime. Update the AI Workspace Runtime."
CLI_MISSING = "The Claude Code CLI that ships with the Claude Agent SDK was not found in this runtime."

# Built-in Claude Code tools an admin chat may use. Normal users and satellites get MCP only.
_WORKSPACE_TOOLS = (
    "Read",
    "Write",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
    "Glob",
    "Grep",
    "LS",
    "TodoWrite",
)
# Without Allow internet the shell goes too: curl or python would reach the web anyway (same as Cursor).
_ONLINE_TOOLS = ("WebSearch", "WebFetch", "Bash", "BashOutput", "KillShell", "KillBash")
# Task runs with Allow web search: only these, they read the web and change nothing.
_WEB_TOOLS = ("WebSearch", "WebFetch")
_SHELL_TOOLS = tuple(name for name in _ONLINE_TOOLS if name not in _WEB_TOOLS)
# Never offered: subagents would start their own model runs outside this chat's tool rules.
_NEVER = ("Task", "Agent")

# AI Workspace effort choices (shared with Cursor) → Claude Code effort levels.
# Save tokens keeps a Claude session while it is small and starts a new one once a turn's context
# (prompt, history and tool results Claude Code sends to the model) reaches this size. A new session
# every turn lost Claude's own tool results and the cached prefix of the chat.
CONTEXT_BUDGET = 40_000


def context_tokens(message: Any) -> int:
    """Context of one model call: everything sent as input, cached or not."""
    if getattr(message, "parent_tool_use_id", None):
        return 0
    usage = getattr(message, "usage", None) or {}
    return sum(
        _int_usage(_pick(usage, key))
        for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )


_EFFORT = {"fast": "low", "high": "high", "high_fast": "medium"}
# The chat's Effort picker (1.6.8b2): the SDK's own levels; Claude has no minimal, low is its lowest.
_LEVELS = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}


def _claude_session_id(agent_id: str | None) -> str | None:
    """Claude Code session ids are UUIDs; anything else is a Cursor agent id from before a switch."""
    try:
        return str(uuid.UUID(str(agent_id or "").strip()))
    except ValueError:
        return None


# Not a secret: "use Claude Code's own stored sign-in" (claude auth login, see app.claude_login).
CLI_LOGIN = "claude-code-login"


def is_plan_token(credential: str) -> bool:
    """An old Claude Plan token (``sk-ant-oat…`` from ``claude setup-token``)."""
    return (credential or "").strip().startswith("sk-ant-oat")


def signed_in_token(settings: Settings) -> str:
    """The old Plan token (token file or old App option) while no CLI sign-in retired it, or ""."""
    from app.claude_login import legacy_token

    return legacy_token(settings)


def cli_login_kind(settings: Settings) -> str | None:
    """plan | api when Claude Code itself is signed in (its own stored login), else None."""
    from app.claude_login import cli_status, status_kind

    try:
        return status_kind(cli_status(settings))
    except Exception:  # noqa: BLE001 - a broken CLI only means "not signed in"
        logger.debug("claude auth status failed", exc_info=True)
        return None


def runtime_credential(settings: Settings) -> str:
    """The runtime's own credential, in this order:

    1. Claude Code's own sign-in (``CLI_LOGIN``; the CLI keeps and refreshes it, we never read it).
    2. An old Plan token (DATA_DIR/auth or the old App option) until that sign-in retires it.
    3. CLAUDE_CODE_OAUTH_TOKEN the user set on the Docker container himself.
    4. ANTHROPIC_API_KEY (or the old App option).
    """
    if cli_login_kind(settings):
        return CLI_LOGIN
    return (
        signed_in_token(settings)
        or (settings.claude_oauth_token or "").strip()
        or (settings.anthropic_api_key or "").strip()
    )


def credential_source(settings: Settings) -> str:
    """signed-in | legacy | settings | none: where the runtime's own Claude credential comes from.

    ``legacy`` is an old Plan token from before 1.6.6b2 (it still works; Home Assistant asks to sign in
    again). ``settings`` is the runtime's environment (CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY) or an
    old App option Anthropic API key.
    """
    if cli_login_kind(settings):
        return "signed-in"
    if signed_in_token(settings):
        return "legacy"
    if (settings.claude_oauth_token or "").strip() or (settings.anthropic_api_key or "").strip():
        return "settings"
    return "none"


def resolve_credential(settings: Settings, api_key: str = "") -> str:
    """Agent API key > Claude Code's sign-in > agent's old Plan token > the runtime's own (see above).

    Home Assistant no longer accepts Plan tokens on agents; one saved before 1.6.6b2 still works until
    the Runtime has Claude Code's own sign-in, which then wins (and Home Assistant removes the token).
    """
    key = (api_key or "").strip()
    if key and not is_plan_token(key):
        return key
    if cli_login_kind(settings):
        return CLI_LOGIN
    return key or runtime_credential(settings)


def auth_mode(credential: str, settings: Settings | None = None) -> str:
    """``plan`` for a Claude plan (Claude Code's sign-in or an old Plan token), ``api`` for an API key."""
    if credential == CLI_LOGIN:
        return (cli_login_kind(settings) if settings is not None else None) or "plan"
    return "plan" if is_plan_token(credential) else "api"


def plan_credential_id(settings: Settings, credential: str) -> str:
    """Non-secret id of the plan a chat runs on (Usage page). Claude Code's sign-in: by account e-mail."""
    if credential == CLI_LOGIN:
        from app.claude_login import cli_status

        status = cli_status(settings) or {}
        return credential_id(f"claude-cli:{status.get('email') or status.get('org') or 'login'}")
    return credential_id(credential)


def claude_subprocess_env(settings: Settings, credential: str) -> dict[str, str]:
    """Env vars merged onto the Claude Code subprocess (not the whole uvicorn worker).

    Claude Code's own sign-in (``CLI_LOGIN``): no token at all, only CLAUDE_CONFIG_DIR, so Claude Code
    uses the login it stored there itself. Otherwise exactly one credential reaches Claude Code.
    """
    config_dir = settings.claude_config_dir
    config_dir.mkdir(parents=True, exist_ok=True)
    cred = (credential or "").strip()
    cli = cred == CLI_LOGIN
    plan = not cli and is_plan_token(cred)
    # The others are blanked (empty counts as unset for Claude Code): ANTHROPIC_AUTH_TOKEN and
    # ANTHROPIC_API_KEY outrank CLAUDE_CODE_OAUTH_TOKEN and both outrank the stored sign-in, so a stray
    # container variable would otherwise switch a Plan chat to API billing, or the other way round.
    env = {
        "CLAUDE_AGENT_SDK_CLIENT_APP": "ha-ai-workspace",
        "CLAUDE_CONFIG_DIR": str(config_dir),
        "CLAUDE_CODE_OAUTH_TOKEN": cred if plan else "",
        "ANTHROPIC_API_KEY": "" if plan or cli else cred,
        "ANTHROPIC_AUTH_TOKEN": "",
    }
    if not os.environ.get("CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT"):
        # Claude Code gives up on an HTTP MCP call after 5 silent minutes. Through the proxy it sees
        # no MCP progress; the proxy enforces each connection's timeout from the last progress instead.
        env["CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT"] = str(ENGINE_TOOL_CEILING * 1000)
    return env


def resolve_model(settings: Settings, model: str = "") -> str:
    return (model or "").strip() or (settings.claude_model or "").strip() or DEFAULT_MODEL


def sdk_effort(effort: str) -> str | None:
    value = (effort or "").strip().lower()
    return _EFFORT.get(value) or _LEVELS.get(value)


def mcp_for_sdk(servers: dict) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, cfg in (servers or {}).items():
        row = dict(cfg or {})
        kind = str(row.get("type") or "").strip().lower()
        if not kind or kind in {"streamable-http", "streamable_http"}:
            row["type"] = "http"
        out[str(name)] = row
    return out


def tool_policy(
    *,
    no_tools: bool,
    full_tools: bool,
    allow_internet: bool,
    mcp_servers: dict,
    web_tools: bool = False,
) -> dict[str, Any]:
    """ClaudeAgentOptions fields for one turn.

    ``tools`` decides which built-in tools exist at all, ``allowed_tools`` which run without
    asking, and permission mode ``dontAsk`` denies everything else (nobody can answer a prompt).
    ``web_tools`` (task runs): WebSearch and WebFetch without the shell or file tools.
    """
    if no_tools:
        return {"tools": [], "allowed_tools": [], "disallowed_tools": list(_NEVER), "permission_mode": "dontAsk"}
    allowed = [f"mcp__{name}__*" for name in sorted((mcp_servers or {}).keys())]
    if not full_tools:
        web = list(_WEB_TOOLS) if web_tools else []
        return {
            "tools": web,
            "allowed_tools": allowed + web,
            "disallowed_tools": list(_NEVER) + list(_SHELL_TOOLS) + ([] if web_tools else list(_WEB_TOOLS)),
            "permission_mode": "dontAsk",
        }
    builtins = list(_WORKSPACE_TOOLS) + (list(_ONLINE_TOOLS) if allow_internet else [])
    blocked = list(_NEVER) + ([] if allow_internet else list(_ONLINE_TOOLS))
    return {
        "tools": builtins,
        "allowed_tools": allowed + builtins,
        "disallowed_tools": blocked,
        "permission_mode": "dontAsk",
    }


def user_content(message: str, images: list[dict] | None) -> str | list[dict[str, Any]]:
    """Plain text, or Anthropic content blocks when the chat attached images."""
    pictures = [item for item in (images or []) if item.get("data") and item.get("mime")]
    if not pictures:
        return message
    blocks: list[dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": item["mime"], "data": item["data"]}}
        for item in pictures
    ]
    blocks.append({"type": "text", "text": message})
    return blocks


async def _stream_prompt(content: list[dict[str, Any]]):
    yield _user_frame(content)


def _user_frame(content: str | list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}


class SteerInput:
    """The turn's prompt as streaming input that stays open while the turn runs (steering).

    A message steered in is written to Claude Code's stdin while it works; Claude Code takes it
    at its next step (after the running tool call), without interrupting the turn. After the
    first result no more messages are taken (``steer`` answers False: Home Assistant queues it),
    and the input ends, so Claude Code finishes once what it already has is done.
    """

    def __init__(self, first: str | list[dict[str, Any]]) -> None:
        self.first = first
        self._queue: asyncio.Queue = asyncio.Queue()
        self.open = True
        self.sent = 0

    async def messages(self):
        yield _user_frame(self.first)
        while True:
            text = await self._queue.get()
            if text is None:
                return
            yield _user_frame(str(text))

    async def steer(self, text: str) -> bool:
        if not self.open or not str(text or "").strip():
            return False
        self._queue.put_nowait(str(text))
        self.sent += 1
        return True

    def close(self) -> None:
        if self.open:
            self.open = False
            self._queue.put_nowait(None)


_USAGE_SUMS = ("prompt_tokens", "completion_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens")


def add_usage(total: dict[str, Any] | None, more: dict[str, Any]) -> dict[str, Any]:
    """One usage event for a turn that, after a steered message, ran more than one Claude Code turn."""
    if total is None:
        return dict(more)
    out = dict(total)
    for key in _USAGE_SUMS:
        out[key] = _int_usage(out.get(key)) + _int_usage(more.get(key))
    costs = [value for value in (out.get("cost_usd"), more.get("cost_usd")) if isinstance(value, (int, float))]
    out["cost_usd"] = sum(costs) if costs else None
    out["model"] = out.get("model") or more.get("model") or ""
    out["run_id"] = out.get("run_id") or more.get("run_id") or ""
    return out


def is_auth_failure(*texts: object, api_error: str = "", status: object = None) -> bool:
    """True when Anthropic refused the credential (expired, revoked or wrong), not for other failures."""
    if str(api_error or "").strip() == "authentication_failed":
        return True
    if status == 401:
        return True
    return any(_AUTH_TEXT.search(str(text)) for text in texts if text)


def error_event(message: str) -> dict[str, Any]:
    """A chat error; the expired-credential one carries a stable code for the integration."""
    event: dict[str, Any] = {"type": "error", "message": message}
    if message == AUTH_FAILED:
        event["code"] = AUTH_FAILED_CODE
    return event


def map_claude_message(message: Any, api_error: str = "") -> list[dict[str, Any]]:
    try:
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ThinkingBlock, ToolResultBlock, ToolUseBlock, UserMessage
    except ImportError:
        return []

    events: list[dict[str, Any]] = []
    if isinstance(message, AssistantMessage):
        if getattr(message, "error", None):
            # Claude Code also writes the failure as assistant text; the result reports it once.
            return events
        for block in message.content or []:
            if isinstance(block, TextBlock):
                if (block.text or "").strip():
                    events.append({"type": "text", "delta": str(block.text)})
            elif isinstance(block, ThinkingBlock):
                events.append({"type": "status", "text": "Thinking..."})
            elif isinstance(block, ToolUseBlock):
                name = _resolved_tool_name(block.name, block.input)
                events.append(_tool_event(name, "start", f"Calling {_tool_label(name)}...", block.id, block.input))
        return events
    if isinstance(message, UserMessage):
        blocks = message.content if isinstance(message.content, list) else []
        for block in blocks:
            if isinstance(block, ToolResultBlock):
                text = "Tool failed" if getattr(block, "is_error", False) else "Finished"
                events.append(_tool_event("tool", "end", text, block.tool_use_id, getattr(block, "content", None)))
        return events
    if isinstance(message, ResultMessage):
        if message.is_error or str(getattr(message, "subtype", "") or "").startswith("error_"):
            if is_auth_failure(
                message.result,
                *(getattr(message, "errors", None) or []),
                api_error=api_error,
                status=getattr(message, "api_error_status", None),
            ):
                events.append(error_event(AUTH_FAILED))
            else:
                if api_error == "rate_limit" or is_plan_rejection(api_error=api_error, text=str(message.result or "")):
                    events.append(plan_rejection_error("claude", None))
                else:
                    text = (
                        API_ERRORS.get(api_error)
                        or str(message.result or "").strip()
                        or "Claude stopped without an answer."
                    )
                    events.append(error_event(text[:400]))
        else:
            events.append(
                {
                    "type": "result",
                    "text": str(message.result or ""),
                    "run_id": str(message.session_id or ""),
                    "status": "finished",
                }
            )
        usage_event = usage_from_result(message)
        if usage_event:
            events.append(usage_event)
    return events


def _int_usage(value: object) -> int:
    try:
        if value is None or isinstance(value, bool):
            return 0
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _pick(blob: Any, *keys: str) -> object:
    for key in keys:
        value = blob.get(key) if isinstance(blob, dict) else getattr(blob, key, None)
        if value:
            return value
    return None


def usage_from_result(message: Any) -> dict[str, Any] | None:
    usage = getattr(message, "usage", None) or {}
    prompt = _int_usage(_pick(usage, "input_tokens"))
    completion = _int_usage(_pick(usage, "output_tokens"))
    cache_read = _int_usage(_pick(usage, "cache_read_input_tokens"))
    cache_write = _int_usage(_pick(usage, "cache_creation_input_tokens"))
    cost = getattr(message, "total_cost_usd", None)
    try:
        cost_usd = float(cost) if cost is not None else None
    except (TypeError, ValueError):
        cost_usd = None
    model = ""
    model_usage = getattr(message, "model_usage", None) or {}
    if isinstance(model_usage, dict) and model_usage:
        # The main model has the most output; small helper models (titles, checks) come along too.
        model = max(
            model_usage,
            key=lambda name: _int_usage(_pick(model_usage[name] or {}, "outputTokens", "output_tokens")),
        )
        if not (prompt or completion):
            for blob in model_usage.values():
                prompt += _int_usage(_pick(blob or {}, "inputTokens", "input_tokens"))
                completion += _int_usage(_pick(blob or {}, "outputTokens", "output_tokens"))
                cache_read += _int_usage(_pick(blob or {}, "cacheReadInputTokens", "cache_read_input_tokens"))
                cache_write += _int_usage(
                    _pick(blob or {}, "cacheCreationInputTokens", "cache_creation_input_tokens")
                )
    if not (prompt or completion or cost_usd):
        return None
    return {
        "type": "usage",
        "model": model,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "total_tokens": prompt + completion,
        "cost_usd": cost_usd,
        "run_id": str(getattr(message, "session_id", "") or ""),
    }


def public_error(exc: Exception, credential: str) -> str:
    try:
        from claude_agent_sdk import CLINotFoundError
    except ImportError:  # pragma: no cover - the provider is only built with the SDK installed
        CLINotFoundError = ()  # type: ignore[assignment]
    if CLINotFoundError and isinstance(exc, CLINotFoundError):
        return CLI_MISSING
    if is_auth_failure(
        str(exc),
        getattr(exc, "stderr", None),
        getattr(exc, "result", None),
        *(getattr(exc, "errors", None) or []),
        status=getattr(exc, "api_error_status", None),
    ):
        return AUTH_FAILED
    text = redact(str(exc), [credential]).strip() or type(exc).__name__
    return text[:400]


class ClaudeProvider:
    def __init__(self, settings: Settings, runtime: CursorRuntime) -> None:
        self.settings = settings
        self.runtime = runtime
        # Context size of each chat's last model call, for Save tokens.
        self._context: dict[str, int] = {}

    def keeps_session(self, session_id: str, fresh: bool) -> bool:
        """Off: always resume. Save tokens: resume only a session measured below CONTEXT_BUDGET.

        A session this Runtime has not measured (for example after a restart) may be any size.
        """
        return not fresh or self._context.get(session_id, CONTEXT_BUDGET) < CONTEXT_BUDGET

    @property
    def info(self) -> ProviderInfo:
        if not runtime_credential(self.settings):
            # Agents may still bring their own credential; the integration checks that on the form.
            return ProviderInfo("claude", "Claude", False, MISSING_KEY)
        return ProviderInfo("claude", "Claude", True, None)

    async def send(
        self,
        session: Session,
        message: str,
        on_agent_id: Callable[[str], None],
        images: list[dict] | None = None,
        mcp: dict | None = None,
        model: str | None = None,
        effort: str = "",
        api_key: str = "",
        handoff: str = "",
        question: str = "",
        prompt: str = "",
        full_tools: bool = False,
        allow_internet: bool = False,
        fresh: bool = False,
        no_tools: bool = False,
        steer: bool = False,
        web_tools: bool = False,
        **_kwargs,
    ) -> AsyncIterator[dict]:
        credential = resolve_credential(self.settings, api_key)
        if not credential:
            yield {"type": "error", "message": MISSING_KEY}
            return
        try:
            exclusive = bool((mcp or {}).get("exclusive"))
            file_servers = {} if exclusive else load_mcp_servers(self.settings.mcp_config_path)
            mcp_servers = merge_mcp_servers(file_servers, servers_from_chat_mcp(mcp))
            # Server-made texts (approval prompts, form titles) in Home Assistant's language.
            mcp_servers = servers_with_language(mcp_servers, str((mcp or {}).get("language") or ""))
        except McpConfigError as exc:
            yield {"type": "error", "message": str(exc)}
            return
        try:
            from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
        except ImportError:
            yield {"type": "error", "message": NOT_INSTALLED}
            return

        asked = (question or "").strip()
        attach_tools = not no_tools and (bool(images) or wants_house_tools(asked or message))
        run_servers = mcp_for_sdk(self.runtime.wrap_mcp(mcp_servers, session.id)) if attach_tools else {}
        resume = _claude_session_id(session.agent_id) if self.keeps_session(session.id, fresh) else None
        cold = not resume
        if fresh and not resume and session.agent_id:
            logger.info("claude session=%s grew past %s tokens, starting a new one", session.id, CONTEXT_BUDGET)
        self._context.pop(session.id, None)
        outbound = apply_standing(message, prompt, cold)
        outbound = apply_handoff(outbound, handoff, cold, question=asked or question)
        content = user_content(outbound, images)
        yield {"type": "status", "text": "Thinking..."}

        # Claude Code may only say on stderr that the credential was refused.
        refused: list[bool] = []

        def on_stderr(line: str) -> None:
            if not refused and is_auth_failure(line):
                refused.append(True)
            logger.debug("claude cli: %s", redact(line, [credential]))

        plan_id = plan_credential_id(self.settings, credential)
        options_kwargs: dict[str, Any] = {
            "cwd": str(self.settings.workspace_dir),
            # No user, project or local settings, CLAUDE.md, skills or hooks: only what this chat sends.
            "setting_sources": [],
            "strict_mcp_config": True,
            "model": resolve_model(self.settings, model or ""),
            "env": claude_subprocess_env(self.settings, credential),
            "resume": resume,
            "mcp_servers": run_servers,
            "stderr": on_stderr,
            **tool_policy(
                no_tools=no_tools,
                full_tools=full_tools,
                allow_internet=allow_internet,
                mcp_servers=run_servers,
                web_tools=web_tools,
            ),
        }
        level = sdk_effort(effort)
        if level:
            options_kwargs["effort"] = level
        finished = False
        plan_seen = False
        api_error = ""
        hub = steer_hub(self.runtime) if steer else None
        steering = SteerInput(content) if hub is not None else None
        steerer = steering.steer if steering is not None else None
        # A steered turn can end with more than one result: one usage event for all of them.
        held_usage: dict[str, Any] | None = None
        try:
            self.settings.workspace_dir.mkdir(parents=True, exist_ok=True)
            options = ClaudeAgentOptions(**options_kwargs)
            if steering is not None:
                prompt_in: Any = steering.messages()
            else:
                prompt_in = content if isinstance(content, str) else _stream_prompt(content)
            stream = query(prompt=prompt_in, options=options)
            if hub is not None and steerer is not None:
                hub.open(session.id, steerer)
                yield dict(STEER_READY)
            # Read the stream to its end: leaving it early closes the SDK's generator from the wrong task.
            book = self.runtime.plan_quota
            async for sdk_message in stream:
                # A message steered in may still run as a turn of its own after the first result:
                # its reply belongs to this one, nothing of it is dropped.
                if finished and not (steering is not None and steering.sent):
                    continue
                for notice in plan_events_from_sdk(book, "claude", sdk_message, plan_id):
                    plan_seen = True
                    yield notice
                if isinstance(sdk_message, AssistantMessage):
                    if sdk_message.error:
                        api_error = str(sdk_message.error)
                    size = context_tokens(sdk_message)
                    if size:
                        self._context[session.id] = size
                if isinstance(sdk_message, ResultMessage):
                    finished = True
                    if steering is not None:
                        # Messages from now on are queued in Home Assistant; the input ends.
                        steering.close()
                        if hub is not None:
                            hub.close(session.id, steerer)
                    sid = str(sdk_message.session_id or "")
                    if sid:
                        on_agent_id(sid)
                for event in map_claude_message(sdk_message, api_error):
                    if event.get("type") == "error" and event.get("code") == CLAUDE_PLAN_REJECTED_CODE:
                        snap = book.get("claude")
                        event = plan_rejection_error("claude", snap)
                        if not event.get("message"):
                            event["message"] = API_ERRORS.get("rate_limit", "")
                    if steering is not None and event.get("type") == "usage":
                        held_usage = add_usage(held_usage, event)
                        continue
                    yield event
                # Worker jobs (agent_run / agent_job) this chat finished over the MCP proxy.
                for worker in _take_worker_usage(self.runtime, session.id):
                    yield worker
            if not finished:
                refused_now = is_auth_failure(api_error=api_error) or bool(refused)
                yield error_event(AUTH_FAILED if refused_now else "Claude stopped without an answer.")
        except Exception as exc:
            text = public_error(exc, credential)
            if not finished and text != AUTH_FAILED and (refused or is_auth_failure(api_error=api_error)):
                text = AUTH_FAILED
            if finished:
                # The result is already in the chat. Claude Code exits non-zero after an error result.
                logger.debug("claude cli exit after result session=%s: %s", session.id, text)
            else:
                logger.warning("claude turn failed session=%s: %s", session.id, text)
                yield error_event(text)
        finally:
            if steering is not None:
                steering.close()
            if hub is not None:
                hub.close(session.id, steerer)
        if held_usage is not None:
            yield held_usage
        # Worker jobs that finished after the last streamed message, or before a failed turn, still count.
        for worker in _take_worker_usage(self.runtime, session.id):
            yield worker
        del plan_seen  # Plan limits come only from what Claude Code reports in the stream (no extra calls).
        if credential == CLI_LOGIN and (refused or is_auth_failure(api_error=api_error)):
            # The sign-in may have ended: ask the CLI again on the next status check.
            from app.claude_login import STATUS

            STATUS.invalidate()

    async def suggest_title(
        self,
        user: str,
        assistant: str = "",
        *,
        api_key: str = "",
        model: str = "",
    ) -> str | None:
        """A short chat title from the first message: one small Haiku call, no tools, no session."""
        del model  # the chat's model is far more than a few words need
        credential = resolve_credential(self.settings, api_key)
        if not credential:
            return None
        try:
            from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock, query
        except ImportError:
            return None
        options = ClaudeAgentOptions(
            cwd=str(self.settings.workspace_dir),
            setting_sources=[],
            strict_mcp_config=True,
            model=TITLE_MODEL,
            system_prompt=TITLE_SYSTEM,
            max_turns=1,
            env=claude_subprocess_env(self.settings, credential),
            mcp_servers={},
            stderr=lambda line: logger.debug("claude title cli: %s", redact(line, [credential])),
            **tool_policy(no_tools=True, full_tools=False, allow_internet=False, mcp_servers={}),
        )
        parts: list[str] = []
        result = ""
        failed = False
        try:
            self.settings.workspace_dir.mkdir(parents=True, exist_ok=True)
            # Read to the end: leaving the SDK's stream early closes it from the wrong task.
            async for message in query(prompt=title_prompt(user, assistant), options=options):
                if isinstance(message, AssistantMessage):
                    parts.extend(b.text for b in message.content if isinstance(b, TextBlock))
                elif isinstance(message, ResultMessage):
                    failed = bool(message.is_error)
                    result = str(message.result or "")
        except Exception as exc:
            if not (result or parts):
                logger.debug("claude title failed: %s", redact(str(exc), [credential]))
                return None
        if failed:
            return None
        return clean_title(result or "".join(parts)) or None

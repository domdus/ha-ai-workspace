from __future__ import annotations

import asyncio
import copy
import functools
import json
import logging
from dataclasses import replace
from urllib.parse import urlparse
from typing import Any, AsyncIterator

from aiohttp import ClientSession, ClientTimeout, web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .assist_agents import assist_agent_ids, async_assist_events, list_assist_agents
from .discovery import async_bind_runtime, version_info
from .const import (
    VERSION,
    ACTIVITY_ROLLBACK,
    activity_restore_expired,
    activity_restore_flags,
    change_history_ttl_days,
    approval_timeout_minutes,
    CLOUD_ONLY_MODELS,
    standing_chat_prompt,
    DOMAIN,
    MODE_CURSOR,
    MCP_COOLVER,
    format_ui_page,
    parse_ui_page,
    ui_theme_of,
    TOKEN_MODE_OFF,
    provider_token_mode,
    token_mode_allows_extras,
    token_mode_allows_files,
    token_mode_allows_tools,
    token_mode_clip_user,
    token_mode_fresh_agent,
    cross_chat_budget,
)
from .mcp_config import with_mcp_auth
from .mcp_observe import last_mcp_result, note_mcp_result
from .mcp_resolve import for_runtime, ha_hosts, hass_mcp_server_url
from .approvals import open_cards, register_approval_views
from .callback_keys import Caller
from .live_turn import end_turn, live_turn, settled_replay, start_turn
from .local_time import house_zone, stamped_now, time_rule
from .callback_keys import caller as callback_caller
from .callback_keys import issue as issue_callback_key
from .chat_scope import (
    clip_keeping_excerpt,
    cross_chat_event,
    handoff_note,
    mentions_chat,
    merge_reply_text,
    other_chat_context,
    public_events,
    split_cross_note,
    text_after_pause,
    text_after_tools,
)
from .error_text import public_error
from .files import attach_files_to_message, file_events, parse_client_files
from .images import caption_for, image_events, parse_client_images

try:
    from homeassistant.components.http import KEY_HASS
except ImportError:
    KEY_HASS = "hass"
from .redact import redact
from .small_talk import wants_house_tools
from .tool_names import name_tool_event
from .steer import (
    BUSY_STEER,
    FORWARDING,
    KIND_BOUNDARY,
    MAX_CHARS as STEER_MAX_CHARS,
    PENDING as STEER_PENDING,
    QUEUED as STEER_QUEUED,
    SteerTap,
    busy_mode_of,
    current_tap,
    forget_steers,
    reset_tap,
    set_tap,
    steer_box,
    steer_event,
    STEER_ANCHOR,
    stored_events as steer_stored_events,
    tidy_box,
)
from .store import MESSAGES_PAGE_MAX, Session, Store
from .titles import accept_generated_title, needs_title_summary, title_from_prompt
from .usage_cost import estimate_cost
from .usage_record import dashboard_payload, finalize_usage, record_usage_turn, record_worker_usage

logger = logging.getLogger(__name__)

_RUNTIME_PROVIDER_KINDS = frozenset({"cursor", "claude", "codex"})


def _is_runtime_provider(provider: Any) -> bool:
    return getattr(provider, "kind", "") in _RUNTIME_PROVIDER_KINDS
CHAT_GONE = "Chat not found. It may have been deleted, for example on another device."


def _sse(event: str, payload: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


def _session_dict(session: Session) -> dict:
    return {
        "id": session.id,
        "provider": session.provider,
        "title": session.title,
        "agent_id": session.agent_id,
        "model": session.model,
        "effort": str(getattr(session, "effort", "") or ""),
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "pinned": bool(getattr(session, "pinned", False)),
        "unread": bool(getattr(session, "unread", False)),
        "source_id": str(getattr(session, "source_id", "") or ""),
    }


def _messages_page_query(request: web.Request) -> tuple[int | None, int | None]:
    """``limit`` absent → full transcript (older frontends). With ``limit``, return a page only."""
    raw_limit = request.query.get("limit")
    if raw_limit in (None, ""):
        return None, None
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Invalid limit.") from None
    limit = max(1, min(limit, MESSAGES_PAGE_MAX))
    raw_before = request.query.get("before")
    if raw_before in (None, ""):
        return limit, None
    try:
        return limit, int(raw_before)
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Invalid before.") from None


def _message_dict(item) -> dict:
    try:
        events = json.loads(item.events)
    except json.JSONDecodeError:
        events = []
    return {
        "id": item.id,
        "role": item.role,
        "content": item.content,
        "events": public_events(events) if isinstance(events, list) else [],
        "created_at": item.created_at,
    }


def _hass(request: web.Request) -> HomeAssistant:
    app = request.app
    if KEY_HASS in app:
        return app[KEY_HASS]
    return app["hass"]


def _runtime(hass: HomeAssistant) -> dict[str, Any]:
    data = hass.data.get(DOMAIN)
    if data is None:
        # Still starting or reloading: the page tries again instead of showing a server error.
        raise web.HTTPServiceUnavailable(
            text="AI Workspace is starting. Try again in a moment.",
            headers={"Retry-After": "5"},
        )
    return data


def _runtime_headers_for(hass: HomeAssistant, user_id: str, accept: str = "application/json") -> dict[str, str]:
    uid = str(user_id or "anonymous")
    headers = {
        "Accept": accept,
        "Content-Type": "application/json",
        "X-Remote-User-Id": uid,
        "X-Hass-User-Id": uid,
    }
    token = str((hass.data.get(DOMAIN) or {}).get("runtime_token") or "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _runtime_headers(request: web.Request) -> dict[str, str]:
    user = request["hass_user"]
    uid = str(user.id) if user else "anonymous"
    return _runtime_headers_for(_hass(request), uid, request.headers.get("Accept", "application/json"))


# Runtime answers that mean the chat never reached the agent.
_RUNTIME_DOWN = frozenset({401, 403, 404, 502, 503, 504})
# What runtimes up to 1.6.0b7 accept in the helper fields; longer values made the whole turn fail
# with HTTP 422. `question` is a copy of the message, used only to pick tools and a title.
RUNTIME_QUESTION_CHARS = 8000
RUNTIME_HANDOFF_CHARS = 120000
RUNTIME_PROMPT_CHARS = 120000


def runtime_helper_fields(question: str, handoff: str = "", prompt: str = "") -> tuple[str, str, str]:
    """The helper fields cut to what every runtime accepts (the newest part of the handoff)."""
    handoff = handoff or ""
    if len(handoff) > RUNTIME_HANDOFF_CHARS:
        handoff = "…" + handoff[-(RUNTIME_HANDOFF_CHARS - 1):]
    return (question or "")[:RUNTIME_QUESTION_CHARS], handoff, (prompt or "")[:RUNTIME_PROMPT_CHARS]


def _validation_text(detail: list) -> str:
    """FastAPI's 422 detail (a list of problems) as one sentence."""
    for item in detail:
        if not isinstance(item, dict):
            continue
        field = ".".join(str(part) for part in (item.get("loc") or [])[1:]) or "request"
        if item.get("type") == "string_too_long":
            limit = (item.get("ctx") or {}).get("max_length")
            if field == "message":
                return (
                    "This message is too long for the AI Workspace Runtime"
                    + (f" (at most {int(limit):,} characters, files included)" if limit else "")
                    + ". Shorten it or attach less."
                )
            return f"The AI Workspace Runtime refused the request: {field} is too long."
        message = str(item.get("msg") or "").strip()
        if message:
            return f"The AI Workspace Runtime refused the request: {field}: {message}"[:400]
    return ""


def _runtime_error(status: int, text: str) -> str:
    try:
        detail = json.loads(text).get("detail")
    except (json.JSONDecodeError, AttributeError):
        detail = None
    if isinstance(detail, str) and detail.strip():
        return detail.strip()[:400]
    if isinstance(detail, list):
        explained = _validation_text(detail)
        if explained:
            return explained
    if status == 401:
        return "The AI Workspace Runtime refused the token. Set the same Runtime token on both sides."
    if status == 404:
        return (
            "This chat exists in Home Assistant but the AI Workspace Runtime did not have a matching session "
            "(often after a container rebuild). The integration retried once; if this persists, check the "
            "Runtime URL and token on the agent."
        )
    return f"The AI Workspace Runtime answered HTTP {status}."


async def _create_runtime_session(
    hass: HomeAssistant,
    user_id: str,
    session_id: str | None = None,
    agent_id: str | None = None,
    provider: str = "cursor",
) -> str | None:
    base = str((_runtime(hass).get("runtime_url") or "")).rstrip("/")
    if not base:
        return None
    http: ClientSession = async_get_clientsession(hass)
    payload: dict[str, str] = {"provider": provider if provider in _RUNTIME_PROVIDER_KINDS else "cursor"}
    if session_id:
        payload["id"] = session_id
    if agent_id:
        payload["agent_id"] = agent_id
    try:
        resp = await http.post(
            f"{base}/api/sessions",
            json=payload,
            headers=_runtime_headers_for(hass, user_id),
            timeout=ClientTimeout(total=10),
        )
        if resp.status >= 400:
            resp.release()
            return None
        body = await resp.json()
        resp.release()
    except Exception:
        logger.debug("runtime session create skipped", exc_info=True)
        return None
    return str((body or {}).get("id") or "") or None


def _runtime_unreachable(hass: HomeAssistant, kind: str = "cursor") -> str:
    """Why a chat could not reach the Runtime: pairing or token problems say so themselves."""
    for item in (_runtime(hass).get("providers") or {}).values():
        info = getattr(item, "info", None)
        if getattr(item, "kind", "") == kind and info is not None and not info.available and info.reason:
            return str(info.reason)
    return (
        "Home Assistant could not sync this chat to the AI Workspace Runtime. "
        "Check the Runtime URL and token on the agent, then try again."
    )


async def _ensure_runtime_session(
    hass: HomeAssistant,
    user_id: str,
    session: Session,
    *,
    rebind: bool = True,
    runtime_provider: str = "cursor",
) -> bool:
    base = str((_runtime(hass).get("runtime_url") or "")).rstrip("/")
    if not base:
        return False
    http: ClientSession = async_get_clientsession(hass)
    agent_id = str(session.agent_id or "").strip() or None
    try:
        existing = await http.get(
            f"{base}/api/sessions/{session.id}",
            headers=_runtime_headers_for(hass, user_id),
            timeout=ClientTimeout(total=8),
        )
        status = existing.status
        existing.release()
        if status == 200:
            return True
    except Exception:
        logger.debug("runtime session lookup skipped", exc_info=True)
    for _ in range(2):
        created = await _create_runtime_session(
            hass, user_id, session.id, agent_id, provider=runtime_provider
        )
        if created:
            return True
    logger.warning("runtime session sync failed session=%s", session.id)
    if rebind:
        # The Runtime may have moved, for example to the beta App or a new Docker host:
        # look for it again instead of failing every chat against the old address.
        url = (await async_bind_runtime(hass, _runtime(hass), force=True) or "").rstrip("/")
        if url and url != base:
            logger.info("AI Workspace Runtime moved from %s to %s; syncing the chat there", base, url)
            return await _ensure_runtime_session(hass, user_id, session, rebind=False, runtime_provider=runtime_provider)
    return False


async def _iter_sse(resp) -> AsyncIterator[tuple[str, dict]]:
    buffer = ""
    async for chunk in resp.content.iter_any():
        buffer += chunk.decode("utf-8", errors="replace")
        while "\n\n" in buffer:
            raw, buffer = buffer.split("\n\n", 1)
            event = "message"
            data_lines: list[str] = []
            for line in raw.split("\n"):
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].strip())
            if not data_lines:
                continue
            try:
                payload = json.loads("\n".join(data_lines))
            except json.JSONDecodeError:
                continue
            yield event, payload if isinstance(payload, dict) else {"type": event}


def _runtime_agent_overrides(
    hass: HomeAssistant,
    access_token: str | None = None,
    admin: bool = True,
    session_id: str = "",
    read_only: bool = False,
) -> dict[str, Any]:
    """MCP servers and options for one Runtime turn.

    ``read_only`` (a chat of a user who is not an administrator): Home Assistant's read tools only
    (house_read.py, with the user's own login) and the user's own chats. Never /api/mcp, whose
    Assist tools switch devices, and never the administrator's MCP connections.
    """
    settings = _runtime(hass).get("settings")
    extra: dict[str, Any] = {}
    if settings is None:
        return extra
    if read_only:
        from .house_read import SERVER_NAME as HOUSE_SERVER, mcp_server_config as house_mcp_server_config

        admin = False
        servers = {HOUSE_SERVER: house_mcp_server_config(hass)}
    elif admin:
        servers = dict(getattr(settings, "mcp_servers", None) or {})
        if str(getattr(settings, "mcp_kind", "") or "") == MCP_COOLVER:
            servers.pop("mcp", None)
    elif "mcp_server" in hass.config.components:
        servers = {"mcp": {"type": "http", "url": hass_mcp_server_url(hass)}}
    else:
        servers = {}
    from .chat_tools import SERVER_NAME as CHATS_SERVER, mcp_server_config as chats_mcp_server_config

    # Read-only list_chats / read_chat for every user: the endpoint only shows the caller's own chats
    # (suggest_new_chat only to administrators, ChatsMcpView).
    servers[CHATS_SERVER] = chats_mcp_server_config(hass, session_id) if session_id else chats_mcp_server_config(hass)
    servers = with_mcp_auth(servers, access_token=str(access_token or ""), ha_hosts=ha_hosts(hass))
    from .discovery import _runtime_hass_url

    servers = for_runtime(servers, hass, str(_runtime(hass).get("runtime_url") or ""), _runtime_hass_url(hass))
    if servers or not admin:
        # The Runtime sends Accept-Language to every MCP server: server-made texts (approval prompts,
        # elicitation fields) can only be translated there.
        extra["mcp"] = {
            "servers": servers,
            "exclusive": not admin,
            "language": str(getattr(hass.config, "language", "") or ""),
        }
    model = str(getattr(settings, "model", "") or "").strip()
    if model in CLOUD_ONLY_MODELS:
        model = ""
    if model:
        extra["model"] = model
    extra["shorten_mcp_results"] = bool(getattr(settings, "shorten_mcp_results", True))
    extra["change_history"] = bool(getattr(settings, "change_history", True))
    return extra


def _full_tools(user_id: str, admin: bool) -> bool:
    """Shell and file tools only for a signed-in administrator, never for a voice satellite."""
    return bool(admin) and bool(user_id) and user_id != "assist"


async def _runtime_chat(
    hass: HomeAssistant,
    user_id: str,
    session: Session,
    message: str,
    origin: str = "",
    images: list[dict] | None = None,
    files: list[dict] | None = None,
    language: str = "",
    headers: dict[str, str] | None = None,
    model: str = "",
    effort: str = "",
    api_key: str = "",
    access_token: str | None = None,
    handoff: str = "",
    question: str = "",
    admin: bool = True,
    agent: str = "",
    allow_internet: bool = False,
    token_mode: str = TOKEN_MODE_OFF,
    runtime_provider: str = "cursor",
    title: bool = False,
    tool_policy: dict | None = None,
    read_only: bool = False,
) -> AsyncIterator[dict]:
    """One SDK runtime turn (Cursor, Claude or Codex). Reduce token usage works as on cloud agents.

    ``title``: the chat's first turn, and its first title had to shorten the message. The Runtime then
    has the engine write a short title next to the reply and sends it as a "title" event.

    ``read_only``: a chat of a user who is not an administrator. Only the read tools of house_read.py
    and the user's own chats, no shell, files, web or worker; the Runtime's MCP proxy also refuses
    every tool that is not a read (task_guard, policy ``read_only``).
    """
    if read_only:
        admin = False
        allow_internet = False
    runtime_kind = runtime_provider if runtime_provider in _RUNTIME_PROVIDER_KINDS else "cursor"
    base = str((_runtime(hass).get("runtime_url") or "")).rstrip("/")
    if not base:
        yield {"type": "error", "message": "AI Workspace Runtime is not configured.", "connection": True}
        return
    if not await _ensure_runtime_session(hass, user_id, session, runtime_provider=runtime_kind):
        yield {"type": "error", "message": _runtime_unreachable(hass, runtime_kind), "connection": True}
        return
    # Syncing may have found the Runtime at a new address.
    base = str((_runtime(hass).get("runtime_url") or "")).rstrip("/")
    http: ClientSession = async_get_clientsession(hass)
    settings = _runtime(hass).get("settings")
    standing = standing_chat_prompt(
        settings,
        admin=admin,
        language=language,
        origin=origin,
        mode=token_mode,
        time_zone_rule=time_rule(house_zone(hass)),
        **({"read_only": True} if read_only else {}),
    )
    if not token_mode_allows_files(token_mode):
        images, files = [], []
    clip = token_mode_clip_user(token_mode)
    if clip:
        # An excerpt from another chat comes after the message and is never clipped with it.
        message = clip_keeping_excerpt(message, clip)
    user_text = stamped_now(attach_files_to_message(message, files or []), house_zone(hass))
    asked = (question or message).strip()
    from .notes import notes_update, remember_nudge

    # Under Save tokens the Runtime keeps the agent for a while (Claude until it grows, Cursor a few turns),
    # so a warm agent still needs to hear when the notes change.
    changed_notes = notes_update(hass, settings, session.id)
    if changed_notes:
        user_text = f"{user_text}\n\n{changed_notes}"
    nudge = remember_nudge(settings, asked, admin=admin)
    if nudge:
        user_text = f"{user_text}\n\n{nudge}"
    short_question, handoff, short_prompt = runtime_helper_fields((question or message).strip(), handoff, standing)
    payload: dict[str, Any] = {
        "message": f"{standing}\n\n{user_text}" if standing else user_text,
        "question": short_question,
        "origin": origin,
        "history_in_ha": True,
        "full_tools": _full_tools(user_id, admin),
        "allow_internet": bool(allow_internet),
        "fresh": token_mode_fresh_agent(token_mode),
        "no_tools": not token_mode_allows_tools(token_mode),
        "titles": token_mode_allows_extras(token_mode),
    }
    if title and token_mode_allows_extras(token_mode):
        # Home Assistant owns the chat's history: only it knows this is the first turn.
        payload["title_now"] = True
    if standing:
        payload["prompt"] = short_prompt
    if session.agent_id and runtime_kind == "cursor":
        # Only a Cursor agent can pick up an agent id kept in Home Assistant.
        payload["sync_agent_id"] = str(session.agent_id)
    # The Runtime moves the chat to this engine when it started on another one.
    payload["provider"] = runtime_kind
    if images:
        payload["images"] = [
            {"name": item["name"], "mime": item["mime"], "data": item["data"]} for item in images
        ]
    token = str(access_token or "").strip()
    if not token:
        from .conversation import _login_token

        token = str(await _login_token(hass, user_id) or "").strip()
    # Agent task runs have no chat: suggest_new_chat stays out (no session in the chats URL).
    payload.update(
        _runtime_agent_overrides(
            hass,
            access_token=token,
            admin=admin,
            session_id="" if tool_policy else session.id,
            **({"read_only": True} if read_only else {}),
        )
    )
    if read_only and not tool_policy:
        # The second lock: the Runtime's MCP proxy refuses every call that does not read (task_guard),
        # whatever server it goes to. Home Assistant (house_read.py) already offers nothing else.
        payload["tool_policy"] = {"read_only": True, "web": False}
        payload["full_tools"] = False
        payload["allow_internet"] = False
        if isinstance(payload.get("mcp"), dict):
            payload["mcp"] = {**payload["mcp"], "exclusive": True}
    if tool_policy:
        # Agent task run: no shell or file tools, only the MCP servers Home Assistant sends (all behind
        # the Runtime's proxy, which refuses calls by task_guard), and always with tools attached.
        # web_tools: the engine's own web search and page fetch (read-only, no shell) when the task
        # allows web search and the agent's Allow internet is on. Runtimes before 1.6.6b1 ignore it.
        payload["tool_policy"] = dict(tool_policy)
        payload["full_tools"] = False
        payload["allow_internet"] = False
        payload["web_tools"] = bool(tool_policy.get("web", True)) and bool(allow_internet)
        payload["fresh"] = True
        if isinstance(payload.get("mcp"), dict):
            payload["mcp"] = {**payload["mcp"], "exclusive": True}
    if model:
        payload["model"] = model
    if effort:
        # Save tokens drops the effort on cloud agents, where it also caps the reply length. The Runtime has
        # no such cap: without the effort, Claude Code and Cursor fell back to their own, often higher, default.
        payload["effort"] = effort
    if api_key:
        payload["api_key"] = api_key
    if handoff:
        payload["handoff"] = handoff
    steering = busy_mode_of(getattr(settings, "busy_input", "")) == BUSY_STEER and current_tap() is not None
    if steering:
        # Messages sent while this turn runs go to the engine (POST /steer); older Runtimes ignore this.
        payload["steer"] = True
    # The Runtime's Change History callbacks for this turn must carry this key.
    payload["callback_key"] = issue_callback_key(hass, user_id, session.id, agent or "Cursor", access_token=token)
    # How long a question from an MCP tool (elicitation, worker approval) waits for the user's click.
    payload["approval_timeout"] = approval_timeout_minutes(getattr(settings, "approval_timeout_minutes", None)) * 60
    sent = {**(headers or _runtime_headers_for(hass, user_id)), "Accept": "text/event-stream"}
    if agent:
        sent["X-Ai-Workspace-Agent"] = agent
    resp = None
    for attempt in range(2):
        try:
            resp = await http.post(
                f"{base}/api/sessions/{session.id}/chat",
                json=payload,
                headers=sent,
                timeout=ClientTimeout(total=None, sock_read=600),
            )
        except Exception as exc:
            yield {
                "type": "error",
                "message": f"AI Workspace runtime is unreachable at {base}: {exc}",
                "connection": True,
            }
            return
        if resp.status != 404 or attempt:
            break
        resp.release()
        resp = None
        logger.info("runtime chat 404, resyncing session=%s", session.id)
        if not await _ensure_runtime_session(hass, user_id, session, runtime_provider=runtime_kind):
            yield {"type": "error", "message": _runtime_error(404, ""), "connection": True}
            return
    if resp is None:
        yield {"type": "error", "message": _runtime_error(404, ""), "connection": True}
        return
    try:
        if resp.status >= 400:
            yield {
                "type": "error",
                "message": _runtime_error(resp.status, await resp.text()),
                "connection": resp.status in _RUNTIME_DOWN,
            }
            return
        tap = current_tap() if steering else None
        steer_headers = {key: value for key, value in sent.items() if key.lower() != "accept"}
        async for name, payload in _iter_sse(resp):
            event = dict(payload)
            event.setdefault("type", name)
            if event.get("type") == "steer_ready":
                # The engine can take messages sent while it works: they are forwarded from now on.
                if tap is not None:
                    zone = house_zone(hass)

                    async def forward(item_id: str, text: str) -> bool:
                        return await _runtime_steer(
                            http, base, session.id, item_id, stamped_now(text, zone), steer_headers
                        )

                    tap.forward_ready(forward)
                continue
            await _ingest_runtime_plan_event(hass, event)
            yield _localized_runtime_error(hass, event, language)
    finally:
        if steering and current_tap() is not None:
            current_tap().off()
        resp.release()


async def _runtime_steer(
    http: ClientSession, base: str, session_id: str, item_id: str, text: str, headers: dict[str, str]
) -> bool:
    """Hand a steer message to the Runtime's running turn. True only when the engine took it.

    The Runtime remembers each id's answer, so asking again after a dropped connection never
    delivers it twice. When it cannot be asked at all, the message is queued instead.
    """
    for attempt in range(2):
        try:
            resp = await http.post(
                f"{base}/api/sessions/{session_id}/steer",
                json={"id": item_id, "text": text},
                headers=headers,
                timeout=ClientTimeout(total=45),
            )
            try:
                if resp.status == 404 and attempt == 0:
                    # Older Runtime without steering, or the chat is not known there: queue it.
                    return False
                if resp.status >= 400:
                    raise RuntimeError(f"HTTP {resp.status}")
                body = await resp.json(content_type=None)
            finally:
                resp.release()
            return str((body or {}).get("state") or "") == "injected"
        except Exception:
            logger.debug("runtime steer attempt %s failed session=%s", attempt + 1, session_id, exc_info=True)
            if attempt == 0:
                await asyncio.sleep(1)
    return False


def reply_position(parts: list[str], tools: list) -> dict[str, Any]:
    """How far the running reply is: characters of its text (as stored), tool steps so far, and
    the last words before that point (so the chat finds the spot in the stored text)."""
    text = "".join(parts).strip()
    return {"chars": len(text), "tools": len(tools), "before": text[-STEER_ANCHOR:]}


def _turn_position(turn) -> dict[str, Any] | None:
    getter = getattr(turn, "steer_at", None) if turn is not None else None
    if not callable(getter):
        return None
    try:
        return getter()
    except Exception:
        return None


async def _store_steer(hass, store: Store, session_id: str, item, at: dict[str, Any] | None = None) -> None:
    """The steered message joins the chat history as a user message, marked as steered in."""
    try:
        await asyncio.shield(
            hass.async_add_executor_job(
                store.add_message,
                session_id,
                "user",
                item.text,
                json.dumps(steer_stored_events(item, at), ensure_ascii=False),
            )
        )
    except Exception:
        logger.warning("steered message not stored session=%s", session_id, exc_info=True)


async def _tell_turn(turn, event: dict) -> None:
    """A steer state change to the pages following the turn and to the page that sent it."""
    if turn is None:
        return
    turn.publish(event)
    direct = getattr(turn, "direct", None)
    if callable(direct):
        try:
            await direct(event)
        except Exception:
            logger.debug("steer event not written", exc_info=True)


def _format_plan_reset(hass, epoch: object) -> str:
    if epoch in (None, "", 0):
        return "?"
    from datetime import datetime, timezone

    from .usage_record import zone_info

    try:
        ts = int(epoch)
    except (TypeError, ValueError):
        return "?"
    when = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(zone_info(hass))
    return when.strftime("%H:%M")


def _localized_runtime_error(hass, event: dict, language: str = "") -> dict:
    """Runtime errors with a known code read in the chat's language (the Runtime only knows English)."""
    if event.get("type") != "error":
        return event
    from .local_text import (
        CLAUDE_AUTH_FAILED_CODE,
        CODEX_AUTH_FAILED_CODE,
        claude_auth_failed_text,
        codex_auth_failed_text,
        plan_rejected_text,
    )

    code = str(event.get("code") or "")
    if code == CLAUDE_AUTH_FAILED_CODE:
        return {**event, "message": claude_auth_failed_text(language)}
    if code == CODEX_AUTH_FAILED_CODE:
        return {**event, "message": codex_auth_failed_text(language)}
    # Claude always; Codex and Cursor only with a reset time, else their own message says more.
    if code.endswith("_plan_rejected") and (code == "claude_plan_rejected" or event.get("reset_at")):
        return {
            **event,
            "message": plan_rejected_text(
                language,
                engine=str(event.get("engine") or code.split("_", 1)[0]),
                window=str(event.get("window") or "session"),
                reset=_format_plan_reset(hass, event.get("reset_at")),
            ),
        }
    return event


async def _ingest_runtime_plan_event(hass, event: dict) -> None:
    from .plan_quota import ENGINES
    from .plan_quota_store import async_merge_plan_quota

    kind = event.get("type")
    engine = str(event.get("engine") or "claude").strip().lower()
    if engine not in ENGINES:
        return
    if kind in {"plan_notice", "plan_usage"}:
        from .plan_quota import snapshot_from_event

        try:
            await async_merge_plan_quota(hass, engine, snapshot_from_event(event))
        except Exception:  # noqa: BLE001 - plan data is extra; the chat must go on.
            logger.debug("plan quota not stored", exc_info=True)


async def async_agent_events(
    hass: HomeAssistant,
    user_id: str,
    session: Session,
    provider: Any,
    message: str,
    *,
    language: str = "",
    origin: str = "",
    access_token: str | None = None,
    handoff: str = "",
    question: str = "",
    tools: bool | None = None,
    admin: bool = True,
    force_tools: bool = False,
    tool_policy: dict | None = None,
    effort: str = "",
) -> AsyncIterator[dict]:
    """Run one turn for Assist or any caller that is not an HTTP chat request.

    tool_policy: limits of an agent task run (task_guard), enforced by the cloud agent's tool loop or
    the Runtime's MCP proxy. effort: a level for this turn (a task's own effort), else the agent's.
    """
    data = _runtime(hass)
    store: Store = data["store"]
    provider = _effort_provider(hass, data, provider, effort)

    def on_agent_id(agent_id: str) -> None:
        if session.agent_id != agent_id:
            hass.async_add_executor_job(store.set_agent_id, session.id, agent_id)
        session.agent_id = agent_id

    if _is_runtime_provider(provider):
        async for event in _runtime_chat(
            hass,
            user_id,
            session,
            message,
            origin,
            language=language,
            model=str(getattr(provider, "model", "") or ""),
            effort=str(getattr(provider, "effort", "") or ""),
            api_key=str(getattr(provider, "api_key", "") or ""),
            access_token=access_token,
            handoff=handoff,
            question=question,
            admin=admin,
            agent=_agent_label(provider),
            allow_internet=bool(getattr(provider, "allow_internet", False)),
            token_mode=provider_token_mode(provider),
            runtime_provider=str(getattr(provider, "kind", "") or "cursor"),
            tool_policy=tool_policy,
        ):
            yield event
        return
    if provider is None:
        yield {"type": "error", "message": "Add an agent under AI Workspace in Devices & services."}
        return
    async for event in provider.send(
        session,
        message,
        on_agent_id,
        access_token=access_token,
        frontend_origin=origin,
        language=language,
        tools=tools,
        admin=admin,
        force_tools=force_tools,
        **({"tool_policy": tool_policy} if tool_policy else {}),
        **(await _activity_kwargs(hass, provider, user_id, session.id, access_token)),
    ):
        yield event


def _with_model(provider: Any, model: str) -> Any:
    """The same agent with another model for one chat (model switcher). The shared agent is not changed."""
    model = str(model or "").strip()
    if provider is None or not model:
        return provider
    if _is_runtime_provider(provider):
        if model == str(getattr(provider, "model", "") or ""):
            return provider
        clone = copy.copy(provider)
        clone.model = model
        return clone
    settings = getattr(provider, "settings", None)
    if settings is None or model == str(getattr(settings, "model", "") or ""):
        return provider
    # One copy per model, kept on the agent, so what it learns about that model (no effort,
    # no streaming, no forced tool) survives between turns and does not leak from the default.
    clones = provider.__dict__.setdefault("_model_clones", {})
    clone = clones.get(model)
    if clone is None:
        fresh = type(provider)(provider.hass, replace(settings, model=model), provider.store)
        clone = clones[model] = fresh
    return clone


async def _offered_model(hass: HomeAssistant, data: dict[str, Any], agent_id: str, model: str) -> str:
    """A per-chat model only counts when the switcher is on and offers it for that agent."""
    model = str(model or "").strip()
    if not model or not getattr(data.get("settings"), "model_switcher", False):
        return ""
    from .agents import entry_agents
    from .model_list import async_agent_models

    agent = next((item for item in entry_agents(data["entry"]) if item.id == agent_id), None)
    if agent is None:
        return ""
    return model if model in await async_agent_models(hass, agent) else ""


def _default_agent(hass: HomeAssistant, data: dict[str, Any]) -> str:
    """Configured default agent id. YAML may name it by title.

    With Fallback on, its list decides: the preferred agent, or the next one while it is known to wait.
    """
    from .fallback import first_ready
    from .fallback_ha import available_of, book_of, fallback_chain

    chain = fallback_chain(data)
    if chain:
        return first_ready(chain, book_of(hass, data), available_of(data))
    wanted = str(getattr(data.get("settings"), "default_agent", "") or "").strip()
    if not wanted:
        return ""
    rows = [item.info for item in (data.get("providers") or {}).values()]
    for info in rows:
        if info.id == wanted:
            return info.id
    for info in rows:
        if (info.title or info.label).casefold() == wanted.casefold():
            return info.id
    for row in list_assist_agents(hass):
        if wanted in {row.get("id"), row.get("label")}:
            return str(row.get("id") or "")
    return ""


def _assist_ids(hass: HomeAssistant, admin: bool) -> set[str]:
    """Home Assistant's own conversation agents a user may chat with here: administrators only.

    They act on their own (switch devices, run scripts) and cannot be limited to reading, so a chat of
    a user who is not an administrator (read-only, house_read.py) never uses them.
    """
    return assist_agent_ids(hass) if admin else set()


def _known_agent(hass: HomeAssistant, data: dict[str, Any], agent: str, admin: bool = True) -> bool:
    return bool(agent) and (agent in (data.get("providers") or {}) or agent in _assist_ids(hass, admin))


def _send_provider(data: dict[str, Any], session: Session):
    providers = data.get("providers") or {}
    ready = next((item for item in providers.values() if item.info.available), None)
    if ready is not None:
        return ready
    return providers.get(session.provider)


async def _cleanup_pruned_sessions(
    hass: HomeAssistant,
    session_ids: list[str],
    request: web.Request | None = None,
) -> None:
    if not session_ids:
        return
    data = hass.data.get(DOMAIN) or {}
    base = str((data.get("runtime_url") or "")).rstrip("/")
    if not base or request is None:
        return
    http: ClientSession = async_get_clientsession(hass)
    headers = _runtime_headers(request)
    for session_id in session_ids:
        try:
            await http.delete(
                f"{base}/api/sessions/{session_id}",
                headers=headers,
                timeout=ClientTimeout(total=5),
            )
        except Exception:
            logger.debug("runtime prune delete skipped", exc_info=True)


async def _prune_user_chats(
    hass: HomeAssistant,
    store: Store,
    user_id: str,
    request: web.Request | None = None,
) -> None:
    settings = (hass.data.get(DOMAIN) or {}).get("settings")
    keep = int(getattr(settings, "keep_chats", 30) or 30)
    deleted = await hass.async_add_executor_job(store.prune_sessions, user_id, keep)
    await _cleanup_pruned_sessions(hass, deleted, request)


async def _prune_all_chats(hass: HomeAssistant, store: Store, keep: int) -> None:
    user_ids = await hass.async_add_executor_job(store.list_user_ids)
    for user_id in user_ids:
        deleted = await hass.async_add_executor_job(store.prune_sessions, user_id, keep)
        await _cleanup_pruned_sessions(hass, deleted, None)


def _bearer(request: web.Request) -> str:
    auth = str(request.headers.get("Authorization") or "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _signed_in(request: web.Request):
    user = request.get("hass_user")
    if user is None:
        raise web.HTTPUnauthorized(text="Sign in through Home Assistant.")
    return user


def _allow_users(request: web.Request) -> bool:
    settings = _runtime(_hass(request)).get("settings")
    return bool(getattr(settings, "allow_users", False))


def _user_id(request: web.Request) -> str:
    user = _signed_in(request)
    if not getattr(user, "is_admin", False) and not _allow_users(request):
        raise web.HTTPForbidden(text="Administrator only.")
    return str(user.id)


def _clean_origin(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parsed = urlparse(text)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def _frontend_origin(request: web.Request, body: dict) -> str:
    host = (request.headers.get("X-Forwarded-Host") or request.host or "").split(",")[0].strip()
    proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "http").split(",")[0].strip()
    fallback = f"{proto}://{host}" if host else ""
    for raw in (body.get("origin"), request.headers.get("Origin"), fallback):
        origin = _clean_origin(str(raw or ""))
        if origin:
            return origin
    return ""


class UiView(HomeAssistantView):
    url = "/api/ai_workspace/ui"
    name = "api:ai_workspace:ui"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        user = _signed_in(request)
        runtime = _runtime(_hass(request))
        settings = runtime["settings"]
        admin = bool(getattr(user, "is_admin", False))
        from .voice import overlay_tts_heavy, stt_fallback_engine

        fallback, fallback_name = stt_fallback_engine(_hass(request), settings)
        default_agent = _default_agent(_hass(request), runtime)
        if not admin and default_agent not in (runtime.get("providers") or {}):
            default_agent = ""
        return self.json(
            {
                "dictate": bool(settings.enable_dictate),
                "allowed": bool(getattr(user, "is_admin", False) or settings.allow_users),
                "stt": settings.stt_engine,
                # HA engine the chat records with when the browser cannot dictate (Brave).
                "stt_fallback": fallback,
                "stt_fallback_name": fallback_name,
                "tts": settings.tts_engine,
                "speak": bool(settings.speak_replies),
                "tts_heavy": overlay_tts_heavy(_hass(request), settings.tts_engine),
                "tts_natural": bool(getattr(settings, "tts_natural", True)),
                # Change History, Usage and costs are for administrators: the page hides their buttons.
                "change_history": admin and bool(getattr(settings, "change_history", True)),
                "track_usage": admin and bool(getattr(settings, "track_usage", True)),
                "show_chat_usage": admin and bool(getattr(settings, "show_chat_usage", True)),
                # Tells the page this user's chat is read-only (house_read.py).
                "read_only": not admin,
                "ui_theme": ui_theme_of(getattr(settings, "ui_theme", "standard")),
                "default_agent": default_agent,
                "model_switcher": bool(getattr(settings, "model_switcher", False)),
                # The Effort picker under the prompt (shown only for engines and models with effort).
                "effort_switcher": bool(getattr(settings, "effort_switcher", True)),
                # The "Continue in a new chat" button under every finished reply (new_chat.js).
                "new_chat_button": bool(getattr(settings, "new_chat_button", True)),
                # Swipe on the composer between chats (chat_swipe.js).
                "swipe_unread": bool(getattr(settings, "swipe_unread", True)),
                # Messages sent while a reply runs: "queue" (after the reply) or "steer" (into it).
                "busy_input": busy_mode_of(getattr(settings, "busy_input", "")),
                # The chat header shows the active agent as a badge while the fallback list is on.
                "fallback": bool(_fallback_chain_of(runtime)),
                # Integration version: an open page with older JS offers a reload.
                "version": VERSION,
            }
        )


def _fallback_chain_of(data: dict[str, Any]) -> list[str]:
    from .fallback_ha import fallback_chain

    return fallback_chain(data)


class HealthView(HomeAssistantView):
    url = "/api/ai_workspace/health"
    name = "api:ai_workspace:health"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        _user_id(request)
        data = _runtime(_hass(request))
        settings = data["settings"]
        providers = (data.get("providers") or {}).values()
        return self.json(
            {
                "ok": True,
                "runtime": bool(data.get("runtime_url")),
                "cursor": any(getattr(item, "kind", "") == "cursor" and item.info.available for item in providers),
                "claude": any(getattr(item, "kind", "") == "claude" and item.info.available for item in providers),
                "codex": any(getattr(item, "kind", "") == "codex" and item.info.available for item in providers),
                "overlay": settings.enable_overlay,
                "dictate": settings.enable_dictate,
                # Integration and Runtime have separate versions; only min_runtime matters.
                **version_info(data),
            }
        )


class ProvidersView(HomeAssistantView):
    url = "/api/ai_workspace/providers"
    name = "api:ai_workspace:providers"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        _user_id(request)
        hass = _hass(request)
        data = _runtime(hass)
        if any(
            getattr(item, "kind", "") in _RUNTIME_PROVIDER_KINDS and not item.info.available
            for item in (data.get("providers") or {}).values()
        ):
            await async_bind_runtime(hass, data, force=True)
        from .billing import async_runtime_credentials, resolve_row

        providers = list(data["providers"].values())
        # Runtime agents bill whatever the Runtime's own credential is: ask it (cached 30 s). Unknown
        # (unreachable, older Runtime) resolves to $, never to plan limits.
        needs_runtime = any(getattr(item.info, "billing", "") == "runtime" for item in providers)
        credentials = await async_runtime_credentials(hass) if needs_runtime else {}
        rows = []
        for item in providers:
            row = item.info.as_dict()
            row["kind"] = getattr(item, "kind", "api")
            rows.append(resolve_row(row, item, credentials))
        if _is_admin(request):
            # Home Assistant's own conversation agents: administrators only (_assist_ids).
            rows.extend(list_assist_agents(hass))
        return self.json(rows)


class ModelsView(HomeAssistantView):
    """Models the chat model switcher offers for one agent."""

    url = "/api/ai_workspace/models"
    name = "api:ai_workspace:models"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        _user_id(request)
        hass = _hass(request)
        data = _runtime(hass)
        from .agents import entry_agents
        from .model_list import async_agent_models

        wanted = str(request.query.get("agent_id") or "").strip()
        agent = next((item for item in entry_agents(data["entry"]) if item.id == wanted), None)
        if agent is None:
            return self.json({"agent_id": wanted, "default": "", "models": []})
        models = await async_agent_models(hass, agent)
        provider = (data.get("providers") or {}).get(agent.id)
        info = getattr(provider, "info", None)
        from .model_lifecycle import labels

        default = getattr(info, "model", "") or (models[0] if models else "")
        return self.json(
            {
                "agent_id": agent.id,
                "default": default,
                "models": models,
                # {model: {"state": "deprecated"|"retired", "date", "replacement"}}: marks in the picker.
                "lifecycle": labels(models) if agent.mode != MODE_CURSOR else {},
                # Effort picker: {model: [levels]} ("" = the agent's own model) and the agent's default level.
                **_effort_choices(hass, data, provider, [default, *models]),
            }
        )


def _effort_choices(hass: HomeAssistant, data: dict[str, Any], provider: Any, models: list[str]) -> dict[str, Any]:
    """Levels the chat's Effort picker offers per model; none for a Runtime too old for them."""
    from .effort import (
        RUNTIME_KINDS,
        levels_for,
        normalize,
        provider_effort,
        provider_kind,
        provider_model,
        version_ok,
    )
    from .model_list import live_efforts

    if provider is None:
        return {"efforts": {}, "effort_default": ""}
    kind = provider_kind(provider)
    own = provider_model(provider)
    old_runtime = kind in RUNTIME_KINDS and not version_ok(str(data.get("runtime_version") or ""))
    efforts: dict[str, list[str]] = {}
    for name in ["", *models]:
        name = str(name or "").strip()
        if name in efforts:
            continue
        model = name or own
        live = live_efforts(hass, kind, model)
        if live is None and not name and kind == "codex":
            live = live_efforts(hass, kind, "")
        efforts[name] = [] if old_runtime else levels_for(kind, model, live)
    return {"efforts": efforts, "effort_default": normalize(provider_effort(provider))}


def _chat_effort(data: dict[str, Any], session: Any) -> str:
    """The chat's own effort level, "" when the picker is off or the chat follows the agent."""
    from .effort import normalize

    if not bool(getattr(data.get("settings"), "effort_switcher", True)):
        return ""
    return normalize(getattr(session, "effort", ""))


def _effort_provider(hass: HomeAssistant, data: dict[str, Any], provider: Any, chat_effort: str) -> Any:
    """The agent with the effort this turn sends (the chat's level, else the agent's own)."""
    from .effort import provider_effort, provider_kind, provider_model, turn_effort, with_effort
    from .model_list import live_efforts

    if provider is None or not provider_kind(provider):
        return provider
    kind = provider_kind(provider)
    model = provider_model(provider)
    level = turn_effort(
        kind,
        model,
        chat_effort,
        provider_effort(provider),
        runtime_version=str(data.get("runtime_version") or ""),
        live=live_efforts(hass, kind, model),
    )
    return with_effort(provider, level)


class SessionsView(HomeAssistantView):
    url = "/api/ai_workspace/sessions"
    name = "api:ai_workspace:sessions"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = _hass(request)
        store: Store = _runtime(hass)["store"]
        user_id = _user_id(request)
        query = str(request.query.get("q") or "").strip()[:200]
        sessions = await hass.async_add_executor_job(store.list_sessions, user_id, query)
        locks = _runtime(hass).get("locks") or {}

        def row(item: Session) -> dict:
            lock = locks.get(item.id)
            # A reply still running in the background: the page looks again until it is done.
            return {**_session_dict(item), "pending": bool(lock is not None and lock.locked())}

        return self.json([row(item) for item in sessions])

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = _hass(request)
        body = await _json_body(request)
        session = await _create_chat(
            hass,
            request,
            str(body.get("provider") or body.get("agent") or ""),
            str(body.get("model") or ""),
            str(body.get("effort") or ""),
        )
        return self.json(_session_dict(session), status_code=201)


async def _create_chat(
    hass: HomeAssistant, request: web.Request, provider: str, model: str, effort: str = ""
) -> Session:
    """A new empty chat of this user with that agent (or the default one), model and effort."""
    data = _runtime(hass)
    providers = data.get("providers") or {}
    admin = _is_admin(request)
    known_assist = _assist_ids(hass, admin)
    provider = provider or _default_agent(hass, data)
    if provider not in providers and provider not in known_assist:
        provider = next((item.info.id for item in providers.values() if item.info.available), "")
    if not provider:
        provider = next(iter(providers), "")
    if not provider and known_assist:
        provider = next(iter(list_assist_agents(hass)), {}).get("id", "")
    provider = provider or "api"
    store: Store = data["store"]
    user_id = _user_id(request)
    session_id = None
    chosen = providers.get(provider)
    if _is_runtime_provider(chosen):
        session_id = await _create_runtime_session(
            hass, user_id, provider=str(getattr(chosen, "kind", "") or "cursor")
        )
    session = await hass.async_add_executor_job(
        store.create_session, user_id, provider, session_id
    )
    model = await _offered_model(hass, data, provider, model)
    if model:
        session = await hass.async_add_executor_job(store.set_choice, user_id, session.id, provider, model) or session
    from .effort import normalize

    if normalize(effort):
        session = await hass.async_add_executor_job(store.set_effort, user_id, session.id, normalize(effort)) or session
    await _prune_user_chats(hass, store, user_id, request)
    return session


class SessionView(HomeAssistantView):
    url = "/api/ai_workspace/sessions/{session_id}"
    name = "api:ai_workspace:session"
    requires_auth = True

    async def get(self, request: web.Request, session_id: str) -> web.Response:
        hass: HomeAssistant = _hass(request)
        store: Store = _runtime(hass)["store"]
        user_id = _user_id(request)

        limit, before = _messages_page_query(request)

        def load():
            session = store.get_session(user_id, session_id)
            if session is None:
                return None
            if limit is None:
                messages = store.list_messages(session.id)
                has_older = False
                cursor = None
            else:
                messages, has_older = store.list_messages_page(session.id, limit=limit, before=before)
                cursor = messages[0].id if messages and has_older else None
            return (
                session,
                messages,
                has_older,
                cursor,
                store.has_session_activity(session.id),
                open_cards(store, session.id),
            )

        payload = await hass.async_add_executor_job(load)
        if payload is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        session, messages, has_older, cursor, has_activity, approvals = payload
        if not _is_admin(request):
            # Change History and approval cards are for administrators (a read-only chat has neither).
            has_activity, approvals = False, []
        pending = False
        lock = _runtime(hass).get("locks", {}).get(session.id)
        if lock is not None:
            pending = lock.locked()
        body = {
            **_session_dict(session),
            "pending": pending,
            "has_activity": has_activity,
            "messages": [_message_dict(item) for item in messages],
            # Questions from MCP tools still waiting for this user's click.
            "approvals": approvals,
        }
        if limit is not None:
            body["messages_has_more"] = has_older
            body["messages_before"] = cursor
        return self.json(body)

    async def patch(self, request: web.Request, session_id: str) -> web.Response:
        hass: HomeAssistant = _hass(request)
        store: Store = _runtime(hass)["store"]
        body = await _json_body(request)
        title = str(body.get("title") or "").strip()
        pinned = body.get("pinned")
        session = await hass.async_add_executor_job(store.get_session, _user_id(request), session_id)
        if session is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        user_id = _user_id(request)
        if pinned is not None:
            session = await hass.async_add_executor_job(
                store.set_pinned, user_id, session_id, bool(pinned)
            )
            if not bool(pinned):
                await _prune_user_chats(hass, store, user_id, request)
                session = await hass.async_add_executor_job(store.get_session, user_id, session_id) or session
        if title:
            session = await hass.async_add_executor_job(store.rename_session, user_id, session_id, title)
        read = body.get("read")
        if read is not None and read is not False:
            # The chat was open and visible: its replies are read, on every device of this user.
            upto = None if read is True else read
            session = await hass.async_add_executor_job(store.mark_read, user_id, session_id, upto) or session
        agent = str(body.get("provider") or body.get("agent") or "").strip()
        if agent or "model" in body:
            data = _runtime(hass)
            if agent and not _known_agent(hass, data, agent, _is_admin(request)):
                raise web.HTTPBadRequest(text="Unknown agent.")
            agent = agent or session.provider
            # A model belongs to its agent: switching agents falls back to that agent's own model.
            model = await _offered_model(hass, data, agent, str(body.get("model") or "")) if "model" in body else ""
            if agent == session.provider and "model" not in body:
                model = session.model
            session = await hass.async_add_executor_job(store.set_choice, user_id, session_id, agent, model) or session
        if "effort" in body:
            from .effort import normalize

            # "" or "default": Standard, the agent's own effort.
            level = normalize(body.get("effort"))
            session = await hass.async_add_executor_job(store.set_effort, user_id, session_id, level) or session
        return self.json(_session_dict(session))

    async def delete(self, request: web.Request, session_id: str) -> web.Response:
        hass: HomeAssistant = _hass(request)
        data = _runtime(hass)
        store: Store = data["store"]
        deleted = await hass.async_add_executor_job(store.delete_session, _user_id(request), session_id)
        if not deleted:
            raise web.HTTPNotFound(text=CHAT_GONE)
        book = data.get("fallback_book")
        if book is not None:
            book.drop_chat(session_id)
        forget_steers(hass, session_id)
        base = str((data.get("runtime_url") or "")).rstrip("/")
        if base:
            try:
                http: ClientSession = async_get_clientsession(hass)
                await http.delete(
                    f"{base}/api/sessions/{session_id}",
                    headers=_runtime_headers(request),
                    timeout=ClientTimeout(total=5),
                )
            except Exception:
                logger.debug("runtime session delete skipped", exc_info=True)
        return web.Response(status=204)


def _release_lock(data: dict[str, Any], session_id: str, lock: asyncio.Lock) -> None:
    if lock.locked():
        lock.release()
    locks = data.get("locks") or {}
    if locks.get(session_id) is lock:
        locks.pop(session_id, None)


def chat_job_name(session_id: str) -> str:
    return f"ai_workspace_chat_{session_id}"


async def cancel_chat_job(data: dict[str, Any], session_id: str) -> bool:
    """Stop the in-flight turn so the next message can use the chat lock."""
    name = chat_job_name(session_id)
    jobs = [job for job in list(data.get("chat_jobs") or set()) if job.get_name() == name and not job.done()]
    if not jobs:
        return False
    # Asked for in this chat: the stored reply says "stopped", not "Home Assistant restarted".
    stopped = data.setdefault("stopped_chats", set())
    stopped.add(session_id)
    for job in jobs:
        job.cancel()
    try:
        await asyncio.gather(*jobs, return_exceptions=True)
    finally:
        stopped.discard(session_id)
    return True


def _is_admin(request: web.Request) -> bool:
    return bool(getattr(request.get("hass_user"), "is_admin", False))


def _admin_only(request: web.Request, what: str) -> str:
    """The signed-in administrator's id. 401 without a user, 403 for everyone else."""
    _signed_in(request)
    if not _is_admin(request):
        raise web.HTTPForbidden(text=f"{what} is for administrators.")
    return _user_id(request)


async def _json_body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise web.HTTPBadRequest(text="Invalid JSON.") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="Invalid JSON.")
    return body


# --- Agent fallback (fallback.py) ------------------------------------------------------------


async def _pause_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _agent_name(provider: Any) -> str:
    info = getattr(provider, "info", None)
    return str(getattr(info, "title", "") or getattr(info, "label", "") or "Agent")


async def _move_chat(hass: HomeAssistant, store: Store, user_id: str, session: Session, agent_id: str) -> None:
    """The chat goes on with another agent; it remembers that agent like a pick in the agent menu."""
    await hass.async_add_executor_job(store.set_provider, user_id, session.id, agent_id)
    if session.agent_id:
        # The old agent's id means nothing to the new one; the transcript carries the chat over.
        await hass.async_add_executor_job(store.set_agent_id, session.id, "")
        session.agent_id = None
    if getattr(session, "model", ""):
        # A model picked for the old agent is not one of the new agent's models.
        await hass.async_add_executor_job(store.set_choice, user_id, session.id, agent_id, "")
        session.model = ""
    session.provider = agent_id


def _fallback_event(phase: str, message: str, provider: Any = None, **extra: Any) -> dict:
    event = {"type": "fallback", "phase": phase, "message": message}
    if provider is not None:
        event["to"] = provider.info.id
        event["to_label"] = _agent_name(provider)
    event.update({key: value for key, value in extra.items() if value not in (None, "")})
    return event


async def _fallback_turn_start(
    hass: HomeAssistant,
    data: dict[str, Any],
    store: Store,
    user_id: str,
    session: Session,
    provider: Any,
    needs: set[str],
    language: str,
) -> tuple[Any, list[dict]]:
    """Before a turn: go back up the list when allowed, or skip an agent that is known to wait."""
    import time

    from .fallback import ChatFallback, next_agent, promotion_target
    from .fallback_ha import async_load_book, async_probe, available_of, caps_of, fallback_chain, fallback_return
    from .fallback_text import notice_text, switch_text

    book = await async_load_book(hass, data)
    chain = fallback_chain(data)
    providers = data.get("providers") or {}
    caps = caps_of(data)
    state = book.chat(session.id)
    if state is not None and state.active != session.provider:
        # The user picked another agent in the menu: that choice stands.
        book.drop_chat(session.id)
        state = None
    notices: list[dict] = []
    target = await promotion_target(
        chain,
        state,
        mode=fallback_return(data),
        needs=needs,
        caps_of=caps,
        book=book,
        probe=lambda agent: async_probe(hass, data, agent),
    )
    now = time.time()
    if target and target in providers:
        await _move_chat(hass, store, user_id, session, target)
        provider = providers[target]
        book.set_chat(
            session.id,
            ChatFallback(
                active=target,
                preferred=chain[0],
                fell_back=target != chain[0],
                reason=state.reason if state else "",
                switched_at=now,
                promoted_at=now,
            ),
        )
        notices.append(_fallback_event("promoted", notice_text(language, "promoted", next_agent=_agent_name(provider)), provider))
        return provider, notices
    current = session.provider
    if current in chain and book.blocked(current):
        health = book.health[current]
        nxt = next_agent(chain, tried=[current], needs=needs, caps_of=caps, book=book, available=available_of(data))
        if nxt and nxt in providers:
            old = provider
            reset = _format_plan_reset(hass, int(health.until)) if health.reset_known else ""
            await _move_chat(hass, store, user_id, session, nxt)
            provider = providers[nxt]
            book.set_chat(
                session.id,
                ChatFallback(
                    active=nxt,
                    preferred=chain[0],
                    fell_back=True,
                    reason=health.kind,
                    switched_at=now,
                    promoted_at=state.promoted_at if state else 0.0,
                ),
            )
            notices.append(
                _fallback_event(
                    "switch",
                    switch_text(language, health.kind, _agent_name(old), _agent_name(provider), reset),
                    provider,
                    reason=health.kind,
                    reset_at=int(health.until) if health.reset_known else None,
                    **{"from": current},
                )
            )
    return provider, notices


async def _fallback_events(
    hass: HomeAssistant,
    data: dict[str, Any],
    store: Store,
    user_id: str,
    session: Session,
    provider: Any,
    run_agent,
    transcript_for,
    *,
    outbound: str,
    prior: str,
    needs: set[str],
    language: str,
    active: list,
    keepalive=None,
) -> AsyncIterator[dict]:
    """The turn on ``provider``; on a provider failure the next agent of the list takes over.

    A journal of this turn's tool calls goes to the next agent, so it does not repeat side effects.
    With nobody left the turn pauses and goes on by itself once an agent is back, at most
    MAX_RESUME_ATTEMPTS times per kind of failure; then it ends with the real cause.
    A Runtime session lost mid-stream is first retried once on a fresh session (chat history).
    An invalid API key or sign-in is not "temporarily unavailable": that agent is skipped for the turn.
    "X continues" is only said once X really produced something.
    """
    import time

    from .fallback import (
        CAP_WORKSPACE,
        DETAIL_SESSION,
        KIND_AUTH,
        MAX_RESUME_ATTEMPTS,
        RESUME_BACKOFF_SECONDS,
        ChatFallback,
        Failure,
        TurnJournal,
        capable,
        classify_exception,
        classify_failure,
        handoff_prompt,
        next_agent,
        wait_for_agent,
    )
    from .fallback_ha import async_load_book, async_probe, available_of, caps_of, fallback_chain, known_reset
    from .fallback_text import agent_notice, notice_text, reason_text, stopped_text, switch_text

    book = await async_load_book(hass, data)
    chain = fallback_chain(data)
    providers = data.get("providers") or {}
    caps = caps_of(data)
    journal = TurnJournal()
    tried: list[str] = []
    shown: list[str] = []
    skipped: set[str] = set()
    session_retried: set[str] = set()
    resumes: dict[str, int] = {}
    causes: dict[str, str] = {}
    pending: dict | None = None
    prov = provider
    text, earlier = outbound, prior
    quiet = {"error", "usage", "plan_usage", "plan_notice", "status", "fallback"}

    def stop(count: int) -> dict:
        return {"type": "error", "message": stopped_text(language, list(causes.values()), count), "fallback_stopped": True}

    while True:
        agent_id = prov.info.id
        name = _agent_name(prov)
        failure: Failure | None = None
        had_error = False
        produced = False
        try:
            async for event in run_agent(prov, text, earlier):
                kind = event.get("type")
                if failure is not None:
                    # Read the failed agent's stream to its end (the Runtime frees the chat then);
                    # only what was billed still counts.
                    if kind in {"usage", "plan_usage", "plan_notice"}:
                        yield event
                    continue
                if kind == "error":
                    found = classify_failure(event)
                    if found is not None:
                        failure = found
                        logger.info(
                            "fallback session=%s agent=%s failed (%s%s): %s",
                            session.id,
                            agent_id,
                            found.kind,
                            f"/{found.detail}" if found.detail else "",
                            redact(str(event.get("message") or "")[:200], []),
                        )
                        continue
                    had_error = True
                elif kind == "tool":
                    journal.note(event, name)
                elif kind == "text":
                    shown.append(str(event.get("delta") or ""))
                if not produced and kind not in quiet:
                    produced = True
                    if pending is not None:
                        # Only now does this agent really go on.
                        yield pending
                        pending = None
                yield event
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            found = classify_exception(exc)
            if found is None:
                raise
            logger.info("fallback session=%s agent=%s raised (%s): %s", session.id, agent_id, found.kind, type(exc).__name__)
            failure = found
        if failure is None:
            if not had_error:
                book.mark_ok(agent_id)
            if pending is not None:
                yield pending
            return
        failure = known_reset(hass, prov, failure)
        reset = _format_plan_reset(hass, failure.reset_at) if failure.reset_at else ""
        causes[agent_id] = f"{name}: {reason_text(language, failure.kind, failure.detail, reset)}"
        if pending is not None and not produced:
            # The agent announced to go on failed before its first event.
            yield _fallback_event(
                "failed",
                agent_notice(language, "failed_takeover", name, failure.kind, failure.detail, reset),
                reason=failure.kind,
                **{"from": agent_id},
            )
        pending = None
        if failure.detail == DETAIL_SESSION and agent_id not in session_retried and _is_runtime_provider(prov):
            # The Runtime (or its session) went away mid-stream: once, a fresh session on the Runtime
            # that answers now, carried over from the chat history. No loop.
            session_retried.add(agent_id)
            yield _fallback_event(
                "reconnect",
                agent_notice(language, "reconnect", name, failure.kind, failure.detail),
                reason=failure.kind,
                **{"from": agent_id},
            )
            if session.agent_id:
                await hass.async_add_executor_job(store.set_agent_id, session.id, "")
                session.agent_id = None
            text = handoff_prompt(
                split_cross_note(outbound)[0], journal, failed_agent=name, reason=failure.kind, partial="".join(shown)
            )
            earlier = await transcript_for(prov, False)
            continue
        book.mark_failed(agent_id, failure)
        tried.append(agent_id)
        if failure.kind == KIND_AUTH:
            # A wrong key or an expired sign-in does not heal by waiting.
            skipped.add(agent_id)
        wants = set(needs)
        if journal.needs_workspace():
            wants.add(CAP_WORKSPACE)
        live_chain = [agent for agent in chain if agent not in skipped]
        nxt = next_agent(
            live_chain, tried=tried, needs=wants, caps_of=caps, book=book, available=available_of(data)
        )
        if nxt is not None and nxt in providers:
            yield _fallback_event(
                "switching",
                agent_notice(
                    language, "skipped" if failure.kind == KIND_AUTH else "failed_takeover", name,
                    failure.kind, failure.detail, reset,
                ) if failure.kind == KIND_AUTH else switch_text(language, failure.kind, name, "", reset, failure.detail),
                providers[nxt],
                reason=failure.kind,
                reset_at=failure.reset_at,
                **{"from": agent_id},
            )
            pending = _fallback_event(
                "switch",
                switch_text(language, failure.kind, name, _agent_name(providers[nxt]), reset, failure.detail),
                providers[nxt],
                reason=failure.kind,
                reset_at=failure.reset_at,
                **{"from": agent_id},
            )
        else:
            if not capable(chain, wants, caps):
                yield {"type": "error", "message": notice_text(language, "none")}
                return
            pool = capable(live_chain, wants, caps)
            if not pool:
                # Everybody left has a key or sign-in problem: waiting does not help.
                yield stop(1)
                return
            count = resumes.get(failure.kind, 0)
            if count >= MAX_RESUME_ATTEMPTS:
                logger.info("fallback session=%s gave up after %s resumes (%s)", session.id, count, failure.kind)
                yield stop(count)
                return
            wake_at = min(book.until(agent) for agent in pool)
            extra = RESUME_BACKOFF_SECONDS[min(count, len(RESUME_BACKOFF_SECONDS) - 1)]
            wake_at = max(wake_at, time.time() + extra) if extra else wake_at
            paused = notice_text(language, "paused", reset=_format_plan_reset(hass, int(wake_at)))
            yield _fallback_event("paused", paused, reason=failure.kind, reset_at=int(wake_at), **{"from": agent_id})
            logger.info("fallback session=%s paused until %s (resume %s)", session.id, int(wake_at), count + 1)

            async def nap(seconds: float) -> None:
                # Sleep in slices with a status line, so the open chat and proxies keep the stream.
                left = float(seconds)
                while left > 0:
                    step = min(left, 60.0)
                    await _pause_sleep(step)
                    left -= step
                    if keepalive is not None and left > 0:
                        await keepalive({"type": "status", "text": paused})

            if extra:
                # Each further resume of this turn waits longer, whatever a health check says.
                await nap(extra)
            nxt = await wait_for_agent(
                live_chain,
                needs=wants,
                caps_of=caps,
                book=book,
                probe=lambda agent: async_probe(hass, data, agent),
                sleep=nap,
            )
            providers = data.get("providers") or {}
            if nxt is None or nxt not in providers:
                yield {"type": "error", "message": notice_text(language, "gave_up")}
                return
            resumes[failure.kind] = count + 1
            tried = [agent for agent in tried if agent != nxt]
            pending = _fallback_event(
                "resumed", notice_text(language, "resumed", next_agent=_agent_name(providers[nxt])), providers[nxt]
            )
        await _move_chat(hass, store, user_id, session, nxt)
        state = book.chat(session.id)
        book.set_chat(
            session.id,
            ChatFallback(
                active=nxt,
                preferred=chain[0],
                fell_back=nxt != chain[0],
                reason=failure.kind,
                switched_at=time.time(),
                promoted_at=state.promoted_at if state else 0.0,
            ),
        )
        prov = providers[nxt]
        active[0] = prov
        # The excerpt went with the first agent's message; the handoff carries none (no stale context).
        text = handoff_prompt(
            split_cross_note(outbound)[0], journal, failed_agent=name, reason=failure.kind, partial="".join(shown)
        )
        earlier = await transcript_for(prov, False) if _is_runtime_provider(prov) else ""


class ChatView(HomeAssistantView):
    url = "/api/ai_workspace/sessions/{session_id}/chat"
    name = "api:ai_workspace:chat"
    requires_auth = True

    async def post(self, request: web.Request, session_id: str) -> web.StreamResponse:
        hass: HomeAssistant = _hass(request)
        data = _runtime(hass)
        settings = data["settings"]
        store: Store = data["store"]
        user_id = _user_id(request)
        admin = _is_admin(request)
        session = await hass.async_add_executor_job(store.get_session, user_id, session_id)
        if session is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        body = await _json_body(request)
        images = parse_client_images(body.get("images"))
        files = parse_client_files(body.get("files"))
        message = caption_for(
            str(body.get("message") or ""), len(images), len(files), str(body.get("language") or "")
        )
        if not message:
            raise web.HTTPBadRequest(text="Message is empty.")
        lock: asyncio.Lock = data["locks"].setdefault(session.id, asyncio.Lock())
        if lock.locked():
            raise web.HTTPConflict(text="This chat is already waiting on the agent.")
        await lock.acquire()
        steer_id = str(body.get("steer_id") or "").strip()
        claimed = None
        if steer_id:
            # A steer message the last reply could not take: sent once, by whichever page is first.
            box = steer_box(hass, session.id)
            claimed = box.claim(steer_id) if box is not None else None
            if claimed is None:
                _release_lock(data, session.id, lock)
                raise web.HTTPGone(text="This message was already sent.")
            tidy_box(hass, session.id)
        try:
            task = await self._start(request, hass, data, settings, store, user_id, admin, session, body, images, files, message, lock)
        except BaseException:
            if claimed is not None:
                steer_box(hass, session.id, create=True).put_back(claimed)
            _release_lock(data, session.id, lock)
            raise
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        return task.result()

    async def _start(
        self,
        request: web.Request | None,
        hass: HomeAssistant,
        data: dict[str, Any],
        settings,
        store: Store,
        user_id: str,
        admin: bool,
        session: Session,
        body: dict,
        images: list[dict],
        files: list[dict],
        message: str,
        lock: asyncio.Lock,
    ) -> asyncio.Task:
        requested = str(body.get("agent") or body.get("provider") or session.provider)
        providers = data.get("providers") or {}
        # A user who is not an administrator chats read-only (house_read.py). Home Assistant's own
        # conversation agents act on their own (they switch devices), so such a chat never uses them.
        read_only = not admin
        known_assist = _assist_ids(hass, admin)
        model = session.model
        if requested and (requested in providers or requested in known_assist) and requested != session.provider:
            await hass.async_add_executor_job(store.set_provider, user_id, session.id, requested)
            if session.agent_id:
                # The old agent's id means nothing to the new one; the transcript carries the chat over.
                await hass.async_add_executor_job(store.set_agent_id, session.id, "")
                session.agent_id = None
            session.provider = requested
            model = ""
        switcher = bool(getattr(settings, "model_switcher", False))
        if switcher and "model" in body:
            model = await _offered_model(hass, data, session.provider, str(body.get("model") or ""))
        if model != session.model:
            await hass.async_add_executor_job(store.set_choice, user_id, session.id, session.provider, model)
            session.model = model
        if "effort" in body and bool(getattr(settings, "effort_switcher", True)):
            from .effort import normalize

            level = normalize(body.get("effort"))
            if level != str(getattr(session, "effort", "") or ""):
                await hass.async_add_executor_job(store.set_effort, user_id, session.id, level)
                session.effort = level
        chat_effort = _chat_effort(data, session)
        assist = session.provider in known_assist
        if not assist and any(
            getattr(item, "kind", "") in _RUNTIME_PROVIDER_KINDS and not item.info.available
            for item in providers.values()
        ):
            await async_bind_runtime(hass, data, force=True)
            providers = data.get("providers") or {}
        provider = None if assist else (providers.get(session.provider) or _send_provider(data, session))
        chain = [] if assist else _fallback_chain_of(data)
        fallback_notices: list[dict] = []
        turn_needs: set[str] = set()
        if chain and provider is not None:
            from .fallback import CAP_WORKSPACE
            from .fallback_ha import base_needs

            turn_needs = base_needs()
            if body.get("workspace") or body.get("needs_workspace"):
                # A job that must run in a workspace or shell: chat-only cloud agents are skipped.
                turn_needs.add(CAP_WORKSPACE)
            provider, fallback_notices = await _fallback_turn_start(
                hass, data, store, user_id, session, provider, turn_needs, str(body.get("language") or "")
            )
        if switcher and provider is not None and provider is providers.get(session.provider):
            provider = _with_model(provider, session.model)
        token_mode = provider_token_mode(provider)
        extras = token_mode_allows_extras(token_mode)
        # An automatic notice (job_followup.py) has no page: Home Assistant's own address.
        notice = body.get("notice") if request is None and isinstance(body.get("notice"), dict) else None
        if request is not None:
            origin = _frontend_origin(request, body)
        else:
            # A chat continued in the background (new_chat.py) keeps the address of the page that started it.
            origin = str(
                body.get("server_origin") or hass.config.external_url or hass.config.internal_url or ""
            ).rstrip("/")
        page_note = format_ui_page(parse_ui_page(body.get("page")))
        # Turns without a page (job notices, "In background", continued chats) and queued steer
        # messages are AI Workspace's own: never an excerpt from another chat, not even for a chat
        # name in the notice text, and none carried over from an earlier turn.
        system_turn = request is None or notice is not None or bool(str(body.get("steer_id") or "").strip())
        cross = bool(getattr(settings, "cross_chat", False))
        note, note_chats = "", []
        if not system_turn:
            # In every token mode: the save modes only get a smaller excerpt.
            note, note_chats = await hass.async_add_executor_job(
                other_chat_context, store, user_id, session.id, message, cross, cross_chat_budget(token_mode)
            )
        user_events = image_events(images) + file_events(files)
        if notice is not None:
            # Drawn as a small system chip, never as the user's bubble.
            user_events.append(notice)
        if note:
            # Kept with the message, so a resumed, restarted or switched agent gets it again.
            user_events.append(cross_chat_event(note, note_chats))
        source_line = ""
        source_id = str(getattr(session, "source_id", "") or "")
        continued_from = str(body.get("continued_from") or "") if request is None else ""
        if notice is None and continued_from and continued_from != session.id:
            # A topic continued in this existing chat ("Continue in <chat>", new_chat.py).
            from .new_chat import existing_note, source_event

            source_title = await hass.async_add_executor_job(store.session_title, continued_from)
            owner = await hass.async_add_executor_job(store.session_owner, continued_from)
            if source_title and owner == user_id:
                user_events.append(source_event(continued_from, source_title))
                source_line = existing_note(continued_from, source_title)
        elif notice is None and source_id:
            # The first message of a chat continued from another one ("Continue in a new chat").
            from .new_chat import source_event, source_note

            if await hass.async_add_executor_job(store.count_user_messages, session.id) == 0:
                source_title = await hass.async_add_executor_job(store.session_title, source_id)
                user_events.append(source_event(source_id, source_title))
                source_line = source_note(source_id, source_title)
        events_json = json.dumps(user_events, ensure_ascii=False)
        sent = await hass.async_add_executor_job(store.add_message, session.id, "user", message, events_json)
        first_title = (
            None
            if notice is not None
            else await hass.async_add_executor_job(store.rename_if_default, session.id, title_from_prompt(message))
        )
        count = await hass.async_add_executor_job(lambda: len(store.list_messages(session.id)))
        first_turn_title = bool(extras and count <= 1 and needs_title_summary(message))
        suggest = getattr(provider, "suggest_title", None) if first_turn_title else None
        outbound = attach_files_to_message(message, files) if token_mode_allows_files(token_mode) else message
        if page_note and extras:
            outbound = f"{page_note}\n\n{outbound}"
        language = str(body.get("language") or "").strip()
        if note:
            # Last, after the message: clipping in the save modes cuts the message, never the excerpt.
            outbound = f"{outbound}\n\n{note}"
        if source_line:
            outbound = f"{outbound}\n\n{source_line}"
        async def transcript_for(prov, excerpt: bool = True) -> str:
            """The earlier chat for an agent that keeps no history of its own (Runtime, Assist).

            ``excerpt=False``: a Fallback handoff, without an excerpt from an earlier turn.
            """
            rows = await hass.async_add_executor_job(store.list_messages, session.id)
            text = handoff_note(
                rows,
                session.title,
                mode=provider_token_mode(prov),
                model=str(getattr(session, "model", "") or getattr(prov, "model", "") or ""),
                manual_window=int(getattr(settings, "context_window", 0) or 0),
                zone=house_zone(hass),
                excerpt=excerpt and not system_turn,
            )
            if _is_runtime_provider(prov):
                logger.info(
                    "runtime handoff session=%s prior=%s chars=%s kind=%s",
                    session.id,
                    max(0, len(rows) - 1),
                    len(text),
                    getattr(prov, "kind", ""),
                )
                if len(rows) > 1 and not text:
                    logger.warning("runtime handoff empty despite stored turns session=%s", session.id)
            return text

        handoff = ""
        if assist or _is_runtime_provider(provider):
            handoff = await transcript_for(provider)
        if request is not None:
            access_token = _bearer(request)
            runtime_headers = _runtime_headers(request)
        else:
            from .conversation import _login_token

            access_token = await _login_token(hass, user_id) or ""
            runtime_headers = None

        def on_agent_id(agent_id: str) -> None:
            if session.agent_id != agent_id:
                hass.async_add_executor_job(store.set_agent_id, session.id, agent_id)
            session.agent_id = agent_id

        async def run_agent(prov, text: str, prior: str):
            """One agent's part of the turn: ``text`` is the message, ``prior`` the earlier chat."""
            # The chat's effort, also for a fallback agent (moved to a level that agent's model takes).
            prov = _effort_provider(hass, data, prov, chat_effort)
            if _is_runtime_provider(prov):
                async for event in _runtime_chat(
                    hass,
                    user_id,
                    session,
                    text,
                    origin,
                    images,
                    files,
                    language,
                    runtime_headers,
                    model=str(getattr(prov, "model", "") or ""),
                    effort=str(getattr(prov, "effort", "") or ""),
                    api_key=str(getattr(prov, "api_key", "") or ""),
                    access_token=access_token,
                    handoff=prior,
                    question=message,
                    admin=admin,
                    agent=_agent_label(prov),
                    allow_internet=bool(getattr(prov, "allow_internet", False)),
                    token_mode=provider_token_mode(prov),
                    runtime_provider=str(getattr(prov, "kind", "") or "cursor"),
                    title=first_turn_title and prov is provider,
                    **({"read_only": True} if read_only else {}),
                ):
                    yield event
                return
            if prov is None:
                yield {"type": "error", "message": "Add an agent under AI Workspace in Devices & services."}
                return
            async for event in prov.send(
                session,
                text,
                on_agent_id,
                access_token=access_token,
                frontend_origin=origin,
                images=images,
                language=language,
                tools=bool(images) or bool(files) or wants_house_tools(message) or mentions_chat(message),
                admin=admin,
                force_tools=not images and not files and wants_house_tools(message),
                **(await _activity_kwargs(hass, prov, user_id, session.id, access_token)),
                **({"read_only": True} if read_only else {}),
            ):
                yield event

        # The agent answering right now; a fallback moves it down the list during the turn.
        active = [provider]

        async def events():
            for notice in fallback_notices:
                yield notice
            if chain and not assist and provider is not None:
                async for event in _fallback_events(
                    hass,
                    data,
                    store,
                    user_id,
                    session,
                    provider,
                    run_agent,
                    transcript_for,
                    outbound=outbound,
                    prior=handoff,
                    needs=turn_needs,
                    language=language,
                    active=active,
                    keepalive=send,
                ):
                    yield event
                return
            if assist:
                async for event in async_assist_events(
                    hass,
                    user_id,
                    session.provider,
                    session.id,
                    attach_files_to_message(message, files),
                    language,
                    "\n\n".join(part for part in (page_note, note) if part),
                ):
                    yield event
                return
            async for event in run_agent(provider, outbound, handoff):
                yield event

        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )
        client_gone = request is None
        live = start_turn(hass, session.id)

        async def write_direct(event: dict) -> None:
            nonlocal client_gone
            if client_gone:
                return
            try:
                if request.transport is None or request.transport.is_closing():
                    client_gone = True
                    return
                await response.write(_sse(str(event["type"]), event))
            except Exception:
                client_gone = True

        async def send(event: dict) -> None:
            # A reloaded page follows the reply from here, also after this connection is gone.
            live.publish(event)
            await write_direct(event)

        # Approval cards come from Runtime callbacks, not from the reply: they reach this page too.
        live.direct = write_direct

        user = await hass.auth.async_get_user(user_id)
        user_name = str(getattr(user, "name", "") or "") if user else user_id
        agent_label = _agent_label(provider) if provider else "Agent"

        async def produce() -> web.StreamResponse:
            nonlocal client_gone
            parts: list[str] = []
            tools: list[dict] = []
            error: str | None = None
            # The Runtime was not reached: the message was never sent, so it is not kept.
            unsent = False
            final: str | None = None
            from .logical_commit import begin_logical_commit, flush_logical_commit

            if bool(getattr(settings, "change_history", True)):
                begin_logical_commit(
                    hass,
                    user_id,
                    user_name,
                    agent_label,
                    session.id,
                    session.title or "",
                )
                try:
                    from .activity_ha import attach_turn_watch

                    await attach_turn_watch(hass, user_id, session.id)
                except Exception:
                    logger.debug("change history turn watch skipped", exc_info=True)
            after_tool = False
            after_pause = False
            # The turn's one fallback status line (latest state), stored with the reply.
            fallback_line: dict | None = None
            # Ids of this turn's worker job tool calls (an end event may only say "tool").
            job_calls: set[str] = set()
            # Tool names by call id, for end events that come without one (tool_names.py).
            tool_names: dict[str, str] = {}
            # Messages sent while this turn runs (steer.py); the agent code marks when it can take them.
            tap = SteerTap(hass, session.id, live)
            tap_token = set_tap(tap)
            # A message the engine takes splits the reply right here (stored with it, see steer.py).
            live.steer_at = lambda: reply_position(parts, tools)

            async def release_steers() -> None:
                """What this turn did not take becomes the chat's next message (before "done")."""
                tap.off()
                box = steer_box(hass, session.id)
                if box is None:
                    return
                for item in box.release():
                    await _tell_turn(live, steer_event(item, STEER_QUEUED))

            try:
                if request is not None:
                    try:
                        await response.prepare(request)
                    except Exception:
                        client_gone = True
                if notice is not None:
                    # Pages that follow this chat show the chip before the reply.
                    await send(notice)
                if first_title:
                    # The chat just got its first title: the open header shows it now, not "New chat".
                    await send({"type": "title", "title": first_title})
                try:
                    async for event in events():
                        kind = event.get("type")
                        if kind == "text":
                            delta = str(event.get("delta") or "")
                            if after_tool and delta:
                                after_tool = False
                                after_pause = False
                                delta = text_after_tools(parts, delta)
                                event = {**event, "delta": delta}
                            elif after_pause and delta:
                                after_pause = False
                                delta = text_after_pause(parts, delta)
                                event = {**event, "delta": delta}
                            parts.append(delta)
                        elif kind == "status":
                            after_pause = True
                        elif kind == "result":
                            final = str(event.get("text") or "")
                            continue
                        elif kind == "done":
                            final = final or str(event.get("answer") or "")
                            continue
                        elif kind == "tool":
                            after_tool = True
                            # The real tool name on end events too (Claude SDK results only say "tool").
                            event = name_tool_event(event, tool_names)
                            seen_jobs = _jobs_seen_in(hass, session.id, event, job_calls)
                            if "detail" in event or "jobs" in event:
                                # Arguments and results are for the fallback journal, not the page.
                                event = {key: value for key, value in event.items() if key not in ("detail", "jobs")}
                            tools.append(
                                {
                                    "name": event.get("name"),
                                    "phase": event.get("phase"),
                                    "text": event.get("text"),
                                    **({"id": event["id"]} if event.get("id") else {}),
                                    **({"target": event["target"]} if event.get("target") else {}),
                                    **({"note": event["note"]} if event.get("note") else {}),
                                    **({"failed": True} if event.get("failed") is True else {}),
                                    # Job states the agent saw here: no notice for them (job_followup.py).
                                    **({"jobs": seen_jobs} if seen_jobs else {}),
                                }
                            )
                        elif kind == "fallback":
                            fallback_line = {
                                "type": "fallback",
                                "phase": str(event.get("phase") or ""),
                                "message": str(event.get("message") or ""),
                            }
                        elif kind == "plan_notice":
                            await _ingest_runtime_plan_event(hass, event)
                        elif kind == "plan_usage":
                            # Stored for the Usage page; nothing to show in the chat.
                            await _ingest_runtime_plan_event(hass, event)
                            continue
                        elif kind == "error":
                            event = _localized_runtime_error(hass, event, language)
                            error = public_error(event.get("message"))
                            unsent = bool(event.get("connection")) and not parts and not tools
                            event = {**event, "message": error}
                        elif kind == "usage" and event.get("worker"):
                            # A worker job's own usage: its engine, not this chat agent, once per job.
                            worker = await record_worker_usage(
                                hass,
                                store=store,
                                user_id=user_id,
                                session_id=session.id,
                                event=event,
                                origin="chat",
                            )
                            if worker is None or read_only:
                                continue
                            event = worker
                        elif kind == "usage":
                            billed = finalize_usage(
                                event,
                                model=str(event.get("model") or getattr(active[0], "model", "") or ""),
                                run_id=str(event.get("run_id") or ""),
                            )
                            if billed is None:
                                continue
                            event = await record_usage_turn(
                                hass,
                                store=store,
                                user_id=user_id,
                                session_id=session.id,
                                provider=active[0],
                                usage=billed,
                                origin="chat",
                            )
                            if read_only:
                                # Recorded for the administrator's Usage page; costs are not shown here.
                                continue
                        elif kind == "steer":
                            # Taken by the agent at a tool boundary: now part of the chat.
                            item = _SteerRow(str(event.get("id") or ""), str(event.get("text") or ""))
                            await _store_steer(hass, store, session.id, item, reply_position(parts, tools))
                        elif kind == "title":
                            label = accept_generated_title(message, str(event.get("title") or ""))
                            applied = None
                            if label:
                                applied = await hass.async_add_executor_job(
                                    store.apply_generated_title, user_id, session.id, message, label
                                )
                            if not applied:
                                continue
                            event = {"type": "title", "title": applied}
                        await send(event)
                except asyncio.CancelledError:
                    try:
                        await asyncio.shield(_record_unbilled(hass, store, user_id, session.id, active[0]))
                    except Exception:
                        logger.debug("stopped turn usage not stored", exc_info=True)
                    answer = merge_reply_text("".join(parts), final)
                    if answer or tools:
                        # Marked, so the chat says the reply was cut off instead of looking finished.
                        # Why: stopped in the chat, or the turn went down with Home Assistant / the integration.
                        reason = "stopped" if session.id in (data.get("stopped_chats") or ()) else "restart"
                        cut = [
                            *tools,
                            *([fallback_line] if fallback_line else []),
                            {"type": "interrupted", "reason": reason},
                        ]
                        try:
                            await asyncio.shield(_store_reply(hass, store, session.id, answer, cut))
                        except Exception:
                            logger.debug("stopped turn not stored", exc_info=True)
                    raise
                except Exception as exc:
                    logger.exception("chat failed session=%s", session.id)
                    await _record_unbilled(hass, store, user_id, session.id, active[0])
                    error = public_error(redact(str(exc), [settings.cursor_api_key, settings.api_key, settings.mcp_token]))
                    await send({"type": "error", "message": error})
                await release_steers()
                answer = merge_reply_text("".join(parts), final)
                if error and not answer:
                    answer = error
                stored_events = list(tools)
                if fallback_line:
                    stored_events.append(fallback_line)
                if error:
                    stored_events.append({"type": "error", "message": error})
                if unsent:
                    await hass.async_add_executor_job(store.delete_message, sent.id)
                else:
                    # A "continue in a new chat" suggestion of this turn goes under the reply (new_chat.py).
                    for event in await _store_reply(hass, store, session.id, answer, stored_events):
                        await send(event)
                if error is None:
                    await send({"type": "done", "answer": answer})
            finally:
                try:
                    # Stopped or failed: nothing pending is lost, it waits as the next message.
                    await release_steers()
                except Exception:
                    logger.debug("steer release failed session=%s", session.id, exc_info=True)
                reset_tap(tap_token)
                end_turn(hass, session.id, live)
                if bool(getattr(settings, "change_history", True)):
                    await flush_logical_commit(hass, store, user_id, session.id)
                _release_lock(data, session.id, lock)
            if not unsent:
                # Nobody looks at this chat: a push to the user's companion app (push_notify.py).
                from .push_notify import notice_text, notify_event, preview, reply_kind

                await notify_event(
                    hass,
                    session.id,
                    reply_kind(notice),
                    preview(answer) or notice_text(notice),
                    user_id,
                )
            if error is None and callable(suggest):
                try:
                    raw = await asyncio.wait_for(suggest(message, ""), timeout=12)
                except Exception:
                    logger.debug("title generation failed", exc_info=True)
                    raw = None
                title = accept_generated_title(message, raw or "")
                if title:
                    applied = await hass.async_add_executor_job(
                        store.apply_generated_title, user_id, session.id, message, title
                    )
                    if applied:
                        await send({"type": "title", "title": applied})
            return response

        jobs: set[asyncio.Task] = data.setdefault("chat_jobs", set())
        task = asyncio.create_task(produce(), name=chat_job_name(session.id))
        jobs.add(task)
        task.add_done_callback(jobs.discard)
        return task


def _jobs_seen_in(hass: HomeAssistant, session_id: str, event: dict, job_calls: set[str]) -> list[str]:
    """Marks of the job states a worker tool result showed the chat's agent (job_followup.py).

    A start event of a job tool remembers its call id; its end event (detail: the shortened
    result, or "jobs" from an agent in Home Assistant) is read. Never fails the turn.
    """
    from .job_followup import followups, is_job_tool, marks_in_result

    try:
        call_id = str(event.get("id") or "")
        if event.get("phase") == "start":
            if call_id and is_job_tool(event.get("name")):
                job_calls.add(call_id)
            return []
        marks = event.get("jobs")
        if isinstance(marks, list):
            # An agent in Home Assistant read them from the full result (api_provider.py).
            marks = [str(mark) for mark in marks if mark][:20]
        elif is_job_tool(event.get("name")) or (call_id and call_id in job_calls):
            marks = marks_in_result(event.get("detail")) if event.get("detail") else []
        else:
            return []
        if marks:
            followups(hass).agent_saw(session_id, marks)
        return marks
    except Exception:  # noqa: BLE001 - only a notice more, never a broken turn
        logger.debug("job states of a tool result not read", exc_info=True)
        return []


async def _store_reply(hass: HomeAssistant, store: Store, session_id: str, answer: str, events: list) -> list[dict]:
    """Store the turn's reply with the new-chat suggestions its agent made; returns their events."""
    from .new_chat import event_of, existing_of

    rows = await hass.async_add_executor_job(store.take_new_chat_suggestions, session_id)
    shown = []
    for row in rows:
        existing = await hass.async_add_executor_job(existing_of, store, row) if row.get("existing_id") else None
        shown.append(event_of(row, existing))
    reply = await hass.async_add_executor_job(
        store.add_message, session_id, "assistant", answer, json.dumps([*events, *shown], ensure_ascii=False)
    )
    for row in rows:
        await hass.async_add_executor_job(
            functools.partial(store.update_new_chat_suggestion, str(row["id"]), message_id=reply.id)
        )
    return shown


async def start_notice_turn(hass: HomeAssistant, session_id: str, message: str, notice: dict) -> bool | None:
    """Start a turn in a chat with an automatic notice (job_followup.py), without a page.

    True: the turn runs (pages follow it via /live). False: the chat is busy or AI Workspace is
    not ready; try again later. None: the chat no longer exists.
    """
    data = hass.data.get(DOMAIN)
    if not data or "store" not in data or "settings" not in data:
        return False
    store: Store = data["store"]
    user_id = await hass.async_add_executor_job(store.session_owner, session_id)
    if not user_id:
        return None
    session = await hass.async_add_executor_job(store.get_session, user_id, session_id)
    if session is None:
        return None
    lock: asyncio.Lock = data.setdefault("locks", {}).setdefault(session.id, asyncio.Lock())
    if lock.locked() or live_turn(hass, session.id) is not None:
        return False
    await lock.acquire()
    user = await hass.auth.async_get_user(user_id)
    if user is None or not user.is_active:
        _release_lock(data, session.id, lock)
        return None
    body = {"language": str(hass.config.language or ""), "notice": dict(notice)}
    try:
        await ChatView()._start(
            None, hass, data, data["settings"], store, user_id, bool(user.is_admin), session, body, [], [], message, lock
        )
    except BaseException:
        _release_lock(data, session.id, lock)
        raise
    logger.info("automatic turn started in chat %s (%s)", session.id, notice.get("type"))
    return True


async def start_continue_turn(
    hass: HomeAssistant,
    user_id: str,
    admin: bool,
    session: Session,
    message: str,
    language: str,
    origin: str,
    continued_from: str = "",
) -> bool:
    """Start the first turn of a continued chat on the server: it runs whether a page follows it or not.

    ``continued_from``: an existing chat gets the brief from that chat (its message shows "From: ...").
    """
    data = _runtime(hass)
    store: Store = data["store"]
    lock: asyncio.Lock = data.setdefault("locks", {}).setdefault(session.id, asyncio.Lock())
    if lock.locked() or live_turn(hass, session.id) is not None:
        return False
    await lock.acquire()
    body = {"language": language, "server_origin": origin}
    if continued_from:
        body["continued_from"] = continued_from
    try:
        await ChatView()._start(
            None, hass, data, data["settings"], store, user_id, admin, session, body, [], [], message, lock
        )
    except BaseException:
        _release_lock(data, session.id, lock)
        raise
    return True


class NewChatContinueView(HomeAssistantView):
    """Continue in a new chat (new_chat.py): a new chat with the same agent and model, the brief as its
    first message, linked both ways. Its first turn starts here, so it runs also when the page stays put.
    The new chat is titled like every new chat (from its first message, maybe a written title later);
    the agent's suggested title only names the topic in the page's confirm dialog (1.6.4b14).
    """

    url = "/api/ai_workspace/sessions/{session_id}/continue"
    name = "api:ai_workspace:chat_continue"
    requires_auth = True

    async def post(self, request: web.Request, session_id: str) -> web.Response:
        from .new_chat import STATUS_USED, clean_brief, link_reply, mark_suggestion

        hass: HomeAssistant = _hass(request)
        data = _runtime(hass)
        store: Store = data["store"]
        user_id = _user_id(request)
        source = await hass.async_add_executor_job(store.get_session, user_id, session_id)
        if source is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        body = await _json_body(request)
        brief = clean_brief(body.get("brief"))
        existing_id = str(body.get("existing_id") or "").strip()
        if not brief:
            raise web.HTTPBadRequest(text="The task is required.")
        row = None
        suggestion_id = str(body.get("suggestion_id") or "").strip()
        if suggestion_id:
            row = await hass.async_add_executor_job(store.get_new_chat_suggestion, suggestion_id)
            if row is None or row.get("session_id") != source.id:
                raise web.HTTPNotFound(text="Suggestion not found.")
        if existing_id:
            return await self._existing(request, hass, store, user_id, source, row, existing_id, brief, body)
        effort = str(getattr(source, "effort", "") or "")
        # The new chat goes on with the effort of the one it continues.
        session = await _create_chat(hass, request, source.provider, source.model, *((effort,) if effort else ()))
        await hass.async_add_executor_job(store.set_source, session.id, source.id)
        session.source_id = source.id
        started = False
        if body.get("start", True) is not False:
            started = await start_continue_turn(
                hass,
                user_id,
                _is_admin(request),
                session,
                brief,
                str(body.get("language") or ""),
                _frontend_origin(request, body),
            )
        # The first turn named the chat from the brief (a written title may follow later).
        session = await hass.async_add_executor_job(store.get_session, user_id, session.id) or session
        session.source_id = source.id
        if row is not None:
            await hass.async_add_executor_job(mark_suggestion, store, row, STATUS_USED, session.id, session.title)
        else:
            # The button in a reply's row: that reply shows "Continued in: ...".
            await hass.async_add_executor_job(
                link_reply,
                store,
                source.id,
                body.get("reply_id"),
                str(body.get("reply_text") or ""),
                session.id,
                session.title,
            )
        return self.json({**_session_dict(session), "pending": started, "started": started}, status_code=201)

    async def _existing(self, request, hass, store: Store, user_id: str, source: Session, row, existing_id, brief, body):
        """Continue in the existing chat the agent named: the brief goes there as the user's message."""
        from .new_chat import STATUS_USED, existing_chat, mark_suggestion

        target = await hass.async_add_executor_job(existing_chat, store, user_id, source.id, existing_id)
        if target is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        state = await deliver_to_chat(
            hass,
            user_id,
            _is_admin(request),
            target,
            brief,
            str(body.get("language") or ""),
            _frontend_origin(request, body),
            continued_from=source.id,
        )
        if row is not None:
            await hass.async_add_executor_job(
                functools.partial(mark_suggestion, store, row, STATUS_USED, target.id, target.title, existing=True)
            )
        logger.info("topic of %s continued in existing chat %s (%s)", source.id, target.id, state)
        started = state == "started"
        return self.json(
            {**_session_dict(target), "existing": True, "state": state, "pending": started, "started": started}
        )


# A message for an existing chat whose reply is still running waits at most this long on the server
# (a page that follows the chat sends it earlier). Then it stays queued for the next page.
DELIVER_WAIT_SECONDS = 3 * 3600.0
# After the chat's reply ended, pages that follow it get this long to send it themselves.
DELIVER_GRACE_SECONDS = 4.0
DELIVER_POLL_SECONDS = 1.0


def _chat_busy(hass: HomeAssistant, session_id: str) -> bool:
    data = hass.data.get(DOMAIN) or {}
    lock = (data.get("locks") or {}).get(session_id)
    return bool((lock is not None and lock.locked()) or live_turn(hass, session_id) is not None)


async def deliver_to_chat(
    hass: HomeAssistant,
    user_id: str,
    admin: bool,
    session: Session,
    text: str,
    language: str,
    origin: str,
    continued_from: str = "",
) -> str:
    """Send ``text`` as the user's message into an existing chat, like the composer would.

    Idle chat: its turn starts here ("started"). A reply runs: with "Messages while a reply runs" =
    steer the reply takes it ("pending" / "injected"); otherwise, or when it cannot, it is queued in
    the chat's steer box ("queued") – pages that follow the chat show it and send it after the reply,
    and a server task sends it when no page did.
    """
    data = _runtime(hass)
    store: Store = data["store"]
    if not _chat_busy(hass, session.id):
        if await start_continue_turn(hass, user_id, admin, session, text, language, origin, continued_from):
            return "started"
    settings = data.get("settings")
    if busy_mode_of(getattr(settings, "busy_input", "")) == BUSY_STEER:
        result = await steer_into(hass, store, session.id, text)
        state = str(result.get("state") or "")
        if state in (STEER_PENDING, "injected"):
            return state
        if state == STEER_QUEUED and result.get("id"):
            _wait_and_send(hass, user_id, admin, session.id, str(result["id"]), language, origin, continued_from)
            return STEER_QUEUED
    item = steer_box(hass, session.id, create=True).add(text, STEER_QUEUED)
    if item is None:
        # steer.MAX_ITEMS messages already wait there.
        raise web.HTTPConflict(text="This chat has too many waiting messages.")
    await _tell_turn(live_turn(hass, session.id), steer_event(item, STEER_QUEUED))
    _wait_and_send(hass, user_id, admin, session.id, item.id, language, origin, continued_from)
    return STEER_QUEUED


def _wait_and_send(hass, user_id, admin, session_id, item_id, language, origin, continued_from) -> None:
    coro = _send_when_free(hass, user_id, admin, session_id, item_id, language, origin, continued_from)
    name = f"ai_workspace_deliver_{session_id}"
    create = getattr(hass, "async_create_background_task", None)
    if callable(create):
        create(coro, name)
    else:
        task = asyncio.create_task(coro, name=name)
        waits: set = (hass.data.get(DOMAIN) or {}).setdefault("deliver_waits", set())
        waits.add(task)
        task.add_done_callback(waits.discard)


async def _send_when_free(
    hass, user_id, admin, session_id, item_id, language, origin, continued_from,
    *, wait: float = DELIVER_WAIT_SECONDS, grace: float = DELIVER_GRACE_SECONDS, poll: float = DELIVER_POLL_SECONDS,
) -> bool:
    """The queued message of a busy chat goes out once the chat is free, unless a page sent it first."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    free_since = None
    while loop.time() < deadline:
        await asyncio.sleep(poll)
        box = steer_box(hass, session_id)
        if box is None or not any(item.id == item_id and item.state == STEER_QUEUED for item in box.items):
            # A page sent it, or the user removed it.
            return False
        if _chat_busy(hass, session_id):
            free_since = None
            continue
        now = loop.time()
        if free_since is None:
            free_since = now
        if now - free_since < grace:
            continue
        data = hass.data.get(DOMAIN)
        if not data or "store" not in data:
            return False
        session = await hass.async_add_executor_job(data["store"].get_session, user_id, session_id)
        if session is None:
            return False
        item = box.claim(item_id)
        if item is None:
            return False
        tidy_box(hass, session_id)
        try:
            started = await start_continue_turn(
                hass, user_id, admin, session, item.text, language, origin, continued_from
            )
        except Exception:
            logger.warning("queued message for chat %s not sent", session_id, exc_info=True)
            started = False
        if started:
            return True
        steer_box(hass, session_id, create=True).put_back(item)
        free_since = None
    return False


class NewChatDismissView(HomeAssistantView):
    """The user closed a suggestion: no more suggestions in this chat (new_chat.py)."""

    url = "/api/ai_workspace/sessions/{session_id}/new_chat/{item_id}/dismiss"
    name = "api:ai_workspace:chat_new_chat_dismiss"
    requires_auth = True

    async def post(self, request: web.Request, session_id: str, item_id: str) -> web.Response:
        from .new_chat import STATUS_DISMISSED, mark_suggestion

        hass: HomeAssistant = _hass(request)
        store: Store = _runtime(hass)["store"]
        source = await hass.async_add_executor_job(store.get_session, _user_id(request), session_id)
        if source is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        row = await hass.async_add_executor_job(store.get_new_chat_suggestion, item_id)
        if row is None or row.get("session_id") != source.id:
            raise web.HTTPNotFound(text="Suggestion not found.")
        if row.get("status") != "used":
            await hass.async_add_executor_job(mark_suggestion, store, row, STATUS_DISMISSED)
        return web.Response(status=204)


class ChatLiveView(HomeAssistantView):
    """Follow a reply that is still running, for a page that was reloaded in the middle of it.

    Sends every event so far, then a "caught_up" event, then the rest as it happens.
    204 when nothing is running.
    """

    url = "/api/ai_workspace/sessions/{session_id}/live"
    name = "api:ai_workspace:chat_live"
    requires_auth = True
    _PING_SECONDS = 15

    async def get(self, request: web.Request, session_id: str) -> web.StreamResponse:
        hass: HomeAssistant = _hass(request)
        store: Store = _runtime(hass)["store"]
        session = await hass.async_add_executor_job(store.get_session, _user_id(request), session_id)
        if session is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        turn = live_turn(hass, session.id)
        if turn is None:
            return web.Response(status=204)
        so_far, queue = turn.follow()
        dismissed_of = getattr(store, "dismissed_approvals", None)
        dismissed = await hass.async_add_executor_job(dismissed_of, _user_id(request)) if callable(dismissed_of) else set()
        so_far = settled_replay(so_far, dismissed)
        response = web.StreamResponse(
            status=200,
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        try:
            await response.prepare(request)
            for event in so_far:
                await response.write(_sse(str(event.get("type")), event))
            await response.write(_sse("caught_up", {"type": "caught_up"}))
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=self._PING_SECONDS)
                except TimeoutError:
                    # Keeps proxies from closing a quiet connection during a long tool step.
                    await response.write(b": ping\n\n")
                    continue
                if event is None:
                    break
                await response.write(_sse(str(event.get("type")), event))
        except asyncio.CancelledError:
            raise
        except Exception:
            # Usually the page went away again.
            logger.debug("live follow ended session=%s", session.id, exc_info=True)
        finally:
            turn.unfollow(queue)
        return response


class _SteerRow:
    """A delivered steer message as the agent reported it (id and text)."""

    def __init__(self, item_id: str, text: str) -> None:
        self.id = item_id
        self.text = text


class ChatSteerView(HomeAssistantView):
    """A message sent while a reply runs, for that reply (setting "Messages while a reply runs").

    POST answers with the message's state: ``queue`` (this reply cannot take messages: the page
    queues it as before), ``pending`` (waits for the reply's next safe point), ``injected``
    (the engine has it) or ``queued`` (the reply could not take it: the chat's next message,
    kept here until a page sends it with ``steer_id``). GET lists what is not delivered yet.
    """

    url = "/api/ai_workspace/sessions/{session_id}/steer"
    name = "api:ai_workspace:chat_steer"
    requires_auth = True

    async def get(self, request: web.Request, session_id: str) -> web.Response:
        hass: HomeAssistant = _hass(request)
        store: Store = _runtime(hass)["store"]
        session = await hass.async_add_executor_job(store.get_session, _user_id(request), session_id)
        if session is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        box = steer_box(hass, session.id)
        turn = live_turn(hass, session.id)
        return self.json(
            {
                "items": box.listing() if box is not None else [],
                "steerable": bool(turn is not None and turn.steer_kind),
            }
        )

    async def post(self, request: web.Request, session_id: str) -> web.Response:
        hass: HomeAssistant = _hass(request)
        store: Store = _runtime(hass)["store"]
        session = await hass.async_add_executor_job(store.get_session, _user_id(request), session_id)
        if session is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        body = await _json_body(request)
        text = str(body.get("message") or "").strip()
        if not text:
            raise web.HTTPBadRequest(text="Message is empty.")
        return self.json(await steer_into(hass, store, session.id, text))


async def steer_into(hass: HomeAssistant, store: Store, session_id: str, text: str) -> dict[str, Any]:
    """Hand a message to the reply running in a chat (steer.py). ``{"state": "queue"}``: it cannot take it."""
    turn = live_turn(hass, session_id)
    kind = str(getattr(turn, "steer_kind", "") or "") if turn is not None else ""
    if not kind or len(text) > STEER_MAX_CHARS:
        return {"state": "queue"}
    box = steer_box(hass, session_id, create=True)
    if kind == KIND_BOUNDARY:
        item = box.add(text, STEER_PENDING)
        if item is None:
            return {"state": "queue"}
        await _tell_turn(turn, steer_event(item, STEER_PENDING))
        return {"state": STEER_PENDING, "id": item.id}
    forward = getattr(turn, "steer_forward", None)
    if not callable(forward):
        return {"state": "queue"}
    item = box.add(text, FORWARDING)
    if item is None:
        return {"state": "queue"}
    # Handed to the Runtime: the chip says so and offers no cancel (DELETE cannot take it back).
    await _tell_turn(turn, steer_event(item, FORWARDING))
    try:
        injected = bool(await forward(item.id, text))
    except Exception:
        logger.debug("steer forward failed session=%s", session_id, exc_info=True)
        injected = False
    box.settle(item.id, injected)
    # Everything the page got before this moment is above the message, the rest below it.
    at = _turn_position(live_turn(hass, session_id)) if injected else None
    if injected:
        tidy_box(hass, session_id)
        # The page splits the reply when this event arrives: told first, nothing in between.
        await _tell_turn(live_turn(hass, session_id), steer_event(item, "injected"))
        await _store_steer(hass, store, session_id, item, at)
        return {"state": "injected", "id": item.id}
    await _tell_turn(live_turn(hass, session_id), steer_event(item, STEER_QUEUED))
    return {"state": STEER_QUEUED, "id": item.id}


class ChatSteerItemView(HomeAssistantView):
    """Remove a steer message that was not delivered yet (its chip's cancel button)."""

    url = "/api/ai_workspace/sessions/{session_id}/steer/{steer_id}"
    name = "api:ai_workspace:chat_steer_item"
    requires_auth = True

    async def delete(self, request: web.Request, session_id: str, steer_id: str) -> web.Response:
        hass: HomeAssistant = _hass(request)
        store: Store = _runtime(hass)["store"]
        session = await hass.async_add_executor_job(store.get_session, _user_id(request), session_id)
        if session is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        box = steer_box(hass, session.id)
        dropped = box.drop(steer_id) if box is not None else None
        if dropped is not None:
            tidy_box(hass, session.id)
            await _tell_turn(live_turn(hass, session.id), steer_event(dropped, "dropped"))
        return self.json({"ok": dropped is not None})


class ChatStopView(HomeAssistantView):
    url = "/api/ai_workspace/sessions/{session_id}/stop"
    name = "api:ai_workspace:chat_stop"
    requires_auth = True

    async def post(self, request: web.Request, session_id: str) -> web.Response:
        hass: HomeAssistant = _hass(request)
        data = _runtime(hass)
        store: Store = data["store"]
        session = await hass.async_add_executor_job(store.get_session, _user_id(request), session_id)
        if session is None:
            raise web.HTTPNotFound(text=CHAT_GONE)
        stopped = await cancel_chat_job(data, session.id)
        return self.json({"ok": True, "stopped": stopped})


class SpeechView(HomeAssistantView):
    url = "/api/ai_workspace/stt"
    name = "api:ai_workspace:stt"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        _user_id(request)
        from .voice import async_transcribe, recording_engine

        settings = _runtime(_hass(request))["settings"]
        # The chosen HA engine, or (browser dictation) the fallback engine for browsers without it.
        engine = recording_engine(_hass(request), settings)
        if not engine:
            raise web.HTTPBadRequest(text="Speech-to-text is set to the browser and has no fallback engine.")
        audio = await request.read()
        if not audio:
            raise web.HTTPBadRequest(text="No audio.")
        language = str(request.headers.get("X-Speech-Language") or "")
        try:
            text = await async_transcribe(_hass(request), engine, audio, language)
        except Exception as exc:
            raise web.HTTPBadGateway(text=str(exc)[:300]) from exc
        return self.json({"text": text})


class SpeakView(HomeAssistantView):
    url = "/api/ai_workspace/tts"
    name = "api:ai_workspace:tts"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        _user_id(request)
        from .const import TTS_OFF
        from .voice import async_speak

        settings = _runtime(_hass(request))["settings"]
        engine = str(settings.tts_engine or "")
        if not engine or engine == TTS_OFF:
            raise web.HTTPBadRequest(text="Text-to-speech is off.")
        body = await _json_body(request)
        language = str(body.get("language") or "")
        from .usage_record import tts_usage_scope

        user_id = _user_id(request)
        session_id = str(body.get("session_id") or "").strip()[:80]
        if session_id:
            store = _runtime(_hass(request)).get("store")
            owned = await _hass(request).async_add_executor_job(store.get_session, user_id, session_id) if store else None
            if owned is None:
                # Never booked on another user's chat.
                session_id = ""
        try:
            with tts_usage_scope(
                user_id=user_id,
                session_id=session_id,
            ):
                data, mime = await async_speak(
                    _hass(request),
                    engine,
                    str(body.get("text") or ""),
                    language,
                    natural=bool(getattr(settings, "tts_natural", True)),
                )
        except Exception as exc:
            raise web.HTTPBadGateway(text=str(exc)[:300]) from exc
        if not data:
            raise web.HTTPBadGateway(text="Text-to-speech returned no audio.")
        return web.Response(body=data, content_type=mime or "audio/mpeg")


class HouseMapMcpView(HomeAssistantView):
    """Minimal MCP HTTP endpoint for the local config catalog search tool."""

    url = "/api/ai_workspace/house_map/mcp"
    name = "api:ai_workspace:house_map:mcp"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass = _hass(request)
        _user_id(request)
        if not _is_admin(request):
            raise web.HTTPForbidden(text="The config catalog is for administrators.")
        settings = _runtime(hass).get("settings")
        if not getattr(settings, "house_map", False):
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "Config catalog is off."}},
                status=404,
            )
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )
        if not isinstance(body, dict):
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}},
                status=400,
            )
        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        from .house_map import TOOL_NAME, HouseMapClient

        store: Store = _runtime(hass)["store"]
        client = HouseMapClient(hass, store)

        if method == "notifications/initialized" or method.startswith("notifications/"):
            return web.Response(status=202)

        if method == "initialize":
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-workspace-catalog", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": await client.list_tools()}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                payload = await client.call_tool(name or TOOL_NAME, arguments)
            except Exception as exc:
                return web.json_response(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)[:300]}},
                    status=200,
                )
            text = json.dumps(payload, ensure_ascii=False)
            result = {"content": [{"type": "text", "text": text}], "structuredContent": payload}
        elif method == "ping":
            result = {}
        else:
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                },
                status=200,
            )
        if req_id is None:
            return web.Response(status=202)
        return web.json_response({"jsonrpc": "2.0", "id": req_id, "result": result})


class CatalogMcpView(HouseMapMcpView):
    url = "/api/ai_workspace/catalog/mcp"
    name = "api:ai_workspace:catalog:mcp"


class NotesMcpView(HomeAssistantView):
    """Minimal MCP HTTP endpoint for remembered notes."""

    url = "/api/ai_workspace/notes/mcp"
    name = "api:ai_workspace:notes:mcp"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass = _hass(request)
        _user_id(request)
        if not _is_admin(request):
            raise web.HTTPForbidden(text="Remembered notes are for administrators.")
        settings = _runtime(hass).get("settings")
        if not getattr(settings, "notes", False):
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "Remembered notes are off."}},
                status=404,
            )
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )
        if not isinstance(body, dict):
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}},
                status=400,
            )
        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        from .notes import TOOL_NAME, NotesClient

        client = NotesClient(hass, admin=True)

        if method == "notifications/initialized" or method.startswith("notifications/"):
            return web.Response(status=202)

        if method == "initialize":
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-workspace-notes", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": await client.list_tools()}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                payload = await client.call_tool(name or TOOL_NAME, arguments)
            except Exception as exc:
                return web.json_response(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)[:300]}},
                    status=200,
                )
            text = json.dumps(payload, ensure_ascii=False)
            result = {"content": [{"type": "text", "text": text}], "structuredContent": payload}
        elif method == "ping":
            result = {}
        else:
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                },
                status=200,
            )
        if req_id is None:
            return web.Response(status=202)
        return web.json_response({"jsonrpc": "2.0", "id": req_id, "result": result})


class ChatsMcpView(HomeAssistantView):
    """Read-only list_chats / read_chat over MCP for agents on the Runtime. Only the caller's own chats."""

    url = "/api/ai_workspace/chats/mcp"
    name = "api:ai_workspace:chats:mcp"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass = _hass(request)
        user_id = _user_id(request)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )
        if not isinstance(body, dict):
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}},
                status=400,
            )
        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        from .chat_tools import READ_TOOL, ChatsClient

        store: Store = _runtime(hass)["store"]
        client = ChatsClient(hass, store, user_id, str(request.query.get("session") or ""), admin=_is_admin(request))
        if method.startswith("notifications/"):
            return web.Response(status=202)
        if method == "initialize":
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-workspace-chats", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": await client.list_tools()}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                payload = await client.call_tool(name or READ_TOOL, arguments)
            except Exception as exc:
                return web.json_response(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)[:300]}},
                    status=200,
                )
            text = payload.get("text") if isinstance(payload, dict) and payload.get("text") else None
            content = text or json.dumps(payload, ensure_ascii=False)
            result = {"content": [{"type": "text", "text": content}], "structuredContent": payload}
        elif method == "ping":
            result = {}
        else:
            return web.json_response(
                {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
                status=200,
            )
        if req_id is None:
            return web.Response(status=202)
        return web.json_response({"jsonrpc": "2.0", "id": req_id, "result": result})


class HouseReadMcpView(HomeAssistantView):
    """Home Assistant's read-only tools over MCP, for the Runtime agents of a non-admin chat.

    Runs with the caller's own login and context (house_read.py); a tool that does not only read is
    neither listed nor callable.
    """

    url = "/api/ai_workspace/house/mcp"
    name = "api:ai_workspace:house:mcp"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass = _hass(request)
        user_id = _user_id(request)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )
        if not isinstance(body, dict):
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}},
                status=400,
            )
        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        from .house_read import HouseReadClient

        client = HouseReadClient(hass, user_id)
        if method.startswith("notifications/"):
            return web.Response(status=202)
        if method == "initialize":
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-workspace-home-assistant-read", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": await client.list_tools()}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            result = await client.call_tool(name, arguments)
        elif method == "ping":
            result = {}
        else:
            return web.json_response(
                {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
                status=200,
            )
        if req_id is None:
            return web.Response(status=202)
        return web.json_response({"jsonrpc": "2.0", "id": req_id, "result": result})


async def _record_unbilled(hass: HomeAssistant, store: Store, user_id: str, session_id: str, provider: Any) -> None:
    """A stopped or failed turn still used tokens. Record the requests that finished."""
    take = getattr(provider, "take_unbilled", None)
    usage = take(session_id) if callable(take) else None
    if usage is None:
        return
    billed = estimate_cost(usage, model=usage.model or str(getattr(provider, "model", "") or ""))
    if billed.empty():
        return
    await record_usage_turn(
        hass, store=store, user_id=user_id, session_id=session_id, provider=provider, usage=billed, origin="chat"
    )


def _agent_label(provider: Any) -> str:
    info = getattr(provider, "info", None)
    return str(getattr(info, "label", "") or "Cursor")


async def _activity_kwargs(
    hass: HomeAssistant, provider: Any, user_id: str, session_id: str = "", access_token: str | None = None
) -> dict[str, Any]:
    from .api_provider import ApiProvider

    if not isinstance(provider, ApiProvider):
        return {}
    settings = _runtime(hass).get("settings")
    if not bool(getattr(settings, "change_history", True)):
        return {}
    from .activity_ha import track_tool

    user = await hass.auth.async_get_user(user_id)
    user_name = str(getattr(user, "name", "") or "") if user else ""
    store: Store = _runtime(hass)["store"]
    label = _agent_label(provider)
    auth = f"Bearer {access_token}" if str(access_token or "").strip() else ""

    async def on_tool(tool: str, args: dict, call) -> Any:
        return await track_tool(
            hass, store, user_id, user_name or user_id, label, tool, args, call, session_id, authorization=auth
        )

    return {"on_tool": on_tool}


def _runtime_caller(request: web.Request) -> Caller:
    """The user and chat a Runtime callback belongs to. Only a key Home Assistant issued counts."""
    found = callback_caller(_hass(request), request.headers.get("Authorization"))
    if found is None:
        raise web.HTTPUnauthorized()
    return found


def _activity_ttl_days(settings) -> int:
    return change_history_ttl_days(getattr(settings, "change_history_ttl_days", None) if settings else None)


def _activity_expired(row, settings) -> bool:
    return activity_restore_expired(getattr(row, "created_at", "") or "", days=_activity_ttl_days(settings))


def _activity_dict(
    row, chat: str = "", *, admin: bool = False, expired: bool = False
) -> dict:
    undone = bool(row.undone_at)
    can_rollback, ask = activity_restore_flags(
        snapshot=bool(row.can_rollback),
        undone=undone,
        admin=admin,
        expired=expired,
    )
    return {
        "id": row.id,
        "created_at": row.created_at,
        "user_id": row.user_id,
        "user_name": row.user_name,
        "agent": row.agent,
        "chat": chat or row.chat,
        "session_id": row.session_id or "",
        "summary": row.summary,
        "tool": row.tool,
        "can_rollback": can_rollback,
        "undone_at": row.undone_at or "",
        "ask_restore": ask,
        # Offered when Rollback fails, instead of a second button on every row.
        "agent_undo": bool(admin and not undone and not expired),
        "logical_commit": bool(getattr(row, "logical_commit", False)),
        "change_count": int(getattr(row, "change_count", 0) or 0),
        "restore_kind": getattr(row, "restore_kind", "") or "",
        "restore_id": getattr(row, "restore_id", "") or "",
        "restore_label": getattr(row, "restore_label", "") or "",
        "restore_targets": list(getattr(row, "restore_targets", None) or []),
    }


class ActivityView(HomeAssistantView):
    url = "/api/ai_workspace/activity"
    name = "api:ai_workspace:activity"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass = _hass(request)
        store: Store = _runtime(hass)["store"]
        user_id = _admin_only(request, "Change History")
        admin = True
        rows = await hass.async_add_executor_job(lambda: store.list_activity(user_id, admin=admin))
        titles = await hass.async_add_executor_job(store.session_titles, [row.session_id for row in rows])
        settings = _runtime(hass).get("settings")
        return self.json(
            [
                _activity_dict(
                    row,
                    titles.get(row.session_id) or "",
                    admin=admin,
                    expired=_activity_expired(row, settings),
                )
                for row in rows
            ]
        )


class ActivityRollbackView(HomeAssistantView):
    url = "/api/ai_workspace/activity/{activity_id}/rollback"
    name = "api:ai_workspace:activity:rollback"
    requires_auth = True

    async def post(self, request: web.Request, activity_id: str) -> web.Response:
        from .activity_ha import ActivityError, rollback

        hass = _hass(request)
        store: Store = _runtime(hass)["store"]
        try:
            row_id = int(activity_id)
        except (TypeError, ValueError):
            raise web.HTTPNotFound() from None
        # Rollback writes Home Assistant configuration, so it is for administrators only,
        # also for helpers, dashboards and entity settings that do not go through the config API.
        if not _is_admin(request):
            raise web.HTTPForbidden(text="Only an administrator can roll back changes.")
        row = await hass.async_add_executor_job(store.get_activity, row_id)
        if row is None:
            raise web.HTTPNotFound()
        settings = _runtime(hass).get("settings")
        if not ACTIVITY_ROLLBACK or not row.can_rollback or _activity_expired(row, settings):
            logger.warning("Change History rollback refused: no restorable snapshot for %s", row_id)
            raise web.HTTPBadRequest(text="This change cannot be rolled back.")
        raw = await hass.async_add_executor_job(store.activity_document, row_id)
        try:
            document = json.loads(raw)
        except json.JSONDecodeError:
            document = None
        if not isinstance(document, dict):
            logger.warning("Change History rollback refused: missing document for %s", row_id)
            raise web.HTTPBadRequest(text="This change cannot be rolled back.")
        try:
            await rollback(hass, document, request.headers.get("Authorization", ""))
        except ActivityError as exc:
            logger.warning("Change History rollback failed: %s", exc)
            raise web.HTTPBadRequest(text=str(exc)) from exc
        updated = await hass.async_add_executor_job(store.mark_activity_undone, row_id)
        shown = updated or row
        live = await hass.async_add_executor_job(store.session_title, shown.session_id)
        return self.json(_activity_dict(shown, live))


class McpProxyView(HomeAssistantView):
    """Last MCP proxy result. GET is admin-only; POST is the Runtime note."""

    url = "/api/ai_workspace/mcp_proxy"
    name = "api:ai_workspace:mcp_proxy"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        if not _signed_in(request) or not _is_admin(request):
            raise web.HTTPUnauthorized()
        return self.json(last_mcp_result(_hass(request)) or {})

    async def post(self, request: web.Request) -> web.Response:
        _runtime_caller(request)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="Invalid JSON.") from None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="Invalid JSON.")
        return self.json(
            note_mcp_result(
                _hass(request),
                tool=str(body.get("tool") or ""),
                kind=str(body.get("kind") or ""),
                agent=str(body.get("agent") or ""),
            )
        )


class ActivityPrepareView(HomeAssistantView):
    """Runtime callback. Snapshots a config document before Cursor forwards a tool."""

    url = "/api/ai_workspace/activity/prepare"
    name = "api:ai_workspace:activity:prepare"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        from .activity_ha import prepare

        who = _runtime_caller(request)
        hass = _hass(request)
        settings = _runtime(hass).get("settings")
        if not bool(getattr(settings, "change_history", True)):
            return self.json({"token": None})
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="Invalid JSON.") from None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="Invalid JSON.")
        # From the key, never from the body.
        user_id = who.user_id
        user = await hass.auth.async_get_user(user_id)
        user_name = str(getattr(user, "name", "") or "") if user else ""
        arguments = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
        token = await prepare(
            hass,
            user_id,
            user_name or user_id,
            who.agent,
            str(body.get("tool") or ""),
            arguments,
            who.session_id,
            authorization=f"Bearer {who.access_token}" if who.access_token else "",
        )
        return self.json({"token": token})


class ActivityCommitView(HomeAssistantView):
    url = "/api/ai_workspace/activity/commit"
    name = "api:ai_workspace:activity:commit"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        from .activity_ha import commit

        who = _runtime_caller(request)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="Invalid JSON.") from None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="Invalid JSON.")
        hass = _hass(request)
        store: Store = _runtime(hass)["store"]
        await commit(hass, store, str(body.get("token") or ""), ok=bool(body.get("ok")), user_id=who.user_id)
        return self.json({"ok": True})


class UsageView(HomeAssistantView):
    url = "/api/ai_workspace/usage"
    name = "api:ai_workspace:usage"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        # Usage and costs of every user: administrators only (the page hides the button for others).
        _admin_only(request, "Usage")
        owner = ""
        hass = _hass(request)
        store: Store = _runtime(hass)["store"]
        session_id = str(request.query.get("session_id") or "").strip()
        range_key = str(request.query.get("range") or "month").strip()
        agent_id = str(request.query.get("agent_id") or "").strip()
        model = str(request.query.get("model") or "").strip()
        since = str(request.query.get("since") or "").strip()
        until = str(request.query.get("until") or "").strip()
        from .plan_quota_store import async_refresh_runtime_plan_quota

        await async_refresh_runtime_plan_quota(hass)
        payload = await hass.async_add_executor_job(
            lambda: dashboard_payload(
                hass,
                store,
                session_id=session_id,
                range_key=range_key,
                agent_id=agent_id,
                model=model,
                since=since,
                until=until,
                user_id=owner,
            )
        )
        return self.json(payload)


def register_views(hass: HomeAssistant) -> None:
    hass.http.register_view(HealthView)
    hass.http.register_view(UiView)
    hass.http.register_view(UsageView)
    hass.http.register_view(ProvidersView)
    hass.http.register_view(ModelsView)
    hass.http.register_view(SpeechView)
    hass.http.register_view(SpeakView)
    hass.http.register_view(SessionsView)
    hass.http.register_view(SessionView)
    hass.http.register_view(ChatView)
    hass.http.register_view(ChatStopView)
    hass.http.register_view(ChatSteerView)
    hass.http.register_view(ChatSteerItemView)
    hass.http.register_view(ChatLiveView)
    hass.http.register_view(NewChatContinueView)
    hass.http.register_view(NewChatDismissView)
    hass.http.register_view(HouseMapMcpView)
    hass.http.register_view(CatalogMcpView)
    hass.http.register_view(NotesMcpView)
    hass.http.register_view(ChatsMcpView)
    hass.http.register_view(HouseReadMcpView)
    hass.http.register_view(ActivityView)
    hass.http.register_view(ActivityRollbackView)
    hass.http.register_view(McpProxyView)
    hass.http.register_view(ActivityPrepareView)
    hass.http.register_view(ActivityCommitView)
    register_approval_views(hass)
    from .tasks_http import register_task_views

    register_task_views(hass)

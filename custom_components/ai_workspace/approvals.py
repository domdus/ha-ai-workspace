"""Questions to the user from MCP tools, shown in the chat as cards: Allow / Deny.

Sources:

- MCP elicitation (``elicitation/create``) through the AI Workspace Runtime: a server asks the
  user while a tool call is open. The Runtime's MCP proxy keeps the request away from the agent
  and sends it here.
- agent-worker jobs that wait for an approval (status ``input_required``) with no open request.
  The Runtime sees them in job results; the answer goes to the worker's ``/jobs/<id>/approve``.
- MCP elicitation of cloud agents (OpenAI, Claude API, Gemini, Ollama, ...), whose MCP client is
  this integration's own (mcp_client.py): ``ask`` opens the card and waits here for the click.

Cards are stored per chat, so a closed panel or the companion app shows them again. Only a click
by the chat's own user answers one; the agent cannot, and chat text never does. The Runtime only
takes an answer with the card's key, which it gave to Home Assistant alone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from typing import Any

from aiohttp import ClientTimeout, web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .callback_keys import caller as callback_caller
from .const import DOMAIN
from .elicitation_form import ACTIONS, card_of, check_answer, clean_review, readonly_reason_of
from .live_turn import live_turn

logger = logging.getLogger(__name__)

EVENT_TYPE = "approval"
BUS_EVENT = f"{DOMAIN}_approval"
KINDS = ("elicitation", "worker")
# Runtime close reasons -> stored status.
_CLOSED = {
    "accept": "accept",
    "decline": "decline",
    "cancel": "cancel",
    "timeout": "timeout",
    "ended": "ended",
    "resolved": "resolved",
}
_MAX_SECONDS = 24 * 3600
_WORKER_KEYS = ("job_id", "tool", "host", "hostname", "user", "command", "workspace", "digest", "requested_at")
# How long the pending list waits for the agent_jobs poll it started (a new approval shows at once).
_POLL_WAIT = 4.0
# Answer key of a card that a cloud agent's call waits for here, not in the Runtime.
LOCAL_KEY = "local:"
# Answer key of a card for a worker job found by polling agent_jobs (pending_approvals.py).
PENDING_KEY = "mcp:"
_LOCAL = f"{DOMAIN}_local_elicitations"
_URL_CHARS = 2000


def _data(hass: HomeAssistant) -> dict[str, Any]:
    return hass.data[DOMAIN]


def _short(value: Any, limit: int) -> str:
    return str(value if value is not None else "").strip()[:limit]


def card_from_runtime(body: dict[str, Any]) -> dict[str, Any] | None:
    """The card to store for a Runtime "open" callback, or None when it is not one."""
    kind = str(body.get("kind") or "").strip()
    item_id = _short(body.get("id"), 40)
    if kind not in KINDS or not item_id or not str(body.get("key") or "").strip():
        return None
    if kind == "elicitation":
        card = card_of({"message": body.get("message"), "requestedSchema": body.get("schema")})
        worker: dict[str, str] = {}
    else:
        raw = body.get("worker") if isinstance(body.get("worker"), dict) else {}
        worker = {key: _short(raw.get(key), 4000 if key == "command" else 255) for key in _WORKER_KEYS}
        if not worker["host"] or not worker["job_id"]:
            return None
        card = card_of({"message": body.get("message")})
        card["fields"], card["schema"], card["confirmation"], card["approval_field"] = [], {}, True, ""
        # The script from stdin etc., which the Runtime read from the worker's job API.
        review = clean_review(body.get("review"))
        card.pop("review", None)
        if review is not None:
            card["review"] = review
    # agent-worker 0.7.9+: why the call needs an approval (Runtime 1.6.5b9+ passes it on).
    reason = readonly_reason_of(body.get("readonly_reason"))
    card.pop("readonly_reason", None)
    if reason:
        card["readonly_reason"] = reason
    card["server"] = _short(body.get("server") or "MCP", 120)
    if worker:
        card["worker"] = worker
    try:
        timeout = int(float(body.get("timeout") or 0))
    except (TypeError, ValueError):
        timeout = 0
    card["timeout"] = max(0, min(timeout, _MAX_SECONDS))
    return card


def public(row: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """A stored card for the chat page: never the answer key."""
    try:
        card = json.loads(row.get("card") or "{}")
    except json.JSONDecodeError:
        card = {}
    stamp = time.time() if now is None else now
    expires = float(row.get("expires_at") or 0)
    return {
        **(card if isinstance(card, dict) else {}),
        "id": row["id"],
        "kind": row.get("kind") or "elicitation",
        "session_id": row.get("session_id") or "",
        "status": row.get("status") or "pending",
        "created_at": row.get("created_at") or "",
        "expires_at": expires,
        "expires_in": max(0, int(expires - stamp)) if expires else 0,
    }


def open_cards(store, session_id: str, now: float | None = None) -> list[dict[str, Any]]:
    """Open cards of one chat; overdue ones are marked timed out first. Executor job."""
    stamp = time.time() if now is None else now
    out: list[dict[str, Any]] = []
    for row in store.list_approvals(session_id):
        expires = float(row.get("expires_at") or 0)
        if expires and expires <= stamp:
            store.close_approval(row["id"], "timeout")
            continue
        out.append(public(row, stamp))
    return out


def publish(hass: HomeAssistant, session_id: str, card: dict[str, Any]) -> None:
    """Show a new or closed card on every page that follows this chat's running reply."""
    event = {"type": EVENT_TYPE, "approval": card}
    turn = live_turn(hass, session_id)
    if turn is None:
        return
    turn.publish(event)
    direct = getattr(turn, "direct", None)
    if callable(direct):
        hass.async_create_task(direct(event))


def _hass(request: web.Request) -> HomeAssistant:
    try:
        from homeassistant.components.http import KEY_HASS
    except ImportError:  # pragma: no cover - older Home Assistant
        KEY_HASS = "hass"
    app = request.app
    return app[KEY_HASS] if KEY_HASS in app else app["hass"]


def _caller(request: web.Request):
    hass = _hass(request)
    found = callback_caller(hass, request.headers.get("Authorization"))
    if found is None:
        raise web.HTTPUnauthorized()
    return hass, found


async def _body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise web.HTTPBadRequest(text="Invalid JSON.") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="Invalid JSON.")
    return body


def _agent_saw(hass: HomeAssistant, session_id: str, card: dict[str, Any]) -> None:
    """No "waits for approval" notice for an approval the chat's agent asked in its turn."""
    from .job_followup import approval_marks, followups

    try:
        marks = approval_marks(card)
        if marks:
            followups(hass).agent_saw(session_id, marks)
    except Exception:  # noqa: BLE001 - only a notice more, never a lost card
        logger.debug("approval mark not recorded", exc_info=True)


async def _announce(hass: HomeAssistant, store, item_id: str, user_id: str, session_id: str) -> dict[str, Any]:
    """Show a newly stored card in the chat and tell automations (event ai_workspace_approval)."""
    row = await hass.async_add_executor_job(store.get_approval, item_id)
    shown = public(row)
    publish(hass, session_id, shown)
    hass.bus.async_fire(
        BUS_EVENT,
        {
            "id": item_id,
            "user_id": user_id,
            "session_id": session_id,
            "kind": shown["kind"],
            "server": shown.get("server") or "",
            "message": str(shown.get("message") or "")[:300],
        },
    )
    logger.info("approval card %s (%s) for chat %s", item_id, shown["kind"], session_id)
    if session_id:
        # Nobody looks at this chat: a push to the user's companion app (push_notify.py).
        from .push_notify import KIND_APPROVAL, approval_text, notify_event

        language = str(getattr(getattr(hass, "config", None), "language", "") or "en")
        await notify_event(hass, session_id, KIND_APPROVAL, approval_text(shown, language), user_id)
    return shown


def link_of(value: Any) -> str:
    """An http(s) link of a URL-mode elicitation, or "" for anything else."""
    url = str(value or "").strip()
    if len(url) > _URL_CHARS or any(ch.isspace() for ch in url):
        return ""
    return url if url.lower().startswith(("https://", "http://")) else ""


def local_card(params: Any, server: str, timeout: int) -> dict[str, Any] | None:
    """The card for an elicitation/create of a cloud agent's call; None when it cannot be shown."""
    params = params if isinstance(params, dict) else {}
    if str(params.get("mode") or "form") == "url":
        url = link_of(params.get("url"))
        if not url:
            return None
        card = card_of({"message": params.get("message")})
        # Allow means: the user agrees to open the link (MCP 2025-11-25 URL mode).
        card.update({"fields": [], "schema": {}, "confirmation": True, "approval_field": "", "mode": "url", "url": url})
    else:
        card = card_of(params)
    card["server"] = _short(server or "MCP", 120)
    card["timeout"] = max(0, min(int(timeout), _MAX_SECONDS))
    return card


async def ask(
    hass: HomeAssistant,
    *,
    session_id: str,
    user_id: str,
    server: str,
    params: dict[str, Any],
    timeout: int,
) -> dict[str, Any]:
    """Ask the chat's user an elicitation of a cloud agent's MCP call; the result for the server.

    Waits for the click on the card. No answer within timeout: cancel. The call is stopped
    meanwhile: the card closes as ended and the cancellation goes on to the MCP client.
    """
    store = _data(hass).get("store")
    if store is None or not session_id or not user_id:
        return {"action": "cancel"}
    seconds = max(1, min(int(timeout or 600), _MAX_SECONDS))
    card = local_card(params, server, seconds)
    if card is None:
        logger.warning("MCP elicitation from %s refused: not a form and no http(s) link", server)
        return {"action": "decline"}
    item_id = f"c{secrets.token_hex(10)}"
    waiting: dict[str, asyncio.Future] = hass.data.setdefault(_LOCAL, {})
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    waiting[item_id] = future
    status = "cancel"
    try:
        await hass.async_add_executor_job(
            store.save_approval,
            item_id,
            session_id,
            user_id,
            "elicitation",
            json.dumps(card, ensure_ascii=False),
            f"{LOCAL_KEY}{secrets.token_hex(16)}",
            time.time() + seconds,
        )
        # A cloud agent's own MCP call asks: its agent waits on this very approval.
        _agent_saw(hass, session_id, card)
        await _announce(hass, store, item_id, user_id, session_id)
        try:
            result = await asyncio.wait_for(future, seconds)
        except TimeoutError:
            status = "timeout"
            logger.info("approval %s: no answer within %s s", item_id, seconds)
            return {"action": "cancel"}
        except asyncio.CancelledError:
            status = "ended"
            raise
        status = ""
        return result
    finally:
        waiting.pop(item_id, None)
        if status and await hass.async_add_executor_job(store.close_approval, item_id, status):
            publish(hass, session_id, {"id": item_id, "status": status, "session_id": session_id})


def answer_local(hass: HomeAssistant, item_id: str, card: dict[str, Any], result: dict[str, Any]) -> str:
    """Hand a click to the call that waits for it: "answered", or "gone" when none waits any more."""
    future = hass.data.get(_LOCAL, {}).get(item_id)
    if future is None or future.done():
        return "gone"
    answer = {"action": result["action"]}
    if result["action"] == "accept" and card.get("mode") != "url":
        answer["content"] = dict(result.get("content") or {})
    future.set_result(answer)
    return "answered"


class ApprovalCallbackView(HomeAssistantView):
    """Runtime callback: a card opens (a server asks the user) or closes (answered, timed out)."""

    url = "/api/ai_workspace/approval"
    name = "api:ai_workspace:approval"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        hass, who = _caller(request)
        body = await _body(request)
        store = _data(hass)["store"]
        event = str(body.get("event") or "")
        item_id = _short(body.get("id"), 40)
        if event == "open":
            card = card_from_runtime(body)
            if card is None:
                raise web.HTTPBadRequest(text="Not a card.")
            try:
                left = float(body.get("expires_in") or card.get("timeout") or 0)
            except (TypeError, ValueError):
                left = 0
            expires = time.time() + max(1.0, min(left or 600.0, float(_MAX_SECONDS)))
            # The chat and user come from the key Home Assistant issued, never from the body.
            fresh = await hass.async_add_executor_job(
                store.save_approval,
                item_id,
                who.session_id,
                who.user_id,
                str(body.get("kind")),
                json.dumps(card, ensure_ascii=False),
                str(body.get("key")),
                expires,
            )
            if fresh:
                if live_turn(hass, who.session_id) is not None:
                    # Asked inside the chat's running turn: its agent waits on this very approval.
                    _agent_saw(hass, who.session_id, card)
                await _announce(hass, store, item_id, who.user_id, who.session_id)
                # A card for the same approval found by polling agent_jobs: one card only.
                await _close_twins(hass, store, card, item_id, "merged")
            return self.json({"ok": True, "new": fresh})
        if event == "close":
            row = await hass.async_add_executor_job(store.get_approval, item_id)
            if row is None or row.get("session_id") != who.session_id or row.get("user_id") != who.user_id:
                return self.json({"ok": False})
            status = _CLOSED.get(str(body.get("reason") or ""), "cancel")
            if await hass.async_add_executor_job(store.close_approval, item_id, status):
                publish(hass, who.session_id, {"id": item_id, "status": status, "session_id": who.session_id})
            return self.json({"ok": True})
        raise web.HTTPBadRequest(text="Unknown event.")


async def _close_twins(hass: HomeAssistant, store, card: dict[str, Any], skip: str, status: str) -> None:
    from .pending_approvals import close_twins

    try:
        closed = await hass.async_add_executor_job(close_twins, store, card, skip, status)
    except Exception:  # noqa: BLE001 - the answer itself went through; the twin closes on the next poll
        logger.warning("other cards of approval %s not closed", skip, exc_info=True)
        return
    for twin_id, session_id in closed:
        publish(hass, session_id, {"id": twin_id, "status": status, "session_id": session_id})


def _user_id(request: web.Request) -> str:
    user = request.get("hass_user")
    if user is None:
        raise web.HTTPUnauthorized()
    return str(user.id)


def _admin(request: web.Request) -> bool:
    """Approval cards (MCP questions, worker approvals) are for administrators only.

    A chat of a user who is not an administrator only reads (house_read.py), so nothing in it
    can ask; such a user never sees or answers a card, also not by guessing its id.
    """
    return bool(getattr(request.get("hass_user"), "is_admin", False))


class SessionApprovalsView(HomeAssistantView):
    """Open cards of one chat, for a page that opens it (again)."""

    url = "/api/ai_workspace/sessions/{session_id}/approvals"
    name = "api:ai_workspace:session:approvals"
    requires_auth = True

    async def get(self, request: web.Request, session_id: str) -> web.Response:
        hass = _hass(request)
        store = _data(hass)["store"]
        user_id = _user_id(request)
        session = await hass.async_add_executor_job(store.get_session, user_id, session_id)
        if session is None:
            raise web.HTTPNotFound()
        if not _admin(request):
            return self.json([])
        cards = await hass.async_add_executor_job(open_cards, store, session.id)
        dismissed = await hass.async_add_executor_job(store.dismissed_approvals, user_id)
        return self.json([card for card in cards if card["id"] not in dismissed])


class ApprovalDismissView(HomeAssistantView):
    """The user closed an answered or stale card: never show it again, on any device.

    An open card is only hidden on the page (it stays behind the badge); this never answers.
    """

    url = "/api/ai_workspace/approvals/{item_id}/dismiss"
    name = "api:ai_workspace:approval:dismiss"
    requires_auth = True

    async def post(self, request: web.Request, item_id: str) -> web.Response:
        hass = _hass(request)
        store = _data(hass)["store"]
        user_id = _user_id(request)
        item_id = str(item_id or "")[:120]
        if not item_id:
            raise web.HTTPBadRequest()
        row = await hass.async_add_executor_job(store.get_approval, item_id)
        if row is not None and row.get("status") == "pending":
            # Still open: dismissing it for good would lose it; the page hides it locally instead.
            return self.json({"status": "open"})
        await hass.async_add_executor_job(store.dismiss_approval, user_id, item_id)
        return self.json({"status": "dismissed"})


async def answer_runtime(hass: HomeAssistant, user_id: str, item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Hand the user's answer to the Runtime. {"status": "failed"} when it cannot be reached."""
    from .http import _runtime_headers_for

    base = str((_data(hass).get("runtime_url") or "")).rstrip("/")
    if not base:
        return {"status": "failed"}
    try:
        resp = await async_get_clientsession(hass).post(
            f"{base}/api/elicitations/{item_id}",
            json=payload,
            headers=_runtime_headers_for(hass, user_id),
            timeout=ClientTimeout(total=45),
        )
    except Exception:  # noqa: BLE001 - shown to the user as "could not send"
        logger.warning("approval %s did not reach the Runtime", item_id, exc_info=False)
        return {"status": "failed"}
    try:
        if resp.status == 404:
            # A Runtime older than 1.6.0b15 has no such endpoint; the request is gone either way.
            return {"status": "gone"}
        if resp.status >= 400:
            logger.warning("Runtime refused approval %s: HTTP %s", item_id, resp.status)
            return {"status": "failed"}
        body = await resp.json(content_type=None)
    except Exception:  # noqa: BLE001
        return {"status": "failed"}
    finally:
        resp.release()
    return body if isinstance(body, dict) else {"status": "failed"}


class ApprovalAnswerView(HomeAssistantView):
    """The user's click on a card: accept (with the form's values), decline or cancel."""

    url = "/api/ai_workspace/approvals/{item_id}"
    name = "api:ai_workspace:approval:answer"
    requires_auth = True

    async def post(self, request: web.Request, item_id: str) -> web.Response:
        hass = _hass(request)
        store = _data(hass)["store"]
        user_id = _user_id(request)
        if not _admin(request):
            raise web.HTTPNotFound()
        body = await _body(request)
        row = await hass.async_add_executor_job(store.get_approval, item_id)
        # Only the user whose chat asked; anyone else learns nothing about the card. A card of no
        # chat (a worker job found by polling) is for administrators.
        if row is None:
            raise web.HTTPNotFound()
        if not row.get("session_id"):
            if not getattr(request.get("hass_user"), "is_admin", False):
                raise web.HTTPNotFound()
            session_id = ""
        else:
            if row.get("user_id") != user_id:
                raise web.HTTPNotFound()
            session = await hass.async_add_executor_job(store.get_session, user_id, row.get("session_id") or "")
            if session is None:
                raise web.HTTPNotFound()
            session_id = session.id
        if row.get("status") != "pending":
            return self.json({"status": "closed", "approval": public(row)})
        if float(row.get("expires_at") or 0) <= time.time():
            await hass.async_add_executor_job(store.close_approval, item_id, "timeout")
            publish(hass, session_id, {"id": item_id, "status": "timeout", "session_id": session_id})
            return self.json({"status": "expired", "approval": {"id": item_id, "status": "timeout"}})
        action = str(body.get("action") or "").strip().lower()
        if action not in ACTIONS:
            raise web.HTTPBadRequest(text="Unknown action.")
        card = public(row)
        content = body.get("content")
        grant = str(card.get("grant_field") or "")
        if grant and action == "accept" and str(body.get("scope") or "") == "job_host":
            # "Allow for this job" on an elicitation card: the worker reads it from its grant field.
            content = {**(content if isinstance(content, dict) else {}), grant: True}
        result, errors = check_answer(card.get("schema"), action, content)
        if result is None:
            return self.json({"status": "invalid", "errors": errors}, status_code=400)
        key = str(row.get("answer_key") or "")
        if key.startswith(PENDING_KEY):
            # A worker job found by polling agent_jobs: the answer goes through agent_approve.
            from .pending_approvals import poller

            found = poller(hass)
            worker = card.get("worker") if isinstance(card.get("worker"), dict) else {}
            scope = str(body.get("scope") or "")
            if scope not in (card.get("scopes") or []):
                scope = ""
            answer = (
                await found.answer(key, result["action"] == "accept", str(worker.get("digest") or ""), scope)
                if found is not None
                else {"status": "gone"}
            )
        elif key.startswith(LOCAL_KEY):
            # A cloud agent's MCP call waits for this answer in Home Assistant itself.
            answer: dict[str, Any] = {"status": answer_local(hass, item_id, card, result)}
        else:
            answer = await answer_runtime(
                hass,
                user_id,
                item_id,
                {"key": key, "action": result["action"], "content": result.get("content")},
            )
        status = str(answer.get("status") or "failed")
        if status == "invalid":
            return self.json({"status": "invalid", "errors": answer.get("errors") or {}}, status_code=400)
        if status == "failed":
            # The card stays open: the user can try again.
            return self.json({"status": "failed"}, status_code=502)
        closed = {"answered": result["action"], "gone": "gone", "expired": "timeout"}.get(status, "gone")
        await hass.async_add_executor_job(store.close_approval, item_id, closed)
        shown = {"id": item_id, "status": closed, "session_id": session_id}
        publish(hass, session_id, shown)
        # Answered here: the same approval shown elsewhere (elicitation or polled job) closes too.
        await _close_twins(hass, store, card, item_id, closed)
        logger.info("approval %s answered by the user: %s", item_id, closed)
        return self.json({"status": status, "approval": shown})


class PendingApprovalsView(HomeAssistantView):
    """Every open card the user sees, of every chat and of no chat; polled by open pages.

    The poll also tells the integration that a page is open (and visible), which keeps the
    agent_jobs polling going and decides whether a new approval needs a notification.
    """

    url = "/api/ai_workspace/pending_approvals"
    name = "api:ai_workspace:pending_approvals"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        from .pending_approvals import placed, poller

        hass = _hass(request)
        store = _data(hass)["store"]
        user_id = _user_id(request)
        admin = bool(getattr(request.get("hass_user"), "is_admin", False))
        found = poller(hass)
        if found is not None:
            found.seen_page(user_id, request.query.get("visible") == "1")
            running = found.kick() if admin else None
            if running is not None:
                # This answer already has what agent_jobs says now, not what it said a poll ago.
                await asyncio.wait({running}, timeout=_POLL_WAIT)
        rows = await hass.async_add_executor_job(store.open_approvals)
        now = time.time()
        out = []
        dismissed = await hass.async_add_executor_job(store.dismissed_approvals, user_id)
        # No cards at all for a user who is not an administrator (_admin); the busy header stays.
        mine = [row for row in placed(rows, user_id, admin) if row["id"] not in dismissed] if admin else []
        titles = await hass.async_add_executor_job(
            store.session_titles, sorted({row["session_id"] for row in mine if row.get("session_id")})
        )
        for row in mine:
            expires = float(row.get("expires_at") or 0)
            if expires and expires <= now:
                if await hass.async_add_executor_job(store.close_approval, row["id"], "timeout"):
                    publish(hass, row.get("session_id") or "", {"id": row["id"], "status": "timeout", "session_id": row.get("session_id") or ""})
                continue
            card = public(row, now)
            card["session_title"] = titles.get(row.get("session_id") or "", "") if row.get("session_id") else ""
            out.append(card)
        response = self.json(out)
        # Chats of this user with a reply running now (also one Home Assistant started by itself,
        # job_followup.py): an open chat that is idle follows it.
        locks = _data(hass).get("locks") or {}
        running = sorted(sid for sid, lock in locks.items() if getattr(lock, "locked", lambda: False)())
        if running:
            owners = await hass.async_add_executor_job(lambda: {sid: store.session_owner(sid) for sid in running})
            mine_busy = [sid for sid in running if owners.get(sid) == user_id]
            if mine_busy:
                response.headers["X-AI-Workspace-Busy"] = ",".join(mine_busy[:50])
        return response


class PresenceView(HomeAssistantView):
    """Whether a page with AI Workspace loaded is visible (push_notify.py); a heartbeat every 15 s.

    Body: {"client": page id, "session_id": chat on screen ("" = none), "visible": document visible}.
    """

    url = "/api/ai_workspace/presence"
    name = "api:ai_workspace:presence"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        from .push_notify import notifier

        hass = _hass(request)
        user_id = _user_id(request)
        body = await _body(request)
        client = _short(body.get("client"), 64)
        session_id = _short(body.get("session_id"), 80)
        visible = body.get("visible") is True
        found = notifier(hass)
        if found is not None and client:
            if session_id and visible:
                store = _data(hass).get("store")
                owner = await hass.async_add_executor_job(store.session_owner, session_id) if store else ""
                if owner != user_id:
                    session_id = ""
            await found.report(user_id, client, session_id if visible else "", visible)
        return self.json({"ok": True})


def register_approval_views(hass: HomeAssistant) -> None:
    hass.http.register_view(PendingApprovalsView)
    hass.http.register_view(PresenceView)
    hass.http.register_view(ApprovalCallbackView)
    hass.http.register_view(SessionApprovalsView)
    hass.http.register_view(ApprovalAnswerView)
    hass.http.register_view(ApprovalDismissView)

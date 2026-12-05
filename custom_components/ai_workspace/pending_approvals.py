"""Pending approvals of worker jobs, independent of the chat turn.

An MCP server such as agent-worker asks for an approval by elicitation on the tool call that is
open at that moment. Once the agent's turn has ended (or the call was stopped), a job that keeps
running asks nobody: its approval used to expire unseen. For every MCP connection that offers the
standard tools ``agent_jobs`` and ``agent_approve``, this module asks ``agent_jobs`` every few
seconds while a page is open (and right after a turn ends) and keeps a card for every job with
``waiting_for_approval: true``:

- in the chat whose id is the job's ``conversation_id`` (AI Workspace sends it as ``_meta``),
- otherwise in a global list (chat list header badge), for administrators.

Allow / Deny call ``agent_approve`` with the job id and the digest the card shows. A card for the
same approval that came as elicitation is one card: whichever is answered, both close.
Only standard MCP tools of the configured connection are used.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .elicitation_form import card_of, review_of_approval

logger = logging.getLogger(__name__)

KIND = "pending"
KEY_PREFIX = "mcp:"
JOBS_TOOL = "agent_jobs"
APPROVE_TOOL = "agent_approve"
SCAN_SECONDS = 12
# A page counts as open this long after its last poll; as visible after its last visible poll.
PAGE_FRESH = 45.0
VISIBLE_FRESH = 40.0
# After a turn ends, jobs it started may ask for a while without any open page.
AFTER_TURN = 30 * 60.0
MIN_GAP = 3.0
DEFAULT_SECONDS = 15 * 60
MAX_SECONDS = 24 * 3600
TOOLS_TTL = 600.0
NOTIFY_MODES = ("off", "notification", "push")
_DATA = f"{DOMAIN}_pending_approvals"
_WORKER_KEYS = ("job_id", "tool", "host", "hostname", "user", "command", "workspace", "digest")
_HEX = re.compile(r"[0-9a-f]{16,64}")


def notify_mode_of(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in NOTIFY_MODES else "off"


# --- pure helpers ---------------------------------------------------------------------------


def tool_data(result: Any) -> Any:
    """The JSON a tools/call result carries: structuredContent, else the first JSON text."""
    if not isinstance(result, dict):
        return result
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            try:
                return json.loads(str(item.get("text") or ""))
            except json.JSONDecodeError:
                continue
    return None


def _jobs_of(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("jobs", "items", "result"):
            if isinstance(data.get(key), list):
                return [item for item in data[key] if isinstance(item, dict)]
    return []


def waiting_jobs(data: Any) -> list[dict[str, Any]]:
    """Jobs of an agent_jobs answer that wait for an approval."""
    out = []
    for job in _jobs_of(data):
        if job.get("waiting_for_approval") is True and str(job.get("job_id") or job.get("id") or "").strip():
            out.append(job)
    return out


def _props(schema: Any) -> dict[str, Any]:
    props = schema.get("properties") if isinstance(schema, dict) else None
    return props if isinstance(props, dict) else {}


def scopes_of(schema: Any) -> list[str]:
    """The scopes agent_approve offers (agent-worker 0.7.7: once, job_host); [] when none."""
    scope = _props(schema).get("scope")
    if not isinstance(scope, dict):
        return []
    values = scope.get("enum")
    if not isinstance(values, list):
        return []
    return [str(value) for value in values if isinstance(value, str)]


def approve_arguments(schema: Any, job_id: str, accept: bool, digest: str = "", scope: str = "") -> dict[str, Any]:
    """agent_approve's arguments as its input schema names them."""
    props = _props(schema)
    args: dict[str, Any] = {"job_id": job_id}
    if "approve" in props and (props["approve"] or {}).get("type") == "boolean":
        args["approve"] = bool(accept)
    else:
        name = next((key for key in ("decision", "action", "approve") if key in props), "decision")
        enum = (props.get(name) or {}).get("enum") if isinstance(props.get(name), dict) else None
        yes, no = "approve", "deny"
        if isinstance(enum, list):
            yes = next((v for v in ("approve", "allow", "accept", "yes") if v in enum), yes)
            no = next((v for v in ("deny", "decline", "reject", "no") if v in enum), no)
        args[name] = yes if accept else no
    if digest and (not props or "digest" in props):
        args["digest"] = digest
    if accept and scope and scope in scopes_of(schema):
        args["scope"] = scope
    return args


def _short(value: Any, limit: int) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _seconds_left(job: dict[str, Any], approval: dict[str, Any], now: float) -> int:
    for source in (approval, job):
        for key in ("expires_in", "approval_expires_in", "remaining"):
            try:
                value = float(source.get(key))
            except (TypeError, ValueError):
                continue
            return int(max(1, min(value, MAX_SECONDS)))
        for key in ("expires_at", "approval_expires_at", "deadline"):
            try:
                value = float(source.get(key))
            except (TypeError, ValueError):
                continue
            if value > 1e12:  # milliseconds
                value /= 1000
            return int(max(1, min(value - now, MAX_SECONDS)))
    return DEFAULT_SECONDS


def job_card(job: dict[str, Any], server: str, scopes: list[str], now: float | None = None) -> tuple[dict[str, Any], int]:
    """The approval card of a waiting job (same shape as a worker card) and its seconds left."""
    stamp = time.time() if now is None else now
    approval = job.get("approval") if isinstance(job.get("approval"), dict) else {}
    merged = {**job, **approval}
    worker = {key: _short(merged.get(key), 4000 if key == "command" else 255) for key in _WORKER_KEYS}
    worker["job_id"] = _short(job.get("job_id") or job.get("id"), 255)
    worker["digest"] = worker["digest"].lower() if _HEX.fullmatch(worker["digest"].lower()) else ""
    message = approval.get("message") or job.get("message") or ""
    card = card_of({"message": message})
    card["fields"], card["schema"], card["confirmation"], card["approval_field"] = [], {}, True, ""
    review = review_of_approval({**approval, "command": worker["command"], "digest": worker["digest"]})
    card.pop("review", None)
    if review is not None:
        card["review"] = review
    card["server"] = _short(server or "MCP", 120)
    card["worker"] = worker
    card["source"] = "jobs"
    if "job_host" in scopes:
        card["scopes"] = [scope for scope in scopes if scope in ("once", "job_host")]
    left = _seconds_left(job, approval, stamp)
    card["timeout"] = left
    return card, left


def approval_keys(card: Any) -> set[str]:
    """What makes two cards the same approval: the digest, else the job id."""
    if not isinstance(card, dict):
        return set()
    worker = card.get("worker") if isinstance(card.get("worker"), dict) else {}
    review = card.get("review") if isinstance(card.get("review"), dict) else {}
    keys = set()
    digest = str(worker.get("digest") or review.get("digest") or "").lower()
    if digest:
        keys.add(f"d:{digest}")
    elif worker.get("job_id"):
        keys.add(f"j:{worker['job_id']}")
    return keys


def item_id_of(server: str, job_id: str, digest: str) -> str:
    raw = f"{server}\n{job_id}\n{digest}".encode()
    return f"p{hashlib.sha256(raw).hexdigest()[:24]}"


def answer_key(server: str, job_id: str) -> str:
    return f"{KEY_PREFIX}{server}\n{job_id}"


def split_key(key: str) -> tuple[str, str]:
    body = str(key or "")[len(KEY_PREFIX):]
    server, _sep, job_id = body.partition("\n")
    return server, job_id


def _card(row: dict[str, Any]) -> dict[str, Any]:
    try:
        card = json.loads(row.get("card") or "{}")
    except json.JSONDecodeError:
        return {}
    return card if isinstance(card, dict) else {}


def twins(rows: list[dict[str, Any]], card: dict[str, Any], skip: str = "") -> list[dict[str, Any]]:
    """Open rows that show the same approval as card."""
    keys = approval_keys(card)
    if not keys:
        return []
    return [row for row in rows if row.get("id") != skip and approval_keys(_card(row)) & keys]


# A job without a digest is only known by its id; a later approval of the same job is new.
_JOB_ONLY_GRACE = 120.0


def answered_before(settled: list[dict[str, Any]], card: dict[str, Any], now: float) -> bool:
    """True when this approval was answered already (same digest, or same job just now)."""
    for row in twins(settled, card):
        keys = approval_keys(_card(row))
        if any(key.startswith("d:") for key in keys):
            return True
        try:
            closed = datetime.fromisoformat(str(row.get("closed_at") or "")).timestamp()
        except ValueError:
            continue
        if now - closed < _JOB_ONLY_GRACE:
            return True
    return False


def placed(rows: list[dict[str, Any]], user_id: str, admin: bool) -> list[dict[str, Any]]:
    """Open cards a user sees: of the user's chats, and the ones of no chat for administrators."""
    out = []
    for row in rows:
        if row.get("session_id"):
            if row.get("user_id") == user_id:
                out.append(row)
        elif admin:
            out.append(row)
    return out


def sync_jobs(store, server: str, jobs: list[dict[str, Any]], scopes: list[str], now: float | None = None) -> tuple[list[str], list[tuple[str, str]]]:
    """Store cards for waiting jobs of one connection; close the ones no longer waiting. Executor job.

    Returns (new card ids, closed (id, session_id)).
    """
    stamp = time.time() if now is None else now
    rows = store.open_approvals()
    settled_of = getattr(store, "settled_approvals", None)
    settled = settled_of() if callable(settled_of) else []
    fresh: list[str] = []
    wanted: set[str] = set()
    for job in jobs:
        card, left = job_card(job, server, scopes, stamp)
        worker = card["worker"]
        item_id = item_id_of(server, worker["job_id"], worker["digest"])
        wanted.add(item_id)
        if any(row.get("id") == item_id for row in rows):
            continue
        if twins(rows, card):
            # The same approval is already shown (elicitation on an open call): one card only.
            continue
        if answered_before(settled, card, stamp):
            # Already answered (the job lists it as waiting a moment longer): no new card.
            continue
        conversation = _short(job.get("conversation_id") or (job.get("approval") or {}).get("conversation_id"), 80)
        owner = store.session_owner(conversation) if conversation else ""
        session_id = conversation if owner else ""
        if store.save_approval(
            item_id,
            session_id,
            owner,
            KIND,
            json.dumps(card, ensure_ascii=False),
            answer_key(server, worker["job_id"]),
            stamp + left,
        ):
            fresh.append(item_id)
    closed: list[tuple[str, str]] = []
    for row in rows:
        if row.get("kind") != KIND or row.get("id") in wanted:
            continue
        if split_key(str(row.get("answer_key") or ""))[0] != server:
            continue
        if store.close_approval(row["id"], "resolved"):
            closed.append((row["id"], str(row.get("session_id") or "")))
    return fresh, closed


def close_twins(store, card: dict[str, Any], skip: str, status: str) -> list[tuple[str, str]]:
    """Close every other open card of the same approval. Executor job."""
    out = []
    for row in twins(store.open_approvals(), card, skip):
        if store.close_approval(row["id"], status):
            out.append((row["id"], str(row.get("session_id") or "")))
    return out


# --- the poller -----------------------------------------------------------------------------


class _Connection:
    def __init__(self) -> None:
        self.client: Any = None
        self.url = ""
        self.tools: dict[str, dict[str, Any]] = {}
        self.expires = 0.0


class PendingApprovals:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._connections: dict[str, _Connection] = {}
        self._pages: dict[str, float] = {}
        self._visible: dict[str, float] = {}
        self._turn_ended = 0.0
        self._last = 0.0
        self._task: asyncio.Task | None = None
        self._unsub: Any = None

    # activity
    def seen_page(self, user_id: str, visible: bool) -> None:
        now = time.monotonic()
        self._pages[user_id] = now
        if visible:
            self._visible[user_id] = now

    def page_visible(self) -> bool:
        now = time.monotonic()
        return any(now - at < VISIBLE_FRESH for at in self._visible.values())

    def turn_ended(self) -> None:
        self._turn_ended = time.monotonic()
        self.kick(force=True)

    def active(self) -> bool:
        now = time.monotonic()
        if any(now - at < PAGE_FRESH for at in self._pages.values()):
            return True
        return bool(self._turn_ended) and now - self._turn_ended < AFTER_TURN

    def start(self) -> None:
        from homeassistant.helpers.event import async_track_time_interval
        from datetime import timedelta

        @callback
        def _tick(_now) -> None:
            if self.active():
                self.kick()

        self._unsub = async_track_time_interval(self.hass, _tick, timedelta(seconds=SCAN_SECONDS))

    def stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        if self._task and not self._task.done():
            self._task.cancel()

    def kick(self, force: bool = False) -> None:
        if self._task is not None and not self._task.done():
            return
        if not force and time.monotonic() - self._last < MIN_GAP:
            return
        self._task = self.hass.async_create_background_task(self.poll(), f"{DOMAIN} pending approvals")

    # MCP
    def _servers(self) -> dict[str, dict[str, Any]]:
        settings = (self.hass.data.get(DOMAIN) or {}).get("settings")
        servers = getattr(settings, "mcp_servers", None) or {}
        return {
            name: cfg
            for name, cfg in servers.items()
            if isinstance(cfg, dict) and cfg.get("type") in ("http", "sse") and cfg.get("url")
            and name not in ("catalog", "notes", "house-map", "chats")
        }

    async def _connection(self, name: str, cfg: dict[str, Any]) -> _Connection | None:
        from .mcp_client import McpHttpClient

        conn = self._connections.setdefault(name, _Connection())
        url = str(cfg.get("url") or "")
        if conn.client is not None and conn.url == url and time.monotonic() < conn.expires:
            return conn
        client = McpHttpClient(async_get_clientsession(self.hass), url, dict(cfg.get("headers") or {}))
        await client.initialize()
        tools = await client.list_tools()
        conn.client, conn.url = client, url
        conn.tools = {str(tool.get("name")): tool for tool in tools if isinstance(tool, dict)}
        conn.expires = time.monotonic() + TOOLS_TTL
        return conn

    def _timeout(self, cfg: dict[str, Any]) -> float:
        from .const import tool_timeout_seconds

        return float(min(tool_timeout_seconds(cfg.get("tool_timeout_sec") or 30), 60))

    async def poll(self) -> None:
        self._last = time.monotonic()
        for name, cfg in self._servers().items():
            try:
                await self._poll_one(name, cfg)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one connection must not stop the others
                self._connections.pop(name, None)
                logger.debug("pending approvals: %s not polled: %s", name, exc)

    async def _poll_one(self, name: str, cfg: dict[str, Any]) -> None:
        conn = await self._connection(name, cfg)
        if conn is None or JOBS_TOOL not in conn.tools or APPROVE_TOOL not in conn.tools:
            return
        result = await conn.client.call_tool(JOBS_TOOL, {}, timeout=self._timeout(cfg))
        jobs = waiting_jobs(tool_data(result))
        scopes = scopes_of(conn.tools[APPROVE_TOOL].get("inputSchema"))
        store = (self.hass.data.get(DOMAIN) or {}).get("store")
        if store is None:
            return
        fresh, closed = await self.hass.async_add_executor_job(sync_jobs, store, name, jobs, scopes)
        await self._shown(store, fresh, closed)

    async def _shown(self, store, fresh: list[str], closed: list[tuple[str, str]]) -> None:
        from .approvals import _announce, publish

        for item_id, session_id in closed:
            publish(self.hass, session_id, {"id": item_id, "status": "resolved", "session_id": session_id})
        for item_id in fresh:
            row = await self.hass.async_add_executor_job(store.get_approval, item_id)
            if row is None:
                continue
            shown = await _announce(self.hass, store, item_id, row.get("user_id") or "", row.get("session_id") or "")
            if not self.page_visible():
                await self._notify(shown)

    async def answer(self, key: str, accept: bool, digest: str, scope: str = "") -> dict[str, Any]:
        """Call agent_approve for a card's job: {"status": "answered" | "gone" | "failed"}."""
        server, job_id = split_key(key)
        cfg = self._servers().get(server)
        if cfg is None or not job_id:
            return {"status": "gone"}
        try:
            conn = await self._connection(server, cfg)
            if conn is None or APPROVE_TOOL not in conn.tools:
                return {"status": "gone"}
            schema = conn.tools[APPROVE_TOOL].get("inputSchema")
            args = approve_arguments(schema, job_id, accept, digest, scope)
            result = await conn.client.call_tool(APPROVE_TOOL, args, timeout=self._timeout(cfg))
        except Exception as exc:  # noqa: BLE001 - shown as "could not send"
            self._connections.pop(server, None)
            logger.warning("agent_approve on %s failed: %s", server, exc)
            return {"status": "failed"}
        if isinstance(result, dict) and result.get("isError"):
            data = tool_data(result)
            text = json.dumps(data) if data is not None else str(result.get("content"))
            logger.info("agent_approve on %s refused job %s: %s", server, job_id, text[:300])
            return {"status": "gone"}
        self.kick(force=True)
        return {"status": "answered"}

    async def _notify(self, card: dict[str, Any]) -> None:
        settings = (self.hass.data.get(DOMAIN) or {}).get("settings")
        mode = notify_mode_of(getattr(settings, "approval_notify", "off"))
        if mode == "off":
            return
        worker = card.get("worker") or {}
        target = f"{worker.get('user')}@{worker.get('host')}" if worker.get("user") else str(worker.get("host") or "")
        title = "AI Workspace: approval waiting"
        text = f"{card.get('server') or 'MCP'}: {worker.get('tool') or 'ssh'} on {target}\n{str(worker.get('command') or '')[:200]}"
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {"title": title, "message": text, "notification_id": f"{DOMAIN}_approval_{card.get('id')}"},
                blocking=False,
            )
            if mode == "push":
                for service in self.hass.services.async_services().get("notify", {}):
                    if service.startswith("mobile_app_"):
                        await self.hass.services.async_call(
                            "notify", service, {"title": title, "message": text, "data": {"url": "/ai-workspace", "clickAction": "/ai-workspace"}}, blocking=False
                        )
        except Exception as exc:  # noqa: BLE001
            logger.debug("approval notification failed: %s", exc)


def poller(hass: HomeAssistant) -> PendingApprovals | None:
    return hass.data.get(_DATA)


def start(hass: HomeAssistant) -> PendingApprovals:
    found = hass.data.get(_DATA)
    if found is None:
        found = PendingApprovals(hass)
        hass.data[_DATA] = found
        found.start()
    return found


def stop(hass: HomeAssistant) -> None:
    found = hass.data.pop(_DATA, None)
    if found is not None:
        found.stop()


def turn_ended(hass: HomeAssistant) -> None:
    found = poller(hass)
    if found is not None:
        try:
            found.turn_ended()
        except Exception:  # noqa: BLE001 - never breaks the end of a turn
            logger.debug("pending approvals poll after turn end not started", exc_info=True)

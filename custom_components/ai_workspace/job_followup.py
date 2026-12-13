"""Automatic follow-up for background worker jobs of a chat (1.6.4b7).

A chat agent that starts an agent-worker job with ``background=true`` (our chat id as ``_meta``
``io.github.domdus/conversation_id``) used to end its turn with "write 'Status' when ...". The user
then had to ask again after every approval and once more when the job ended.

The pending approvals poller (pending_approvals.py) already reads ``agent_jobs``. Every answer is
handed here as well. For each background job of one of our chats this module remembers the last
state it saw (persisted, so a restart replays nothing). When such a job

- ends (completed / failed / cancelled), or
- waits for an approval with a new digest (input_required),

the chat gets one short notice as an automatic message and a turn of its agent, like the background
task notifications of Claude Code. A turn running in that chat is never interrupted: the notice
waits (queued here) until the chat is idle again. At most one notice per (job, state/digest).

Only standard fields of the agent_jobs answer are used (job_id, status / legacy_status,
status_message, conversation_id, background, waiting_for_approval, approval).
"""

from __future__ import annotations

import functools
import logging
import time
from typing import Any, Callable

from .const import DOMAIN

logger = logging.getLogger(__name__)

STORE_KEY = f"{DOMAIN}.job_followups"
STORE_VERSION = 1
_DATA = f"{DOMAIN}_job_followups"

EVENT_TYPE = "job_notice"
STATE_APPROVAL = "input_required"
TERMINAL = frozenset({"completed", "failed", "cancelled"})
NOTIFY_STATES = TERMINAL | {STATE_APPROVAL}
# Status names before agent-worker 0.5.0 and a few spellings other job servers use.
_ALIASES = {
    "running": "working",
    "needs_approval": STATE_APPROVAL,
    "waiting": STATE_APPROVAL,
    "succeeded": "completed",
    "success": "completed",
    "done": "completed",
    "error": "failed",
    "canceled": "cancelled",
}

# A chat whose turn just ended gets a moment first: a queued prompt of the page goes before us.
AFTER_TURN_SECONDS = 8.0
# An approval the user answers within this time (the card is right there) needs no notice.
APPROVAL_SETTLE_SECONDS = 10.0
# Never two automatic turns in one chat closer than this; never more than MAX_PER_HOUR an hour.
MIN_GAP_SECONDS = 15.0
MAX_PER_HOUR = 12
# A steer message queued for a page goes first, unless no page came for it in this time.
STEER_WAIT_SECONDS = 120.0
# Jobs not seen for this long are forgotten (agent_jobs lists only the last finished ones).
KEEP_SECONDS = 14 * 24 * 3600.0
# A notice nobody could deliver (chat busy for hours, deleted) is dropped after this.
NOTICE_TTL = 24 * 3600.0
MAX_SEEN = 500
TEXT_CHARS = 300


# --- pure helpers ---------------------------------------------------------------------------


def _text(value: Any, limit: int = 255) -> str:
    return " ".join(str(value if value is not None else "").split())[:limit]


def status_of(job: dict[str, Any]) -> str:
    """The job's state in current agent-worker names ("" when unknown)."""
    if job.get("waiting_for_approval") is True:
        return STATE_APPROVAL
    for key in ("status", "legacy_status"):
        raw = str(job.get(key) or "").strip().lower()
        if raw:
            return _ALIASES.get(raw, raw)
    task = job.get("task") if isinstance(job.get("task"), dict) else {}
    raw = str(task.get("status") or "").strip().lower()
    return _ALIASES.get(raw, raw)


def _approval(job: dict[str, Any]) -> dict[str, Any]:
    approval = job.get("approval")
    return approval if isinstance(approval, dict) else {}


def state_key(job: dict[str, Any]) -> tuple[str, str]:
    """(state, key): the key changes with every new approval request of the job."""
    state = status_of(job)
    if state == STATE_APPROVAL:
        approval = _approval(job)
        mark = str(approval.get("digest") or job.get("digest") or "").strip().lower()
        asked = str(approval.get("requested_at") or job.get("requested_at") or "").strip()
        return state, f"{state}:{mark}:{asked}"
    return state, state


def job_id_of(job: dict[str, Any]) -> str:
    return _text(job.get("job_id") or job.get("id"), 120)


def target_of(job: dict[str, Any]) -> str:
    """What an approval is for, short: "ssh root@router sh -s"."""
    approval = {**job, **_approval(job)}
    host = _text(approval.get("host") or approval.get("hostname"), 120)
    user = _text(approval.get("user"), 60)
    where = f"{user}@{host}" if user and host else host
    command = _text(approval.get("command"), 120)
    tool = _text(approval.get("tool") or ("ssh" if where else ""), 40)
    return " ".join(part for part in (tool, where, command) if part)[:200]


def message_of(job: dict[str, Any], state: str) -> str:
    """The job's status_message without a leading "<state>:" the worker puts in front."""
    text = _text(job.get("status_message") or job.get("message") or job.get("error"), TEXT_CHARS)
    lower = text.lower()
    for name in {state, str(job.get("status") or "").lower(), str(job.get("legacy_status") or "").lower()}:
        if name and lower.startswith(f"{name}:"):
            return text[len(name) + 1:].strip()
    return text


def observe(
    jobs: list[dict[str, Any]],
    seen: dict[str, dict[str, Any]],
    owner_of: Callable[[str], str],
    server: str = "",
    now: float | None = None,
    cards: bool = True,
) -> list[dict[str, Any]]:
    """Notices for background jobs of our chats whose state changed since the last look.

    ``seen`` (job -> {key, session, at}) is updated in place. A job seen for the first time only
    gets a notice when it waits for an approval right now: an end we never saw happen (a job from
    before this feature, or one that ended while nothing polled) is not replayed.
    ``cards``: AI Workspace shows the approval card itself (the server has agent_approve); False
    means the notice turn has to call agent_job once so the worker asks by elicitation.
    """
    stamp = time.time() if now is None else now
    out: list[dict[str, Any]] = []
    for job in jobs:
        if not isinstance(job, dict) or job.get("background") is not True:
            continue
        job_id = job_id_of(job)
        session = _text(job.get("conversation_id") or _approval(job).get("conversation_id"), 80)
        if not job_id or not session:
            continue
        ident = f"{server}\n{job_id}"
        state, key = state_key(job)
        if not state:
            continue
        before = seen.get(ident)
        if before is not None and before.get("session") != session:
            continue
        if before is None and not owner_of(session):
            # Not a chat of this Home Assistant: never tracked.
            continue
        seen[ident] = {"key": key, "session": session, "at": stamp}
        if before is not None and before.get("key") == key:
            continue
        if state not in NOTIFY_STATES:
            continue
        if before is None and state != STATE_APPROVAL:
            continue
        out.append(
            {
                "id": ident,
                "job_id": job_id,
                "session": session,
                "state": state,
                "key": key,
                "text": message_of(job, state),
                "target": target_of(job) if state == STATE_APPROVAL else "",
                "card": bool(cards),
                "at": stamp,
            }
        )
    return out


def prune(seen: dict[str, dict[str, Any]], now: float | None = None) -> None:
    stamp = time.time() if now is None else now
    for ident in [key for key, row in seen.items() if stamp - float(row.get("at") or 0) > KEEP_SECONDS]:
        seen.pop(ident, None)
    if len(seen) > MAX_SEEN:
        for ident in sorted(seen, key=lambda key: float(seen[key].get("at") or 0))[: len(seen) - MAX_SEEN]:
            seen.pop(ident, None)


def queue_notices(pending: dict[str, list[dict[str, Any]]], notices: list[dict[str, Any]]) -> None:
    """Add notices to their chat's queue; a newer notice of the same job replaces the older one."""
    for notice in notices:
        rows = [row for row in pending.get(notice["session"], []) if row.get("id") != notice["id"]]
        rows.append(notice)
        pending[notice["session"]] = rows


def still_current(notice: dict[str, Any], seen: dict[str, dict[str, Any]]) -> bool:
    """The job is still in the state the notice tells about (an approval may be answered by now)."""
    row = seen.get(notice.get("id") or "")
    return row is not None and row.get("key") == notice.get("key")


def ready_notices(
    rows: list[dict[str, Any]], seen: dict[str, dict[str, Any]], now: float
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(to send now, to keep waiting) of one chat's queue; stale and outdated ones are dropped."""
    send: list[dict[str, Any]] = []
    keep: list[dict[str, Any]] = []
    for row in rows:
        if now - float(row.get("at") or 0) > NOTICE_TTL or not still_current(row, seen):
            continue
        if row.get("state") == STATE_APPROVAL and now - float(row.get("at") or 0) < APPROVAL_SETTLE_SECONDS:
            keep.append(row)
            continue
        send.append(row)
    return send, keep


def chat_may_start(
    *,
    busy: bool,
    now: float,
    ended_at: float = 0.0,
    recent_auto: list[float] | None = None,
    steer_waiting_since: float | None = None,
) -> bool:
    """Whether an automatic turn may start in a chat now (no turn runs, and not too often)."""
    if busy:
        return False
    if ended_at and now - ended_at < AFTER_TURN_SECONDS:
        return False
    if steer_waiting_since is not None and now - steer_waiting_since < STEER_WAIT_SECONDS:
        return False
    recent = [at for at in (recent_auto or []) if now - at < 3600]
    if recent and now - max(recent) < MIN_GAP_SECONDS:
        return False
    return len(recent) < MAX_PER_HOUR


_WORDS = {
    "de": {
        "completed": "Worker-Job {job} abgeschlossen",
        "failed": "Worker-Job {job} fehlgeschlagen",
        "cancelled": "Worker-Job {job} abgebrochen",
        STATE_APPROVAL: "Worker-Job {job} wartet auf Freigabe",
        "tail_done": (
            "(Automatische Meldung von AI Workspace, nicht vom Benutzer geschrieben. Hole das Ergebnis "
            "mit den Job-Tools, falls nötig, und berichte dem Benutzer kurz, was herausgekommen ist. "
            "Antworte in der Sprache des Benutzers. Frage den Job nicht in einer Schleife ab.)"
        ),
        "tail_approval": (
            "(Automatische Meldung von AI Workspace, nicht vom Benutzer geschrieben. Die Freigabekarte "
            "zeigt AI Workspace selbst. Sag dem Benutzer in einem Satz, worauf der Job wartet; entscheide "
            "nicht selbst und bitte nicht darum, 'Status' zu schreiben. Antworte in der Sprache des Benutzers.)"
        ),
        "tail_ask": (
            "(Automatische Meldung von AI Workspace, nicht vom Benutzer geschrieben. Rufe agent_job einmal "
            "mit job_id {jobs} auf, dann erscheint die Freigabekarte in diesem Chat. Sag dem Benutzer in einem "
            "Satz, worauf der Job wartet; entscheide nicht selbst, rufe agent_approve nicht auf und frage den "
            "Job nicht in einer Schleife ab. Antworte in der Sprache des Benutzers.)"
        ),
    },
    "en": {
        "completed": "Worker job {job} completed",
        "failed": "Worker job {job} failed",
        "cancelled": "Worker job {job} cancelled",
        STATE_APPROVAL: "Worker job {job} is waiting for approval",
        "tail_done": (
            "(Automatic notice from AI Workspace, not written by the user. Fetch the result with the job "
            "tools if needed and tell the user briefly how it went. Answer in the user's language. Do not "
            "poll the job in a loop.)"
        ),
        "tail_approval": (
            "(Automatic notice from AI Workspace, not written by the user. AI Workspace shows the approval "
            "card itself. Tell the user in one sentence what the job waits for; do not decide yourself and "
            "do not ask the user to write 'Status'. Answer in the user's language.)"
        ),
        "tail_ask": (
            "(Automatic notice from AI Workspace, not written by the user. Call agent_job once with job_id "
            "{jobs}; the approval card then appears in this chat. Tell the user in one sentence what the job "
            "waits for; do not decide yourself, do not call agent_approve and do not poll the job in a loop. "
            "Answer in the user's language.)"
        ),
    },
}


def _words(language: str) -> dict[str, str]:
    primary = str(language or "").replace("_", "-").split("-")[0].lower()
    return _WORDS.get(primary, _WORDS["en"])


def notice_line(notice: dict[str, Any], language: str = "en") -> str:
    """One notice as the agent reads it: "[Worker-Job 115cc5e5 abgeschlossen: ...]"."""
    words = _words(language)
    head = words.get(notice.get("state") or "", words["completed"]).format(job=str(notice.get("job_id") or "")[:8])
    detail = notice.get("target") if notice.get("state") == STATE_APPROVAL else ""
    detail = detail or notice.get("text") or ""
    return f"[{head}: {detail}]" if detail else f"[{head}]"


def notice_message(notices: list[dict[str, Any]], language: str = "en") -> str:
    """The automatic chat message for one or more notices of the same chat."""
    words = _words(language)
    lines = [notice_line(notice, language) for notice in notices]
    approvals = [notice for notice in notices if notice.get("state") == STATE_APPROVAL]
    # No card from the poller (the server has no agent_approve): the agent's agent_job call asks.
    ask = [str(notice.get("job_id") or "") for notice in approvals if notice.get("card") is False]
    if ask:
        lines.append(words["tail_ask"].format(jobs=", ".join(job for job in ask if job)))
        if len(approvals) != len(notices):
            lines.append(words["tail_done"])
    elif approvals and len(approvals) == len(notices):
        lines.append(words["tail_approval"])
    else:
        lines.append(words["tail_done"])
    return "\n".join(lines)


def notice_event(notices: list[dict[str, Any]], language: str = "en") -> dict[str, Any]:
    """Stored with the automatic message (and sent live): the page draws a small system chip."""
    return {
        "type": EVENT_TYPE,
        "jobs": [
            {
                "job_id": str(notice.get("job_id") or ""),
                "state": str(notice.get("state") or ""),
                "text": notice_line(notice, language).strip("[]"),
            }
            for notice in notices
        ],
    }


# --- state across restarts and delivery -----------------------------------------------------


class JobFollowups:
    """Last seen state of every tracked job, queued notices, and the automatic turns."""

    def __init__(self, hass) -> None:
        self.hass = hass
        self.seen: dict[str, dict[str, Any]] = {}
        self.pending: dict[str, list[dict[str, Any]]] = {}
        self.loaded = False
        self._store = None
        self._ended: dict[str, float] = {}
        self._auto: dict[str, list[float]] = {}

    def enabled(self) -> bool:
        settings = (self.hass.data.get(DOMAIN) or {}).get("settings")
        return bool(getattr(settings, "job_followup", True))

    async def load(self) -> None:
        if self.loaded:
            return
        from homeassistant.helpers.storage import Store as HaStore

        self._store = HaStore(self.hass, STORE_VERSION, STORE_KEY)
        try:
            raw = await self._store.async_load() or {}
        except Exception:  # noqa: BLE001 - a broken file starts empty, it never stops the poller
            logger.warning("job follow-up state not read; starting empty", exc_info=True)
            raw = {}
        seen = raw.get("seen") if isinstance(raw, dict) else None
        pending = raw.get("pending") if isinstance(raw, dict) else None
        self.seen = {str(k): dict(v) for k, v in (seen or {}).items() if isinstance(v, dict)}
        self.pending = {
            str(k): [dict(row) for row in v if isinstance(row, dict)]
            for k, v in (pending or {}).items()
            if isinstance(v, list)
        }
        self.loaded = True

    def has_live(self) -> bool:
        """A tracked job had not ended when we last looked (keep polling after a restart)."""
        now = time.time()
        return any(
            str(row.get("key") or "").split(":")[0] not in TERMINAL and now - float(row.get("at") or 0) < 6 * 3600
            for row in self.seen.values()
        ) or any(self.pending.values())

    def _save(self) -> None:
        if self._store is None:
            return
        self._store.async_delay_save(lambda: {"seen": self.seen, "pending": self.pending}, 2)

    def turn_ended(self, session_id: str) -> None:
        if session_id:
            self._ended[session_id] = time.time()

    async def observe(
        self, server: str, jobs: list[dict[str, Any]], owner_of: Callable[[str], str], cards: bool = True
    ) -> int:
        """Look at one agent_jobs answer; returns how many notices were queued."""
        await self.load()
        before = {key: dict(row) for key, row in self.seen.items()}
        notices = await self.hass.async_add_executor_job(
            functools.partial(observe, jobs, self.seen, owner_of, server, cards=cards)
        )
        if not self.enabled():
            # Off: states are still remembered, so turning it on does not replay old events.
            # No notice turn will tell, so an ended job goes straight to the push (push_notify.py).
            await self._push_ended(notices)
            notices = []
        queue_notices(self.pending, notices)
        prune(self.seen)
        if notices or before != self.seen:
            self._save()
        for notice in notices:
            logger.info(
                "worker job %s of chat %s: %s (notice queued)", notice["job_id"], notice["session"], notice["state"]
            )
        return len(notices)

    async def _push_ended(self, notices: list[dict[str, Any]]) -> None:
        from .push_notify import KIND_JOB, notify_event, preview

        language = str(getattr(getattr(self.hass, "config", None), "language", "") or "en")
        for notice in notices:
            if notice.get("state") in TERMINAL:
                text = preview(notice_line(notice, language).strip("[]"))
                await notify_event(self.hass, notice["session"], KIND_JOB, text)

    def _busy(self, session_id: str) -> bool:
        from .live_turn import live_turn

        lock = ((self.hass.data.get(DOMAIN) or {}).get("locks") or {}).get(session_id)
        return bool(lock is not None and lock.locked()) or live_turn(self.hass, session_id) is not None

    def _steer_waiting_since(self, session_id: str) -> float | None:
        from .steer import QUEUED, steer_box

        box = steer_box(self.hass, session_id)
        stamps = [item.at for item in getattr(box, "items", []) if item.state == QUEUED] if box is not None else []
        return min(stamps) if stamps else None

    async def deliver(self) -> list[str]:
        """Start an automatic turn in every idle chat with notices that are due. Returns the chats."""
        if not self.loaded or not self.pending:
            return []
        if not self.enabled():
            if self.pending:
                self.pending = {}
                self._save()
            return []
        now = time.time()
        started: list[str] = []
        changed = False
        for session_id in list(self.pending):
            send, keep = ready_notices(self.pending.get(session_id) or [], self.seen, now)
            if len(send) + len(keep) != len(self.pending.get(session_id) or []):
                changed = True
            if not send:
                if keep:
                    self.pending[session_id] = keep
                else:
                    self.pending.pop(session_id, None)
                continue
            allowed = chat_may_start(
                busy=self._busy(session_id),
                now=now,
                ended_at=self._ended.get(session_id, 0.0),
                recent_auto=self._auto.get(session_id),
                steer_waiting_since=self._steer_waiting_since(session_id),
            )
            if not allowed:
                self.pending[session_id] = send + keep
                continue
            ok = await self._start(session_id, send)
            if ok is None:
                # The chat is gone: its notices with it.
                self.pending.pop(session_id, None)
                changed = True
                continue
            if not ok:
                self.pending[session_id] = send + keep
                continue
            self._auto.setdefault(session_id, []).append(now)
            self._auto[session_id] = [at for at in self._auto[session_id] if now - at < 3600]
            if keep:
                self.pending[session_id] = keep
            else:
                self.pending.pop(session_id, None)
            started.append(session_id)
            changed = True
        if changed:
            self._save()
        return started

    async def _start(self, session_id: str, notices: list[dict[str, Any]]) -> bool | None:
        from .http import start_notice_turn

        language = str(getattr(self.hass.config, "language", "") or "en")
        try:
            return await start_notice_turn(
                self.hass,
                session_id,
                notice_message(notices, language),
                notice_event(notices, language),
            )
        except Exception:  # noqa: BLE001 - the notice stays queued, the next poll tries again
            logger.warning("automatic turn for chat %s not started", session_id, exc_info=True)
            return False


def followups(hass) -> JobFollowups:
    found = hass.data.get(_DATA)
    if found is None:
        found = hass.data[_DATA] = JobFollowups(hass)
    return found


def forget(hass) -> None:
    hass.data.pop(_DATA, None)

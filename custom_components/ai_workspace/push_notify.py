"""Push notifications to the Home Assistant companion app for chats nobody is looking at (1.6.5b3).

Something happens in a chat while its user is elsewhere:

- a reply finished (a normal turn, a turn started in the background, an automatic job notice turn),
- a background worker job ended (with job notices off; with them on, the notice turn's reply tells),
- an approval card waits in the chat.

Every page that has the AI Workspace frontend loaded reports whether its document is visible
(POST /presence, a heartbeat every 15 s while visible; an entry is stale after PRESENCE_TTL),
whatever chat or Home Assistant panel it shows, plus the chat on screen, if any. While any page
of the user is visible nothing is sent: inside the app the unread dots are enough. Otherwise it
waits SETTLE_SECONDS (the user may just be coming back), looks again and then sends one
notification to the user's companion apps (mobile_app notify services of devices registered by
that user) or to the targets picked in the options. tag = ai_workspace_<chat id>: one
notification per chat, a newer one replaces it. Opening the chat clears it (message
"clear_notification" with the same tag to the same targets).

Tasks (run_task) never come here: they have their own notify target (tasks.async_notify), which
borrows chat_path, GROUP and CHANNEL for its deep link (1.6.5b14).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Callable, Iterable

from .const import DOMAIN

logger = logging.getLogger(__name__)

_DATA = f"{DOMAIN}_push"

PRESENCE_TTL = 40.0
SETTLE_SECONDS = 5.0
PREVIEW_CHARS = 100
TAG_PREFIX = "ai_workspace_"
GROUP = "ai_workspace"
CHANNEL = "AI Workspace"
CLEAR = "clear_notification"
PANEL_PATH = "/ai-workspace"
# Presence rows kept at most per user (one per open page; old tabs fall out).
MAX_CLIENTS = 20

KIND_REPLY = "reply"
KIND_JOB = "job"
KIND_APPROVAL = "approval"
KINDS = (KIND_REPLY, KIND_JOB, KIND_APPROVAL)
# Within the settle window a newer event of the same chat replaces the older one, unless it matters less.
_RANK = {KIND_REPLY: 0, KIND_JOB: 1, KIND_APPROVAL: 2}

CONF_KEYS = {
    KIND_REPLY: "push_replies",
    KIND_JOB: "push_jobs",
    KIND_APPROVAL: "push_approvals",
}


# --- pure helpers ---------------------------------------------------------------------------

_FENCE = re.compile(r"```[^\n]*\n?(.*?)```", re.S)
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_AUTOLINK = re.compile(r"<(https?://[^>\s]+)>")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_QUOTE = re.compile(r"^\s{0,3}>\s?", re.M)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.M)
_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$", re.M)
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$", re.M)
_EMPH = re.compile(r"(\*\*|__|~~|\*|_)(?=\S)(.+?)(?<=\S)\1")
_CODE = re.compile(r"`([^`]*)`")
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")


def strip_markdown(text: Any) -> str:
    """Plain text of a Markdown reply, on one line."""
    out = str(text or "")
    out = _FENCE.sub(lambda m: f" {m.group(1)} ", out)
    out = _IMAGE.sub(lambda m: m.group(1), out)
    out = _LINK.sub(lambda m: m.group(1), out)
    out = _AUTOLINK.sub(lambda m: m.group(1), out)
    out = _TABLE_SEP.sub(" ", out)
    out = _RULE.sub(" ", out)
    out = _HEADING.sub("", out)
    out = _QUOTE.sub("", out)
    out = _BULLET.sub("", out)
    out = _CODE.sub(lambda m: m.group(1), out)
    for _ in range(2):
        out = _EMPH.sub(lambda m: m.group(2), out)
    out = _HTML.sub("", out)
    out = out.replace("|", " ")
    return " ".join(out.split())


def preview(text: Any, limit: int = PREVIEW_CHARS) -> str:
    """The first ``limit`` characters of a reply as plain text; cut at a word with "…"."""
    plain = strip_markdown(text)
    if len(plain) <= limit:
        return plain
    cut = plain[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:.-") + "…"


def chat_path(session_id: str) -> str:
    """The chat's address in Home Assistant, as the page builds it (sessionPath in chat.js)."""
    return f"{PANEL_PATH}/{session_id}" if session_id else PANEL_PATH


def tag_of(session_id: str) -> str:
    return f"{TAG_PREFIX}{session_id}"


def payload(title: str, message: str, session_id: str) -> dict[str, Any]:
    """notify.mobile_app_* data: Android opens clickAction, iOS url; the tag replaces older ones."""
    path = chat_path(session_id)
    return {
        "title": str(title or CHANNEL)[:120],
        "message": str(message or "")[:400] or CHANNEL,
        "data": {
            "clickAction": path,
            "url": path,
            "tag": tag_of(session_id),
            "group": GROUP,
            "channel": CHANNEL,
        },
    }


def clear_payload(session_id: str) -> dict[str, Any]:
    return {"message": CLEAR, "data": {"tag": tag_of(session_id)}}


_WORDS = {
    "de": {"approval": "Freigabe nötig", "job": "Worker-Job", "reply": "Neue Antwort"},
    "en": {"approval": "Approval needed", "job": "Worker job", "reply": "New reply"},
}


def words(language: str) -> dict[str, str]:
    primary = str(language or "").replace("_", "-").split("-")[0].lower()
    return _WORDS.get(primary, _WORDS["en"])


def _short(value: Any, limit: int) -> str:
    return " ".join(str(value if value is not None else "").split())[:limit]


def approval_text(card: dict[str, Any], language: str = "en") -> str:
    """"Freigabe nötig: ssh root@router sh -s" for a pending approval card."""
    worker = card.get("worker") if isinstance(card.get("worker"), dict) else {}
    tool = _short(worker.get("tool"), 40)
    host = _short(worker.get("host") or worker.get("hostname"), 80)
    user = _short(worker.get("user"), 40)
    where = f"{user}@{host}" if user and host else host
    command = _short(worker.get("command"), 60)
    if where and not tool:
        tool = "ssh"
    detail = " ".join(part for part in (tool, where, command) if part)
    if not detail:
        detail = _short(card.get("message") or card.get("server"), PREVIEW_CHARS)
    head = words(language)["approval"]
    return preview(f"{head}: {detail}" if detail else head, PREVIEW_CHARS + 40)


def kind_enabled(settings: Any, kind: str) -> bool:
    """Master switch plus the switch of this kind (all on by default)."""
    if not bool(getattr(settings, "push_notify", True)):
        return False
    key = CONF_KEYS.get(kind)
    return bool(getattr(settings, key, True)) if key else False


def _slug(text: str) -> str:
    try:
        from homeassistant.util import slugify

        return slugify(text)
    except ImportError:  # pragma: no cover - outside Home Assistant (tests without it)
        return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")


def mobile_targets(entries: Iterable[Any], user_id: str, has_service: Callable[[str], bool]) -> list[str]:
    """notify services (without "notify.") of the companion apps registered by ``user_id``.

    A mobile_app config entry carries the user who registered the device and its device name;
    Home Assistant offers it as notify.mobile_app_<slugified device name>.
    """
    out: list[str] = []
    if not user_id:
        return out
    for entry in entries:
        data = getattr(entry, "data", None) or {}
        if str(data.get("user_id") or "") != user_id:
            continue
        name = str(data.get("device_name") or "").strip()
        if not name:
            continue
        service = f"mobile_app_{_slug(name)}"
        if service not in out and has_service(service):
            out.append(service)
    return out


def explicit_targets(value: Any) -> list[str]:
    """Targets picked in the options: "notify.x" or "x" -> "x"."""
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        name = str(item or "").strip()
        if name.startswith("notify."):
            name = name[len("notify."):]
        if name and name not in out:
            out.append(name)
    return out


class Presence:
    """Which pages of a user have AI Workspace loaded in a visible document (and which chat they show)."""

    def __init__(self) -> None:
        self._rows: dict[str, dict[str, dict[str, Any]]] = {}

    def report(self, user_id: str, client: str, session_id: str, visible: bool, now: float | None = None) -> None:
        if not user_id or not client:
            return
        stamp = time.monotonic() if now is None else now
        rows = self._rows.setdefault(user_id, {})
        rows[client] = {"session": session_id or "", "visible": bool(visible), "at": stamp}
        if len(rows) > MAX_CLIENTS:
            for key in sorted(rows, key=lambda k: rows[k]["at"])[: len(rows) - MAX_CLIENTS]:
                rows.pop(key, None)

    def leave(self, user_id: str, client: str) -> None:
        (self._rows.get(user_id) or {}).pop(client, None)

    def present(self, user_id: str, now: float | None = None) -> bool:
        """Some page of the user is visible with AI Workspace loaded, reported so lately (any chat, any panel)."""
        if not user_id:
            return False
        stamp = time.monotonic() if now is None else now
        for row in (self._rows.get(user_id) or {}).values():
            if row["visible"] and stamp - row["at"] < PRESENCE_TTL:
                return True
        return False

    def prune(self, now: float | None = None) -> None:
        stamp = time.monotonic() if now is None else now
        for user_id in list(self._rows):
            rows = self._rows[user_id]
            for client in [key for key, row in rows.items() if stamp - row["at"] >= PRESENCE_TTL * 4]:
                rows.pop(client, None)
            if not rows:
                self._rows.pop(user_id, None)


# --- the notifier ---------------------------------------------------------------------------


class PushNotifier:
    def __init__(self, hass, settle: float = SETTLE_SECONDS) -> None:
        self.hass = hass
        self.settle = settle
        self.presence = Presence()
        # (user, chat) -> the event waiting out the settle time.
        self._waiting: dict[tuple[str, str], dict[str, Any]] = {}
        self._tasks: dict[tuple[str, str], asyncio.Task] = {}
        # (user, chat) -> the targets a notification went to (for clearing it).
        self.sent: dict[tuple[str, str], list[str]] = {}

    # settings and lookups
    def _settings(self) -> Any:
        return (self.hass.data.get(DOMAIN) or {}).get("settings")

    def _store(self) -> Any:
        return (self.hass.data.get(DOMAIN) or {}).get("store")

    def _language(self) -> str:
        return str(getattr(self.hass.config, "language", "") or "en")

    def targets(self, user_id: str) -> list[str]:
        has = lambda name: self.hass.services.has_service("notify", name)  # noqa: E731
        picked = explicit_targets(getattr(self._settings(), "push_targets", ()))
        if picked:
            return [name for name in picked if has(name)]
        entries = self.hass.config_entries.async_entries("mobile_app")
        return mobile_targets(entries, user_id, has)

    async def _owner(self, session_id: str) -> str:
        store = self._store()
        if store is None:
            return ""
        return str(await self.hass.async_add_executor_job(store.session_owner, session_id) or "")

    async def _title(self, session_id: str) -> str:
        store = self._store()
        if store is None:
            return CHANNEL
        titles = await self.hass.async_add_executor_job(store.session_titles, [session_id])
        return str((titles or {}).get(session_id) or "").strip() or CHANNEL

    # events
    async def event(self, session_id: str, kind: str, text: str, user_id: str = "") -> bool:
        """Something happened in a chat: notify its user after the settle time unless AI Workspace is on their screen.

        Returns True when a notification is scheduled.
        """
        if not session_id or kind not in KINDS or not kind_enabled(self._settings(), kind):
            return False
        user = user_id or await self._owner(session_id)
        if not user:
            return False
        if self.presence.present(user):
            return False
        key = (user, session_id)
        old = self._waiting.get(key)
        if old is not None and _RANK[old["kind"]] > _RANK[kind]:
            return True
        self._waiting[key] = {"kind": kind, "text": str(text or "")}
        task = self._tasks.get(key)
        if task is None or task.done():
            self._tasks[key] = self.hass.async_create_background_task(
                self._later(key), f"{DOMAIN} push {session_id}"
            )
        return True

    async def _later(self, key: tuple[str, str]) -> None:
        try:
            await asyncio.sleep(self.settle)
            await self.flush(key)
        finally:
            if self._tasks.get(key) is asyncio.current_task():
                self._tasks.pop(key, None)

    async def flush(self, key: tuple[str, str]) -> bool:
        """Send the waiting event of (user, chat) now, unless a page of the user became visible meanwhile."""
        waiting = self._waiting.pop(key, None)
        if waiting is None:
            return False
        user, session_id = key
        if self.presence.present(user):
            return False
        if not kind_enabled(self._settings(), waiting["kind"]):
            return False
        targets = self.targets(user)
        if not targets:
            logger.debug("push for chat %s: no companion app of user %s", session_id, user)
            return False
        message = waiting["text"] or words(self._language())["reply"]
        data = payload(await self._title(session_id), message, session_id)
        done: list[str] = []
        for service in targets:
            try:
                await self.hass.services.async_call("notify", service, data, blocking=False)
                done.append(service)
            except Exception as exc:  # noqa: BLE001 - one broken device must not stop the others
                logger.warning("push to notify.%s failed: %s", service, exc)
        if done:
            known = self.sent.setdefault(key, [])
            known.extend(name for name in done if name not in known)
            logger.info("push for chat %s (%s) to %s", session_id, waiting["kind"], ", ".join(done))
        return bool(done)

    async def seen(self, user_id: str, session_id: str) -> bool:
        """The user opened the chat: drop what waits for it and clear its notification."""
        key = (user_id, session_id)
        self._waiting.pop(key, None)
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
        targets = self.sent.pop(key, None)
        if not targets:
            return False
        for service in targets:
            try:
                await self.hass.services.async_call("notify", service, clear_payload(session_id), blocking=False)
            except Exception as exc:  # noqa: BLE001
                logger.debug("clearing push on notify.%s failed: %s", service, exc)
        return True

    async def report(self, user_id: str, client: str, session_id: str, visible: bool) -> None:
        """A page's heartbeat (visible = document visible); the chat on screen clears its notification."""
        self.presence.report(user_id, client, session_id, visible)
        self.presence.prune()
        if visible and session_id:
            await self.seen(user_id, session_id)

    def stop(self) -> None:
        for task in self._tasks.values():
            if not task.done():
                task.cancel()
        self._tasks.clear()
        self._waiting.clear()


def notifier(hass) -> PushNotifier | None:
    return hass.data.get(_DATA) if isinstance(getattr(hass, "data", None), dict) else None


def start(hass) -> PushNotifier:
    found = hass.data.get(_DATA)
    if found is None:
        found = hass.data[_DATA] = PushNotifier(hass)
    return found


def stop(hass) -> None:
    found = hass.data.pop(_DATA, None)
    if found is not None:
        found.stop()


async def notify_event(hass, session_id: str, kind: str, text: str, user_id: str = "") -> bool:
    """Hook for the chat, the approvals and the job notices; never raises."""
    found = notifier(hass)
    if found is None:
        return False
    try:
        return await found.event(session_id, kind, text, user_id)
    except Exception:  # noqa: BLE001 - a notification never breaks a turn or a card
        logger.debug("push for chat %s not scheduled", session_id, exc_info=True)
        return False


def reply_kind(notice: Any) -> str:
    """Which switch a finished turn's reply falls under: a job notice turn is a job result
    (or an approval, when every notice of it is one); anything else is a reply."""
    if not isinstance(notice, dict) or notice.get("type") != "job_notice":
        return KIND_REPLY
    jobs = [job for job in notice.get("jobs") or [] if isinstance(job, dict)]
    if jobs and all(str(job.get("state") or "") == "input_required" for job in jobs):
        return KIND_APPROVAL
    return KIND_JOB


def notice_text(notice: Any) -> str:
    """Short text of a job notice (used when its turn produced no reply)."""
    if not isinstance(notice, dict):
        return ""
    return "; ".join(str(job.get("text") or "") for job in notice.get("jobs") or [] if isinstance(job, dict))

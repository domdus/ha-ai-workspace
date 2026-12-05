"""Steering: a message sent while a reply runs goes into that reply, at its next safe point.

Setting "Messages while a reply runs" (busy_input): ``queue`` keeps today's behaviour (the
browser queues the message and sends it after the reply). ``steer`` hands it to the server:

- Cloud agents (our own tool loop, api_provider.py): the message waits here as *pending* and the
  loop takes it after the current tool step, before the next model call. A running tool call is
  never interrupted and nothing of the turn is thrown away: the message is only appended.
- Runtime agents (Claude SDK, Codex, Cursor): the message is *forwarded* to the Runtime, which
  hands it to the engine's own steering (streaming input, ``turn/steer``, ``run.steer``).

A message the turn could not take (the reply ended first, or the engine refused it) becomes
*queued*: it stays here until a page sends it as the chat's next message (``steer_id`` on the
chat request claims it exactly once) or the user removes it. Every step moves an item out of one
state in a single synchronous call, so no message is delivered twice or dropped.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .const import DOMAIN

BUSY_QUEUE = "queue"
BUSY_STEER = "steer"
BUSY_MODES = (BUSY_QUEUE, BUSY_STEER)
DEFAULT_BUSY = BUSY_QUEUE

# Waiting for the next safe point of the running turn (cloud agents).
PENDING = "pending"
# Handed to the Runtime; its answer decides between delivered and queued.
FORWARDING = "forwarding"
# The turn could not take it: the chat's next message, sent by a page.
QUEUED = "queued"

# How the running turn takes a steer message.
KIND_BOUNDARY = "boundary"
KIND_FORWARD = "forward"

MAX_ITEMS = 10
MAX_CHARS = 20000
# A queued message nobody came back for in a day is dropped with the rest of the box.
_KEEP_SECONDS = 24 * 3600

_STORE = f"{DOMAIN}_steers"


def busy_mode_of(value: Any) -> str:
    key = str(value or "").strip().lower()
    return key if key in BUSY_MODES else DEFAULT_BUSY


@dataclass
class SteerItem:
    text: str
    state: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    at: float = field(default_factory=time.time)

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text, "state": self.state}


class SteerBox:
    """The steer messages of one chat that were not delivered yet."""

    def __init__(self) -> None:
        self.items: list[SteerItem] = []

    def __len__(self) -> int:
        return len(self.items)

    def add(self, text: str, state: str = PENDING) -> SteerItem | None:
        self._expire()
        if len(self.items) >= MAX_ITEMS:
            return None
        item = SteerItem(text=text, state=state)
        self.items.append(item)
        return item

    def take_pending(self) -> list[SteerItem]:
        """The running turn takes every pending message (they are delivered from here on)."""
        taken = [item for item in self.items if item.state == PENDING]
        if taken:
            self.items = [item for item in self.items if item.state != PENDING]
        return taken

    def release(self) -> list[SteerItem]:
        """The turn ended: what it did not take becomes the chat's next message."""
        moved = []
        for item in self.items:
            if item.state == PENDING:
                item.state = QUEUED
                moved.append(item)
        return moved

    def settle(self, item_id: str, injected: bool) -> SteerItem | None:
        """The Runtime answered a forwarded message: delivered (out of the box) or queued."""
        for item in self.items:
            if item.id == item_id and item.state == FORWARDING:
                if injected:
                    self.items.remove(item)
                else:
                    item.state = QUEUED
                return item
        return None

    def claim(self, item_id: str) -> SteerItem | None:
        """A page sends a queued message as the next chat message: only one page gets it."""
        for item in self.items:
            if item.id == item_id and item.state == QUEUED:
                self.items.remove(item)
                return item
        return None

    def put_back(self, item: SteerItem) -> None:
        """The claimed message could not be sent after all: first in line again."""
        item.state = QUEUED
        if all(other.id != item.id for other in self.items):
            self.items.insert(0, item)

    def drop(self, item_id: str) -> SteerItem | None:
        """The user removed it. A message on its way to the Runtime can no longer be taken back."""
        for item in self.items:
            if item.id == item_id and item.state in {PENDING, QUEUED}:
                self.items.remove(item)
                return item
        return None

    def listing(self) -> list[dict[str, Any]]:
        self._expire()
        return [item.public() for item in self.items]

    def _expire(self) -> None:
        cutoff = time.time() - _KEEP_SECONDS
        self.items = [item for item in self.items if item.at >= cutoff or item.state != QUEUED]


def _boxes(hass) -> dict[str, SteerBox]:
    return hass.data.setdefault(_STORE, {})


def steer_box(hass, session_id: str, create: bool = False) -> SteerBox | None:
    boxes = _boxes(hass)
    box = boxes.get(session_id)
    if box is None and create:
        box = boxes[session_id] = SteerBox()
    return box


def forget_steers(hass, session_id: str) -> None:
    """The chat was deleted."""
    _boxes(hass).pop(session_id, None)


def tidy_box(hass, session_id: str) -> None:
    box = _boxes(hass).get(session_id)
    if box is not None and not len(box):
        _boxes(hass).pop(session_id, None)


# Characters of reply text kept with a steered message to find its place in the stored reply.
STEER_ANCHOR = 60


def steer_event(item: SteerItem, state: str) -> dict[str, Any]:
    return {"type": "steer", "id": item.id, "text": item.text, "state": state}


def stored_events(item: SteerItem, at: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Kept with the stored user message, so the chat shows it as steered in after a reload.

    ``at`` is where the running reply was when the agent took it: ``chars`` of reply text,
    ``tools`` tool steps so far and ``before``, the last characters of that text. The chat splits the reply there (text and steps before it above
    the message, the rest below). Older messages have no position and stay above the reply.
    """
    mark: dict[str, Any] = {"type": "steer", "id": item.id}
    if at is not None:
        mark["at"] = {"chars": max(0, int(at.get("chars") or 0)), "tools": max(0, int(at.get("tools") or 0))}
        before = str(at.get("before") or "")[-STEER_ANCHOR:]
        if before:
            mark["at"]["before"] = before
    return [mark]


# ---- the running turn's side ---------------------------------------------------------------------


class SteerTap:
    """What the agent code of a running chat turn sees (set per turn in a context variable).

    ``ready()``: this turn can take steer messages at its tool boundaries (cloud loop).
    ``forward_ready(fn)``: this turn hands them to the Runtime (``fn(id, text) -> bool``).
    ``take()``: the pending messages, delivered from here on.

    Only the turn's own task may use it: a tool call runs in a task of its own that inherits the
    context, and an agent started from there must not take this chat's messages.
    """

    def __init__(self, hass, session_id: str, live: Any) -> None:
        self.hass = hass
        self.session_id = session_id
        self.live = live
        self.task = _current_task()

    def _mine(self) -> bool:
        return self.task is None or _current_task() is self.task

    def ready(self) -> None:
        if not self._mine():
            return
        self.live.steer_kind = KIND_BOUNDARY
        self.live.steer_forward = None

    def forward_ready(self, forward: Callable[[str, str], Awaitable[bool]]) -> None:
        if not self._mine():
            return
        self.live.steer_kind = KIND_FORWARD
        self.live.steer_forward = forward

    def off(self) -> None:
        if not self._mine():
            return
        self.live.steer_kind = ""
        self.live.steer_forward = None

    def take(self) -> list[SteerItem]:
        if not self._mine() or getattr(self.live, "steer_kind", "") != KIND_BOUNDARY:
            return []
        box = steer_box(self.hass, self.session_id)
        return box.take_pending() if box is not None else []


def _current_task():
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


_TAP: ContextVar[SteerTap | None] = ContextVar("ai_workspace_steer_tap", default=None)


def set_tap(tap: SteerTap | None):
    return _TAP.set(tap)


def reset_tap(token) -> None:
    try:
        _TAP.reset(token)
    except ValueError:
        _TAP.set(None)


def current_tap() -> SteerTap | None:
    return _TAP.get()


def steer_ready() -> None:
    tap = _TAP.get()
    if tap is not None:
        tap.ready()


def steer_off() -> None:
    tap = _TAP.get()
    if tap is not None:
        tap.off()


def take_steers() -> list[SteerItem]:
    """Pending steer messages of the chat turn running in this task ([] outside a chat turn)."""
    tap = _TAP.get()
    return tap.take() if tap is not None else []


__all__ = [
    "BUSY_MODES",
    "BUSY_QUEUE",
    "BUSY_STEER",
    "DEFAULT_BUSY",
    "FORWARDING",
    "KIND_BOUNDARY",
    "KIND_FORWARD",
    "PENDING",
    "QUEUED",
    "SteerBox",
    "SteerItem",
    "SteerTap",
    "busy_mode_of",
    "steer_box",
    "steer_event",
    "steer_ready",
    "take_steers",
]

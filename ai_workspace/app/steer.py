"""Steering on the Runtime: a message for a chat turn that is still running.

Home Assistant posts it to ``/api/sessions/{id}/steer`` with an id. The running turn of that chat
registered a ``steer(text) -> bool`` here; it hands the text to the engine's own steering
(Claude Code streaming input, Codex ``turn/steer``, Cursor ``run.steer``). The engine takes it at
its next safe point; the running turn is never interrupted.

The answer is ``injected`` (the engine has it) or ``queue`` (no turn runs, or the engine refused:
Home Assistant queues it as the chat's next message). The answer per id is remembered, so a
repeated request (after a dropped connection) gets the same answer and never delivers twice.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

INJECTED = "injected"
QUEUE = "queue"
STEER_READY = {"type": "steer_ready"}
# One engine call; past it the message is queued instead.
STEER_SECONDS = 30
_REMEMBER = 200
MAX_CHARS = 20000

Steerer = Callable[[str], Awaitable[bool]]


class SteerHub:
    def __init__(self) -> None:
        self._turns: dict[str, Steerer] = {}
        self._answers: OrderedDict[str, asyncio.Future] = OrderedDict()

    def open(self, session_id: str, steer: Steerer) -> None:
        self._turns[str(session_id)] = steer

    def close(self, session_id: str, steer: Steerer | None = None) -> None:
        key = str(session_id)
        if steer is None or self._turns.get(key) is steer:
            self._turns.pop(key, None)

    def running(self, session_id: str) -> bool:
        return str(session_id) in self._turns

    async def steer(self, session_id: str, steer_id: str, text: str) -> str:
        key = str(steer_id or "").strip()
        if key and key in self._answers:
            return await asyncio.shield(self._answers[key])
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        if key:
            self._answers[key] = future
            while len(self._answers) > _REMEMBER:
                self._answers.popitem(last=False)
        state = QUEUE
        try:
            steerer = self._turns.get(str(session_id))
            if steerer is not None and str(text or "").strip():
                try:
                    state = INJECTED if await asyncio.wait_for(steerer(str(text)), STEER_SECONDS) else QUEUE
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.info("steer not taken session=%s", session_id, exc_info=True)
                    state = QUEUE
        finally:
            if not future.done():
                future.set_result(state)
        return state


def steer_hub(runtime: Any) -> SteerHub | None:
    """The hub on the Runtime object every engine shares (None in tests without one)."""
    if runtime is None:
        return None
    hub = getattr(runtime, "steers", None)
    if isinstance(hub, SteerHub):
        return hub
    try:
        hub = SteerHub()
        setattr(runtime, "steers", hub)
    except Exception:
        return None
    return hub


__all__ = ["INJECTED", "QUEUE", "STEER_READY", "SteerHub", "steer_hub"]

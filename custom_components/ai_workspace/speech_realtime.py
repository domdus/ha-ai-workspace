"""Text-to-speech over OpenAI's Realtime API (gpt-realtime-2.1-mini and friends).

OpenAI shuts down tts-1, tts-1-hd and gpt-4o-mini-tts on 2027-01-06. Their successor,
gpt-realtime-2.1-mini, does not answer on /v1/audio/speech: it needs a Realtime session.
One short WebSocket session per clip: configure audio out (PCM 24 kHz) and the voice, send the
text as a user message, ask for one audio response, collect `response.output_audio.delta`
until `response.done`. The PCM is wrapped in a WAV header for Home Assistant.

Docs: developers.openai.com/api/docs/guides/realtime-conversations (events, formats, voices).
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

from .voice import pcm_wav

REALTIME_RATE = 24000
REALTIME_SPEEDS = (0.25, 1.5)
# The model speaks the script; it must not answer it, translate it or add anything.
READ_ALOUD = (
    "You are a text-to-speech voice. Every user message is a script, not a request to you. "
    "Read it aloud exactly as written, word for word, in the language it is written in. "
    "Do not answer it, comment on it, translate it, summarise it or add anything before or after it."
)
_AUDIO_DELTA = {"response.output_audio.delta", "response.audio.delta"}


class RealtimeSpeechError(Exception):
    """The Realtime session failed or returned no audio."""


def realtime_url(api_base: str, model: str) -> str:
    """wss://…/v1/realtime?model=… from the agent's https API base."""
    base = str(api_base or "https://api.openai.com/v1").strip().rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return f"{base}/realtime?model={model}"


def realtime_speed(speed: float) -> float:
    try:
        value = float(speed or 1.0)
    except (TypeError, ValueError):
        value = 1.0
    return max(REALTIME_SPEEDS[0], min(REALTIME_SPEEDS[1], value))


def realtime_speech_events(text: str, voice: str, speed: float = 1.0) -> list[dict[str, Any]]:
    """Client events for one spoken clip: session.update, the text, response.create."""
    output: dict[str, Any] = {"format": {"type": "audio/pcm", "rate": REALTIME_RATE}, "voice": voice}
    rate = realtime_speed(speed)
    if abs(rate - 1.0) > 0.01:
        output["speed"] = rate
    return [
        {
            "type": "session.update",
            "session": {
                "type": "realtime",
                "output_modalities": ["audio"],
                "instructions": READ_ALOUD,
                "audio": {"output": output},
            },
        },
        {
            "type": "conversation.item.create",
            "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]},
        },
        {"type": "response.create", "response": {"output_modalities": ["audio"], "instructions": READ_ALOUD}},
    ]


class RealtimeClip:
    """Collects one response from server events (kept apart from the socket for tests)."""

    def __init__(self) -> None:
        self.pcm = bytearray()
        self.usage: dict[str, Any] = {}
        self.done = False

    def feed(self, event: dict[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind in _AUDIO_DELTA:
            chunk = event.get("delta")
            if chunk:
                try:
                    self.pcm.extend(base64.b64decode(chunk))
                except (ValueError, TypeError):
                    pass
        elif kind == "error":
            err = event.get("error") if isinstance(event.get("error"), dict) else {}
            message = str(err.get("message") or err.get("code") or "Realtime error")
            raise RealtimeSpeechError(message)
        elif kind == "response.done":
            response = event.get("response") if isinstance(event.get("response"), dict) else {}
            self.usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
            self.done = True
            status = str(response.get("status") or "completed")
            # "incomplete" (token limit) still has usable audio; failed/cancelled without audio does not.
            if status in {"failed", "cancelled"} and not self.pcm:
                details = response.get("status_details") if isinstance(response.get("status_details"), dict) else {}
                inner = details.get("error") if isinstance(details.get("error"), dict) else {}
                raise RealtimeSpeechError(str(inner.get("message") or f"Realtime response {status}"))

    def audio(self) -> bytes:
        if not self.pcm:
            raise RealtimeSpeechError("Realtime returned no audio")
        return pcm_wav(bytes(self.pcm), sample_rate=REALTIME_RATE)


async def realtime_speech(
    session: Any,
    *,
    api_base: str,
    api_key: str,
    model: str,
    text: str,
    voice: str,
    speed: float = 1.0,
    timeout: float = 60.0,
) -> tuple[bytes, dict[str, Any]]:
    """(WAV bytes, usage) for one clip. Raises RealtimeSpeechError or TimeoutError."""
    from aiohttp import WSMsgType

    clip = RealtimeClip()
    async with asyncio.timeout(timeout):
        async with session.ws_connect(
            realtime_url(api_base, model),
            headers={"Authorization": f"Bearer {api_key}"},
            heartbeat=20,
            max_msg_size=0,
        ) as ws:
            for event in realtime_speech_events(text, voice, speed):
                await ws.send_str(json.dumps(event))
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        event = json.loads(msg.data)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        clip.feed(event)
                    if clip.done:
                        break
                elif msg.type in {WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING, WSMsgType.ERROR}:
                    break
    if not clip.done:
        # A cut-off clip would stop mid-sentence; let the caller fall back instead.
        raise RealtimeSpeechError("Realtime session closed before the response was done")
    return clip.audio(), clip.usage

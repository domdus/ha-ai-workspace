"""Text-to-speech from an agent key, for Assist pipelines and the overlay."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from aiohttp import ClientTimeout
from homeassistant.components import tts
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .agents import Agent, entry_agents
from .const import (
    API_GEMINI,
    API_OPENROUTER,
    API_XAI,
    DOMAIN,
    TTS_FALLBACK_MODEL,
    TTS_LANGUAGES,
    default_api_base,
    default_tts_model,
    default_tts_voice,
    gemini_generate_content_headers,
    gemini_generate_content_url,
    is_realtime_tts,
    speech_voice,
    tts_audio_format,
    tts_voices,
)
from .voice import (
    gemini_inline_audio,
    gemini_speech_payload,
    match_speech_language,
    speech_text,
    xai_speech_payload,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


def tts_fallback_model(provider: str, model: str) -> str:
    """/audio/speech model for a Realtime voice that fails, until that model shuts down (2027-01-06)."""
    from .model_lifecycle import RETIRED, status

    fallback = TTS_FALLBACK_MODEL.get(str(provider or ""), "")
    if not fallback or fallback == str(model or "").strip() or status(fallback) == RETIRED:
        return ""
    return fallback


def _agent_device_active(hass: HomeAssistant, entry_id: str, subentry_id: str | None) -> bool:
    if not subentry_id:
        return True
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry_id):
        if device.config_subentry_id != subentry_id:
            continue
        return device.disabled_by is None
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One TTS entity per agent that has Text-to-speech on."""
    from .assist_pipelines import async_prune_voice_entities, async_refresh_assist_pipelines

    keep: set[str] = set()
    wanted = 0
    for agent in entry_agents(entry):
        if not agent.assist_tts or not agent.api_key:
            continue
        keep.add(f"{agent.id}-tts")
        if not _agent_device_active(hass, entry.entry_id, agent.subentry_id):
            continue
        async_add_entities(
            [AiWorkspaceTTSEntity(entry, agent)],
            config_subentry_id=agent.subentry_id or None,
        )
        wanted += 1
    await async_prune_voice_entities(hass, entry.entry_id, "tts", keep)
    _LOGGER.info("Exposing %s text-to-speech engine(s)", wanted)
    await async_refresh_assist_pipelines(hass)


class AiWorkspaceTTSEntity(tts.TextToSpeechEntity):
    """Speak Assist and overlay replies with the same API key as the chat agent."""

    _attr_icon = "mdi:speaker"
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "text_to_speech"
    _attr_supported_options = [getattr(tts, "ATTR_VOICE", "voice")]

    @property
    def supported_languages(self) -> list[str]:
        return list(TTS_LANGUAGES)

    @property
    def default_language(self) -> str:
        hass_lang = str(getattr(getattr(self.hass, "config", None), "language", "") or "en")
        return match_speech_language(hass_lang, TTS_LANGUAGES, "en")

    def __init__(self, entry: ConfigEntry, agent: Agent) -> None:
        self._entry = entry
        self._agent_id = agent.id
        self._provider = agent.provider
        self._api_key = agent.api_key
        self._api_base = agent.api_base
        self._tts_model = agent.tts_model or default_tts_model(agent.provider)
        self._tts_voice = speech_voice(
            agent.provider,
            self._tts_model,
            agent.tts_voice or default_tts_voice(agent.provider, self._tts_model),
        )
        self._tts_speed = float(agent.tts_speed or 1.0)
        self.id = agent.id
        self.title = agent.title
        self.kind = agent.provider
        self._attr_unique_id = f"{agent.id}-tts"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"agent:{agent.id}")},
            name=agent.title or entry.title or "AI Workspace",
            manufacturer="AI Workspace",
            model="Agent",
            entry_type=dr.DeviceEntryType.SERVICE,
        )
        voice_cls = getattr(tts, "Voice", None)
        self._voices = (
            [voice_cls(voice, voice) for voice in tts_voices(agent.provider, self._tts_model)] if voice_cls else []
        )

    @property
    def default_options(self) -> Mapping[str, Any]:
        return {getattr(tts, "ATTR_VOICE", "voice"): self._tts_voice}

    @callback
    def async_get_supported_voices(self, language: str) -> list:
        del language
        return list(self._voices)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        from .assist_pipelines import async_refresh_assist_pipelines

        await async_refresh_assist_pipelines(self.hass)

    def _base(self) -> str:
        return (self._api_base or default_api_base(self._provider) or "https://api.openai.com/v1").rstrip("/")

    def _headers(self) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        if self._provider == API_GEMINI:
            headers["x-goog-api-key"] = self._api_key
        if self._provider == API_OPENROUTER:
            headers["HTTP-Referer"] = "https://github.com/domdus/ha-ai-workspace"
            headers["X-Title"] = "AI Workspace"
        return headers

    async def _record_usage(self, *, text: str, model: str, usage=None) -> None:
        try:
            from .usage_record import record_tts_usage

            provider = ((self.hass.data.get(DOMAIN) or {}).get("providers") or {}).get(self._agent_id) or self
            await record_tts_usage(
                self.hass,
                text=text,
                model=model,
                provider=provider,
                usage=usage,
            )
        except Exception:
            _LOGGER.debug("tts usage not recorded", exc_info=True)

    async def _synthesize_gemini(self, text: str, voice: str, language: str) -> bytes:
        from .usage_cost import parse_usage

        model = self._tts_model or default_tts_model(API_GEMINI)
        url = gemini_generate_content_url(self._api_base, model)
        session = async_get_clientsession(self.hass)
        status = 0
        raw = b""
        try:
            for plain in (False, True):
                payload = gemini_speech_payload(text, voice, language, self._tts_speed, plain=plain)
                async with session.post(
                    url,
                    json=payload,
                    headers=gemini_generate_content_headers(self._api_key),
                    timeout=ClientTimeout(total=45, sock_connect=10),
                ) as resp:
                    raw = await resp.read()
                    status = resp.status
                # 400: the model may refuse languageCode or the style hint; try once without them.
                if status != 400:
                    break
        except TimeoutError as err:
            raise HomeAssistantError("Text-to-speech timed out.") from err
        if status >= 400:
            detail = raw.decode("utf-8", errors="replace")[:300]
            _LOGGER.warning("Text-to-speech HTTP %s: %s", status, detail)
            raise HomeAssistantError(f"Text-to-speech HTTP {status}")
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError as err:
            raise HomeAssistantError("Text-to-speech returned no audio.") from err
        audio = gemini_inline_audio(data if isinstance(data, dict) else {})
        if not audio:
            raise HomeAssistantError("Text-to-speech returned no audio.")
        piece = parse_usage(data, model=model) if isinstance(data, dict) else None
        await self._record_usage(text=text, model=model, usage=piece)
        return audio

    async def _synthesize_xai(self, text: str, voice: str, language: str) -> bytes:
        """xAI POST /v1/tts: raw MP3 back, billed per input character."""
        payload = xai_speech_payload(text, voice, language, self._tts_speed)
        session = async_get_clientsession(self.hass)
        try:
            async with session.post(
                f"{self._base()}/tts",
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=ClientTimeout(total=45, sock_connect=10),
            ) as resp:
                body = await resp.read()
                kind = str(resp.headers.get("Content-Type") or "")
                if resp.status >= 400:
                    detail = body.decode("utf-8", errors="replace")[:300]
                    _LOGGER.warning("Text-to-speech HTTP %s: %s", resp.status, detail)
                    raise HomeAssistantError(f"Text-to-speech HTTP {resp.status}")
        except TimeoutError as err:
            raise HomeAssistantError("Text-to-speech timed out.") from err
        if "json" in kind:
            import base64

            try:
                data = json.loads(body.decode("utf-8"))
                body = base64.b64decode(str(data.get("audio") or "")) if isinstance(data, dict) else b""
            except ValueError as err:
                raise HomeAssistantError("Text-to-speech returned no audio.") from err
        if not body:
            raise HomeAssistantError("Text-to-speech returned no audio.")
        await self._record_usage(text=payload["text"], model=default_tts_model(API_XAI))
        return body

    async def _synthesize_realtime(self, text: str, voice: str, model: str) -> bytes:
        """OpenAI Realtime voice (gpt-realtime-2.1-mini): WAV from one short WebSocket session."""
        from .speech_realtime import realtime_speech
        from .usage_cost import realtime_speech_usage

        audio, usage = await realtime_speech(
            async_get_clientsession(self.hass),
            api_base=self._base(),
            api_key=self._api_key,
            model=model,
            text=text,
            voice=speech_voice(self._provider, model, voice),
            speed=self._tts_speed,
        )
        await self._record_usage(text=text, model=model, usage=realtime_speech_usage(usage, model, text))
        return audio

    async def _synthesize(self, message: str, voice: str, fmt: str = "mp3", model: str = "") -> bytes:
        text = speech_text(message)
        if not text:
            return b""
        model = model or self._tts_model or default_tts_model(self._provider)
        payload = {
            "model": model,
            "input": text,
            "voice": speech_voice(self._provider, model, voice or self._tts_voice) or default_tts_voice(self._provider, model),
            "response_format": fmt,
        }
        speed = float(self._tts_speed or 1.0)
        if self._provider != API_OPENROUTER:
            payload["speed"] = max(0.25, min(4.0, speed))
        elif abs(speed - 1.0) > 0.01 and not model.lower().startswith("google/"):
            # OpenRouter: the range depends on the model (Gemini none, ElevenLabs 0.7-1.2, xAI 0.7-1.5).
            payload["speed"] = max(0.7, min(1.2, speed))
        session = async_get_clientsession(self.hass)
        try:
            async with session.post(
                f"{self._base()}/audio/speech",
                json=payload,
                headers=self._headers(),
                timeout=ClientTimeout(total=45, sock_connect=10),
            ) as resp:
                body = await resp.read()
                if resp.status >= 400:
                    from .model_lifecycle import with_gone_hint

                    detail = body.decode("utf-8", errors="replace")[:300]
                    _LOGGER.warning(
                        "Text-to-speech (%s) HTTP %s: %s", model, resp.status, with_gone_hint(model, resp.status, detail)
                    )
                    raise HomeAssistantError(f"Text-to-speech HTTP {resp.status}")
        except TimeoutError as err:
            raise HomeAssistantError("Text-to-speech timed out.") from err
        if not body:
            raise HomeAssistantError("Text-to-speech returned no audio.")
        await self._record_usage(text=text, model=model)
        return body

    async def _synthesize_openai(self, message: str, voice: str) -> tuple[str, bytes]:
        """(extension, audio) for OpenAI, OpenRouter and custom servers.

        A Realtime voice that fails falls back to /audio/speech while gpt-4o-mini-tts still runs,
        so read-aloud keeps working when the Realtime session is refused (network, plan, region).
        """
        model = self._tts_model or default_tts_model(self._provider)
        if not is_realtime_tts(model) or self._provider == API_OPENROUTER:
            fmt = tts_audio_format(self._provider, model)
            return fmt, await self._synthesize(message, voice, fmt, model)
        text = speech_text(message)
        if not text:
            raise HomeAssistantError("Text-to-speech returned no audio.")
        try:
            return "wav", await self._synthesize_realtime(text, voice, model)
        except Exception as err:  # noqa: BLE001 - any Realtime failure may fall back
            fallback = tts_fallback_model(self._provider, model)
            if not fallback:
                _LOGGER.warning("Text-to-speech (%s, Realtime) failed: %s", model, err)
                raise HomeAssistantError(f"Text-to-speech failed: {err}") from err
            _LOGGER.warning("Text-to-speech (%s, Realtime) failed: %s; using %s", model, err, fallback)
            return "mp3", await self._synthesize(message, voice, "mp3", fallback)

    def _voice_from(self, options: dict[str, Any]) -> str:
        """The voice for this request, in the model's spelling; the model's default when unknown."""
        key = getattr(tts, "ATTR_VOICE", "voice")
        fallback = self._tts_voice or default_tts_voice(self._provider, self._tts_model)
        voice = str(options.get(key) or fallback).strip()
        return speech_voice(self._provider, self._tts_model, voice) or fallback

    async def async_get_tts_audio(self, message: str, language: str, options: dict[str, Any]) -> tts.TtsAudioType:
        voice = self._voice_from(options)
        try:
            if self._provider == API_GEMINI:
                spoken = speech_text(message)
                if not spoken:
                    raise HomeAssistantError("Text-to-speech returned no audio.")
                audio = await self._synthesize_gemini(spoken, voice, language)
                ext = "wav"
            elif self._provider == API_XAI:
                spoken = speech_text(message)
                if not spoken:
                    raise HomeAssistantError("Text-to-speech returned no audio.")
                audio = await self._synthesize_xai(spoken, voice, language)
                ext = "mp3"
            else:
                ext, audio = await self._synthesize_openai(message, voice)
        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.exception("Text-to-speech failed")
            raise HomeAssistantError(str(err) or "Text-to-speech failed") from err
        if not audio:
            raise HomeAssistantError("Text-to-speech returned no audio.")
        return ext, audio

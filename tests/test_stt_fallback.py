"""Dictation fallback: browser dictation set, browser cannot dictate (Brave) -> HA STT engine.

Covers picking the fallback engine (local Wyoming/Whisper first), the option in the form,
and the audio the HA engine gets: 16 kHz, 16-bit mono raw PCM with matching metadata.
"""

from __future__ import annotations

import asyncio
import io
import json
import math
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from homeassistant.components import stt

from custom_components.ai_workspace import voice
from custom_components.ai_workspace.const import CONF_STT_FALLBACK, STT_FALLBACK_AUTO, STT_FALLBACK_NONE

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "ai_workspace"

ROWS = [
    ("stt.home_assistant_cloud", "Home Assistant Cloud", "cloud"),
    ("stt.openai_speech_to_text", "OpenAI Speech to text", "ai_workspace"),
    ("stt.faster_whisper", "faster-whisper", "wyoming"),
]


def _wav(rate: int, channels: int = 1, seconds: float = 0.5, width: int = 2) -> bytes:
    frames = int(rate * seconds)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        data = bytearray()
        for i in range(frames):
            value = int(8000 * math.sin(2 * math.pi * 440 * i / rate))
            for _ in range(channels):
                data += value.to_bytes(2, "little", signed=True)
        handle.writeframes(bytes(data))
    return buf.getvalue()


class FakeStates:
    def __init__(self, states: dict[str, tuple[str, dict]]) -> None:
        self._states = states

    def get(self, entity_id: str):
        found = self._states.get(entity_id)
        if found is None:
            return None
        return SimpleNamespace(state=found[0], attributes=found[1])


class FakeHass:
    def __init__(self, states: dict | None = None) -> None:
        self.states = FakeStates(states or {})
        self.config = SimpleNamespace(language="de")
        self.data: dict = {}

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


# -- picking the engine ---------------------------------------------------------------------


def test_auto_prefers_local_wyoming_whisper_over_cloud() -> None:
    assert voice.pick_stt_fallback(STT_FALLBACK_AUTO, ROWS) == "stt.faster_whisper"
    assert voice.pick_stt_fallback("", ROWS) == "stt.faster_whisper"
    assert voice.stt_rank("stt.faster_whisper", "faster-whisper", "wyoming") == 0
    assert voice.stt_rank("stt.home_assistant_cloud", "Home Assistant Cloud", "cloud") == 2


def test_auto_without_local_engine_takes_first_available_and_skips_unavailable() -> None:
    cloud_only = [ROWS[0], ROWS[1]]
    assert voice.pick_stt_fallback(STT_FALLBACK_AUTO, cloud_only) == "stt.home_assistant_cloud"
    # An unavailable engine goes last, even the local one.
    assert voice.pick_stt_fallback(STT_FALLBACK_AUTO, ROWS, {"stt.faster_whisper"}) == "stt.home_assistant_cloud"
    assert voice.pick_stt_fallback(STT_FALLBACK_AUTO, []) == ""


def test_none_turns_the_fallback_off_and_a_chosen_engine_is_kept() -> None:
    assert voice.pick_stt_fallback(STT_FALLBACK_NONE, ROWS) == ""
    assert voice.pick_stt_fallback("stt.home_assistant_cloud", ROWS) == "stt.home_assistant_cloud"
    # A saved engine that was removed falls back to automatic.
    assert voice.pick_stt_fallback("stt.gone", ROWS) == "stt.faster_whisper"


def test_fallback_engine_only_for_browser_dictation(monkeypatch) -> None:
    monkeypatch.setattr(voice, "_speech_rows", lambda _hass, _kind: list(ROWS))
    hass = FakeHass({"stt.faster_whisper": ("2026-12-20T10:00:00", {"friendly_name": "faster-whisper"})})
    browser = SimpleNamespace(stt_engine="browser", stt_fallback=STT_FALLBACK_AUTO)
    assert voice.stt_fallback_engine(hass, browser) == ("stt.faster_whisper", "faster-whisper")
    assert voice.recording_engine(hass, browser) == "stt.faster_whisper"
    off = SimpleNamespace(stt_engine="browser", stt_fallback=STT_FALLBACK_NONE)
    assert voice.stt_fallback_engine(hass, off) == ("", "")
    assert voice.recording_engine(hass, off) == ""
    # A chosen HA engine never uses (or reports) a fallback.
    chosen = SimpleNamespace(stt_engine="stt.home_assistant_cloud", stt_fallback=STT_FALLBACK_AUTO)
    assert voice.stt_fallback_engine(hass, chosen) == ("", "")
    assert voice.recording_engine(hass, chosen) == "stt.home_assistant_cloud"


def test_fallback_engine_skips_an_unavailable_local_engine(monkeypatch) -> None:
    monkeypatch.setattr(voice, "_speech_rows", lambda _hass, _kind: list(ROWS))
    hass = FakeHass({"stt.faster_whisper": ("unavailable", {})})
    settings = SimpleNamespace(stt_engine="browser", stt_fallback=STT_FALLBACK_AUTO)
    assert voice.stt_fallback_engine(hass, settings)[0] == "stt.home_assistant_cloud"


# -- the option ---------------------------------------------------------------------------


def test_option_lists_automatic_none_and_ha_engines_not_browser() -> None:
    stt_list = [{"value": "browser", "label": "Browser"}] + [{"value": r[0], "label": r[1]} for r in ROWS]
    options = voice.stt_fallback_options(stt_list)
    values = [item["value"] for item in options]
    assert values[:2] == [STT_FALLBACK_AUTO, STT_FALLBACK_NONE]
    assert "browser" not in values
    assert "stt.faster_whisper" in values


def test_voice_form_has_the_fallback_field_next_to_speech_to_text() -> None:
    from custom_components.ai_workspace.config_flow import _voice_schema

    stt_list = [{"value": "browser", "label": "Browser"}, {"value": "stt.faster_whisper", "label": "faster-whisper"}]
    schema = _voice_schema({}, stt_list, [{"value": "off", "label": "Off"}])
    keys = [str(key) for key in schema.schema]
    assert keys.index(CONF_STT_FALLBACK) == keys.index("stt_engine") + 1
    marker = next(key for key in schema.schema if str(key) == CONF_STT_FALLBACK)
    assert marker.default() == STT_FALLBACK_AUTO
    selector = schema.schema[marker]
    assert selector.config["translation_key"] == "stt_fallback"
    assert schema({})[CONF_STT_FALLBACK] == STT_FALLBACK_AUTO


def test_fallback_option_is_translated_in_every_language() -> None:
    files = [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]
    assert len(files) == 16
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        options = data["selector"]["stt_fallback"]["options"]
        assert set(options) == {STT_FALLBACK_AUTO, STT_FALLBACK_NONE}, path.name
        for step in ("user", "init"):
            found = data.get("config" if step == "user" else "options", {}).get("step", {}).get(step, {})
            if "stt_engine" in found.get("data", {}):
                assert found["data"][CONF_STT_FALLBACK].strip(), path.name
                assert found["data_description"][CONF_STT_FALLBACK].strip(), path.name
    de = json.loads((ROOT / "translations" / "de.json").read_text(encoding="utf-8"))
    assert "Ersatz-Spracherkennung" in json.dumps(de, ensure_ascii=False)
    assert de["selector"]["stt_fallback"]["options"]["none"] == "Keine"


# -- audio for the HA engine ----------------------------------------------------------------


def test_wav_at_16k_mono_passes_as_raw_pcm_without_header() -> None:
    audio = _wav(16000)
    pcm, rate = asyncio.run(voice.async_stt_pcm(FakeHass(), audio, [stt.AudioSampleRates.SAMPLERATE_16000]))
    assert rate == 16000
    assert not pcm.startswith(b"RIFF")
    assert len(pcm) == len(audio) - 44


def test_48k_stereo_recording_becomes_16k_mono_16bit() -> None:
    audio = _wav(48000, channels=2, seconds=0.5)
    pcm, rate = asyncio.run(voice.async_stt_pcm(FakeHass(), audio, [stt.AudioSampleRates.SAMPLERATE_16000]))
    assert rate == 16000
    # Half a second at 16 kHz, 2 bytes per sample (a sample of rounding either way).
    assert abs(len(pcm) - 16000) <= 4
    peak = max(abs(int.from_bytes(pcm[i : i + 2], "little", signed=True)) for i in range(0, len(pcm), 2))
    assert 6000 < peak < 9000


def test_engine_without_16k_keeps_a_rate_it_lists() -> None:
    assert voice.pick_sample_rate([stt.AudioSampleRates.SAMPLERATE_44100, stt.AudioSampleRates.SAMPLERATE_48000], 48000) == 48000
    assert voice.pick_sample_rate([stt.AudioSampleRates.SAMPLERATE_8000], 48000) == 8000
    assert voice.pick_sample_rate(None, 44100) == 16000


def test_webm_opus_from_media_recorder_goes_through_ffmpeg(monkeypatch) -> None:
    seen = {}

    async def fake_ffmpeg(_hass, audio, rate):
        seen["audio"] = audio
        seen["rate"] = rate
        return b"\x01\x00" * 1600

    monkeypatch.setattr(voice, "_ffmpeg_pcm", fake_ffmpeg)
    webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 64
    pcm, rate = asyncio.run(voice.async_stt_pcm(FakeHass(), webm, [stt.AudioSampleRates.SAMPLERATE_16000]))
    assert seen == {"audio": webm, "rate": 16000}
    assert rate == 16000 and len(pcm) == 3200


def test_broken_audio_is_a_clear_error() -> None:
    with pytest.raises(RuntimeError):
        asyncio.run(voice.async_stt_pcm(FakeHass(), b"RIFF\x00\x00\x00\x00WAVEjunk", None))
    with pytest.raises(RuntimeError):
        asyncio.run(voice.async_stt_pcm(FakeHass(), b"", None))


class FakeWhisper:
    """What Wyoming faster-whisper reports: 16 kHz, 16-bit, mono, WAV/PCM."""

    supported_languages = ["de", "en"]
    supported_sample_rates = [stt.AudioSampleRates.SAMPLERATE_16000]

    def __init__(self) -> None:
        self.metadata = None
        self.audio = b""

    async def async_process_audio_stream(self, metadata, stream):
        self.metadata = metadata
        async for chunk in stream:
            self.audio += chunk
        return stt.SpeechResult("Hallo Welt", stt.SpeechResultState.SUCCESS)


def test_transcribe_sends_16k_mono_pcm_with_matching_metadata(monkeypatch) -> None:
    engine = FakeWhisper()
    monkeypatch.setattr(stt, "async_get_speech_to_text_engine", lambda _hass, engine_id: engine)
    text = asyncio.run(voice.async_transcribe(FakeHass(), "stt.faster_whisper", _wav(48000, seconds=1.0), "de-DE"))
    assert text == "Hallo Welt"
    meta = engine.metadata
    assert meta.format == stt.AudioFormats.WAV
    assert meta.codec == stt.AudioCodecs.PCM
    assert meta.sample_rate == stt.AudioSampleRates.SAMPLERATE_16000
    assert meta.bit_rate == stt.AudioBitRates.BITRATE_16
    assert meta.channel == stt.AudioChannels.CHANNEL_MONO
    assert meta.language == "de"
    # Raw PCM (Wyoming streams the bytes as audio): no WAV header in front.
    assert not engine.audio.startswith(b"RIFF")
    assert abs(len(engine.audio) - 32000) <= 4


def test_transcribe_reports_an_engine_that_did_not_understand(monkeypatch) -> None:
    class Deaf(FakeWhisper):
        async def async_process_audio_stream(self, metadata, stream):
            async for _chunk in stream:
                pass
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)

    monkeypatch.setattr(stt, "async_get_speech_to_text_engine", lambda _hass, engine_id: Deaf())
    with pytest.raises(RuntimeError):
        asyncio.run(voice.async_transcribe(FakeHass(), "stt.faster_whisper", _wav(16000), "de"))

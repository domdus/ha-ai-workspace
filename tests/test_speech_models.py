"""Speech models (1.6.5b13): current defaults, per-model voices, Realtime TTS, gpt-transcribe,
gemini-transcribe-1, fallbacks, lifecycle repairs per speech option and the weekly sync."""

import asyncio
import base64
import importlib.util
import io
import json
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.ai_workspace import const
from custom_components.ai_workspace import model_lifecycle as life
from custom_components.ai_workspace import speech_realtime as rt
from custom_components.ai_workspace import voice
from custom_components.ai_workspace.agents import agent_from_mapping
from custom_components.ai_workspace.usage_cost import estimate_tts_cost, realtime_speech_usage

TODAY = "2026-12-15"
ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "custom_components" / "ai_workspace"


def _sync():
    spec = importlib.util.spec_from_file_location("sync_model_prices_speech", ROOT / "scripts" / "sync_model_prices.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wav_rate(audio: bytes) -> int:
    with wave.open(io.BytesIO(audio), "rb") as handle:
        return handle.getframerate()


# --- defaults and choices -------------------------------------------------------------------


def test_speech_defaults_are_the_current_models() -> None:
    assert const.default_stt_model("openai") == "gpt-transcribe"
    assert const.default_stt_model("openrouter") == "openai/gpt-transcribe"
    assert const.default_stt_model("gemini") == "gemini-transcribe-1"
    assert const.default_tts_model("openai") == "gpt-realtime-2.1-mini"
    assert const.default_tts_model("openrouter") == "google/gemini-3.8-flash-tts"
    assert const.default_tts_model("gemini") == "gemini-3.8-flash-tts"
    # Custom servers keep the names local servers answer to.
    assert const.default_stt_model("compatible") == "whisper-1"
    assert const.default_tts_model("compatible") == "gpt-4o-mini-tts"
    for kind in ("openai", "openrouter", "gemini"):
        assert const.stt_model_choices(kind)[0] == const.default_stt_model(kind)
        assert const.tts_model_choices(kind)[0] == const.default_tts_model(kind)
        for name in const.stt_model_choices(kind):
            assert life.speech_status(kind, "stt", name, TODAY) == "", (kind, name)
        for name in const.tts_model_choices(kind):
            assert life.speech_status(kind, "tts", name, TODAY) == "", (kind, name)
    # No OpenAI voice on OpenRouter any more; no Gemini 2.5 / 3.1 preview TTS anywhere.
    assert not any(name.startswith("openai/") for name in const.tts_model_choices("openrouter"))
    for names in (*const._TTS_MODEL_CHOICES.values(), *const._STT_MODEL_CHOICES.values()):
        assert not any("2.5" in name or "preview-tts" in name or "tts-preview" in name for name in names)


def test_openrouter_speech_choices_are_listed_by_openrouter() -> None:
    listed = json.loads((BASE / "model_lifecycle.json").read_text(encoding="utf-8"))["openrouter_speech"]
    for name in const.stt_model_choices("openrouter"):
        assert name in listed["stt"], name
    for name in const.tts_model_choices("openrouter"):
        assert name in listed["tts"], name
    assert "openai/gpt-4o-mini-tts" not in listed["tts"]


# --- voices ---------------------------------------------------------------------------------


def test_voices_follow_the_model() -> None:
    realtime = const.tts_voices("openai", "gpt-realtime-2.1-mini")
    assert realtime[0] == "marin" and "cedar" in realtime
    assert not {"fable", "nova", "onyx"} & set(realtime)
    assert "nova" in const.tts_voices("openai", "gpt-4o-mini-tts")
    assert const.tts_voices("openai") == realtime  # default model is the Realtime voice
    assert const.default_tts_voice("openai") == "marin"
    assert const.default_tts_voice("compatible") == "coral"
    assert const.tts_voices("openrouter", "google/gemini-3.8-flash-tts") == const.GEMINI_TTS_VOICES
    assert const.tts_voices("openrouter", "x-ai/grok-voice-tts-1.0") == ["eve", "ara", "rex", "sal", "leo"]
    assert "sarah" in const.tts_voices("openrouter", "elevenlabs/eleven-v4-turbo")
    assert const.tts_voices("openrouter", "mistralai/voxtral-mini-tts-3-0") == []
    assert "Rasalgethi" in const.GEMINI_TTS_VOICES and "RasAlgethi" not in const.GEMINI_TTS_VOICES


def test_speech_voice_never_sends_a_voice_the_model_lacks() -> None:
    assert const.speech_voice("openai", "gpt-realtime-2.1-mini", "nova") == "marin"
    assert const.speech_voice("openai", "gpt-realtime-2.1-mini", "Coral") == "coral"
    assert const.speech_voice("openai", "gpt-4o-mini-tts", "Nova") == "nova"
    assert const.speech_voice("openrouter", "google/gemini-3.8-flash-tts", "coral") == "Kore"
    assert const.speech_voice("openrouter", "google/gemini-3.8-flash-tts", "puck") == "Puck"
    assert const.speech_voice("gemini", "gemini-3.8-flash-tts", "rasalgethi") == "Rasalgethi"
    assert const.speech_voice("openrouter", "mistralai/voxtral-mini-tts-3-0", "en_paul_neutral") == "en_paul_neutral"
    assert const.tts_audio_format("openrouter", "google/gemini-3.8-flash-tts") == "wav"
    assert const.tts_audio_format("openrouter", "elevenlabs/eleven-v4-turbo") == "mp3"
    assert const.tts_audio_format("openai", "gpt-4o-mini-tts") == "mp3"


def test_resolved_voice_uses_the_stored_model() -> None:
    assert const.resolved_tts_voice({}, "openrouter") == "Kore"
    assert const.resolved_tts_voice({"tts_model": "x-ai/grok-voice-tts-1.0"}, "openrouter") == "eve"
    assert const.resolved_tts_voice({"tts_model": "gpt-4o-mini-tts"}, "openai") == "coral"
    assert const.resolved_tts_voice({"tts_voice": "NOVA", "tts_model": "gpt-4o-mini-tts"}, "openai") == "nova"
    assert const.resolved_tts_voice({"tts_voice": "af_bella"}, "compatible") == "af_bella"


# --- OpenAI transcription request shape -----------------------------------------------------


def test_gpt_transcribe_sends_languages_not_language() -> None:
    fields = dict(voice.openai_transcription_fields("gpt-transcribe", "openai", "de-DE"))
    assert fields == {"model": "gpt-transcribe", "response_format": "json", "languages[]": "de"}
    assert dict(voice.openai_transcription_fields("gpt-transcribe", "openai", "de-DE", hints=False)) == {
        "model": "gpt-transcribe",
        "response_format": "json",
    }
    assert dict(voice.openai_transcription_fields("whisper-1", "openai", "fr"))["language"] == "fr"
    # OpenRouter's schema keeps the single language field, also for openai/gpt-transcribe.
    assert dict(voice.openai_transcription_fields("openai/gpt-transcribe", "openrouter", "en-US"))["language"] == "en"
    assert dict(voice.openai_transcription_fields("whisper-1", "compatible", "pt_BR"))["language"] == "pt"


# --- Gemini transcription -------------------------------------------------------------------


def test_gemini_transcribe_payload_and_text() -> None:
    assert voice.is_gemini_transcribe_model("gemini-transcribe-1")
    assert voice.is_gemini_transcribe_model("models/gemini-3.5-transcribe")
    assert not voice.is_gemini_transcribe_model("gemini-transcribe-live-1")
    assert not voice.is_gemini_transcribe_model("gemini-3.8-flash")
    body = voice.gemini_transcription_payload(b"RIFF", "audio/wav", "de-DE")
    parts = body["contents"][0]["parts"]
    assert len(parts) == 1 and parts[0]["inlineData"]["mimeType"] == "audio/wav"
    assert base64.b64decode(parts[0]["inlineData"]["data"]) == b"RIFF"
    assert body["generationConfig"] == {"audioTranscriptionConfig": {"languageCodes": ["de-DE"]}}
    assert "generationConfig" not in voice.gemini_transcription_payload(b"x", "audio/wav", "de-DE", hints=False)
    assert "generationConfig" not in voice.gemini_transcription_payload(b"x", "audio/wav", "")
    reply = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": "Turn on", "audioTranscription": {"text": "Turn on", "speakerLabel": "spk:0"}},
                        {"text": "the kitchen light", "audioTranscription": {"text": "the kitchen light"}},
                    ]
                }
            }
        ]
    }
    assert voice.gemini_transcript_text(reply) == "Turn on the kitchen light"
    assert voice.gemini_transcript_text({"candidates": [{"content": {"parts": [{"text": "Hallo"}]}}]}) == "Hallo"


def test_gemini_speech_payload_plain_retry_drops_extras() -> None:
    full = voice.gemini_speech_payload("Hi", "Kore", "de-DE", 1.5)
    plain = voice.gemini_speech_payload("Hi", "Kore", "de-DE", 1.5, plain=True)
    assert full["generationConfig"]["speechConfig"]["languageCode"] == "de-DE"
    assert "speech_metadata" in full["contents"][0]["parts"][0]
    assert "languageCode" not in plain["generationConfig"]["speechConfig"]
    assert plain["contents"][0]["parts"][0] == {"text": "Hi"}


# --- Realtime TTS ---------------------------------------------------------------------------


def test_realtime_url_and_events() -> None:
    assert rt.realtime_url("https://api.openai.com/v1/", "gpt-realtime-2.1-mini") == (
        "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini"
    )
    assert rt.realtime_url("http://proxy:4000/v1", "m").startswith("ws://proxy:4000/v1/realtime")
    session, item, response = rt.realtime_speech_events("Guten Morgen", "marin", 1.0)
    assert session["type"] == "session.update"
    assert session["session"]["type"] == "realtime"
    assert session["session"]["output_modalities"] == ["audio"]
    assert session["session"]["audio"]["output"] == {"format": {"type": "audio/pcm", "rate": 24000}, "voice": "marin"}
    assert item["item"]["content"] == [{"type": "input_text", "text": "Guten Morgen"}]
    assert response["type"] == "response.create"
    fast = rt.realtime_speech_events("x", "cedar", 3.0)[0]["session"]["audio"]["output"]
    assert fast["speed"] == 1.5


def test_realtime_clip_collects_audio_until_done() -> None:
    clip = rt.RealtimeClip()
    pcm = b"\x01\x00" * 2400
    clip.feed({"type": "session.updated"})
    clip.feed({"type": "response.output_audio.delta", "delta": base64.b64encode(pcm[:2400]).decode()})
    clip.feed({"type": "response.output_audio.delta", "delta": base64.b64encode(pcm[2400:]).decode()})
    clip.feed({"type": "response.done", "response": {"status": "completed", "usage": {"output_tokens": 50}}})
    assert clip.done and clip.usage == {"output_tokens": 50}
    audio = clip.audio()
    assert audio.startswith(b"RIFF") and _wav_rate(audio) == 24000
    with pytest.raises(rt.RealtimeSpeechError, match="bad voice"):
        rt.RealtimeClip().feed({"type": "error", "error": {"message": "bad voice"}})
    with pytest.raises(rt.RealtimeSpeechError):
        rt.RealtimeClip().feed({"type": "response.done", "response": {"status": "failed"}})
    with pytest.raises(rt.RealtimeSpeechError):
        rt.RealtimeClip().audio()


class _Msg:
    def __init__(self, data):
        from aiohttp import WSMsgType

        self.type = WSMsgType.TEXT
        self.data = json.dumps(data)


class _WS:
    def __init__(self, events):
        self.sent = []
        self._events = events

    async def send_str(self, text):
        self.sent.append(json.loads(text))

    def __aiter__(self):
        async def gen():
            for event in self._events:
                yield _Msg(event)

        return gen()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, ws):
        self.ws = ws
        self.calls = []

    def ws_connect(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.ws


def test_realtime_speech_over_a_socket() -> None:
    pcm = base64.b64encode(b"\x00\x01" * 100).decode()
    ws = _WS([
        {"type": "session.created"},
        {"type": "response.output_audio.delta", "delta": pcm},
        {"type": "response.done", "response": {"status": "completed", "usage": {"input_tokens": 9}}},
    ])
    session = _Session(ws)
    audio, usage = asyncio.run(
        rt.realtime_speech(
            session, api_base="https://api.openai.com/v1", api_key="k", model="gpt-realtime-2.1-mini", text="Hi", voice="marin"
        )
    )
    assert audio.startswith(b"RIFF") and usage == {"input_tokens": 9}
    url, kwargs = session.calls[0]
    assert url == "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini"
    assert kwargs["headers"] == {"Authorization": "Bearer k"}
    assert [event["type"] for event in ws.sent] == ["session.update", "conversation.item.create", "response.create"]
    cut = _WS([{"type": "response.output_audio.delta", "delta": pcm}])
    with pytest.raises(rt.RealtimeSpeechError, match="closed"):
        asyncio.run(rt.realtime_speech(_Session(cut), api_base="", api_key="k", model="m", text="Hi", voice="marin"))


def test_realtime_cost_uses_audio_token_price() -> None:
    usage = {
        "input_tokens": 100,
        "output_tokens": 1060,
        "input_token_details": {"text_tokens": 100, "cached_tokens": 0},
        "output_token_details": {"text_tokens": 60, "audio_tokens": 1000},
    }
    piece = realtime_speech_usage(usage, "gpt-realtime-2.1-mini", "Hello")
    expected = 100 * 6e-7 + 1000 * 2e-5 + 60 * 2.4e-6
    assert piece.cost_usd == pytest.approx(expected)
    assert piece.cost_source == "estimate" and piece.completion_tokens == 1060
    # No per-character rate for a Realtime voice: unknown, never a fake zero.
    assert estimate_tts_cost("Hello", "gpt-realtime-2.1-mini").cost_usd is None
    assert realtime_speech_usage({}, "gpt-realtime-2.1-mini", "Hello").cost_usd is None


# --- entity fallbacks -----------------------------------------------------------------------


class _Resp:
    def __init__(self, status, body):
        self.status = status
        self._body = body
        self.headers = {"Content-Type": "audio/mpeg"}

    async def read(self):
        return self._body if isinstance(self._body, bytes) else json.dumps(self._body).encode()

    async def json(self, content_type=None):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _PostSession:
    def __init__(self, answers):
        self.answers = list(answers)
        self.posts = []

    def post(self, url, **kwargs):
        form = kwargs.get("data")
        fields = {}
        if form is not None:
            fields = {f[0]["name"]: f[2] for f in form._fields if f[0]["name"] != "file"}
        self.posts.append((url, fields, kwargs.get("json")))
        return _Resp(*self.answers.pop(0))


def _stt_entity(monkeypatch, provider, model, answers):
    from homeassistant.components import stt as ha_stt

    from custom_components.ai_workspace import stt as mod

    session = _PostSession(answers)
    monkeypatch.setattr(mod, "async_get_clientsession", lambda hass: session)
    agent = agent_from_mapping("a1", "Kitchen", {"api_provider": provider, "api_key": "k", "stt_model": model})
    entity = mod.AiWorkspaceSTTEntity(SimpleNamespace(title="AI"), agent)
    entity.hass = object()
    meta = ha_stt.SpeechMetadata(
        language="de-DE",
        format=ha_stt.AudioFormats.WAV,
        codec=ha_stt.AudioCodecs.PCM,
        bit_rate=ha_stt.AudioBitRates.BITRATE_16,
        sample_rate=ha_stt.AudioSampleRates.SAMPLERATE_16000,
        channel=ha_stt.AudioChannels.CHANNEL_MONO,
    )
    return entity, meta, session


def test_openai_stt_retries_without_language_then_falls_back(monkeypatch) -> None:
    entity, meta, session = _stt_entity(
        monkeypatch, "openai", "gpt-transcribe", [(400, {"error": "languages"}), (200, {"text": "Licht an"})]
    )
    assert asyncio.run(entity._transcribe_openai(meta, b"RIFF")) == "Licht an"
    assert session.posts[0][1]["languages[]"] == "de" and "language" not in session.posts[0][1]
    assert "languages[]" not in session.posts[1][1]
    entity, meta, session = _stt_entity(
        monkeypatch, "openai", "gpt-transcribe", [(400, {}), (404, {"error": "model_not_found"}), (200, {"text": "ok"})]
    )
    assert asyncio.run(entity._transcribe_openai(meta, b"RIFF")) == "ok"
    assert session.posts[2][1]["model"] == "gpt-4o-mini-transcribe"
    # A key problem is not a model problem: no fallback call.
    entity, meta, session = _stt_entity(monkeypatch, "openai", "gpt-transcribe", [(401, {})])
    assert asyncio.run(entity._transcribe_openai(meta, b"RIFF")) == ""
    assert len(session.posts) == 1


def test_openai_stt_fallback_ends_with_the_old_model(monkeypatch) -> None:
    from custom_components.ai_workspace import stt as mod

    assert mod.stt_fallback_model("openai", "gpt-transcribe") == "gpt-4o-mini-transcribe"
    monkeypatch.setattr(life, "_today", lambda today=None: "2027-03-01")
    assert mod.stt_fallback_model("openai", "gpt-transcribe") == ""
    assert mod.stt_fallback_model("openrouter", "openai/gpt-transcribe") == ""


def test_gemini_stt_uses_transcribe_model_then_prompt_route(monkeypatch) -> None:
    ok = {"candidates": [{"content": {"parts": [{"audioTranscription": {"text": "Hallo Welt"}}]}}]}
    entity, meta, session = _stt_entity(monkeypatch, "gemini", "gemini-transcribe-1", [(200, ok)])
    assert asyncio.run(entity._transcribe_gemini(meta, b"RIFF")) == "Hallo Welt"
    assert session.posts[0][0].endswith("/models/gemini-transcribe-1:generateContent")
    assert session.posts[0][2]["generationConfig"]["audioTranscriptionConfig"]["languageCodes"] == ["de-DE"]
    prompt = {"candidates": [{"content": {"parts": [{"text": "Hallo"}]}}]}
    entity, meta, session = _stt_entity(
        monkeypatch, "gemini", "gemini-transcribe-1", [(400, {}), (404, {}), (200, prompt)]
    )
    assert asyncio.run(entity._transcribe_gemini(meta, b"RIFF")) == "Hallo"
    assert "generationConfig" not in session.posts[1][2]
    assert session.posts[2][0].endswith("/models/gemini-3.8-flash:generateContent")
    assert "Transcribe this audio" in session.posts[2][2]["contents"][0]["parts"][0]["text"]


def _tts_entity(monkeypatch, provider, model, answers, voice_name=""):
    # Home Assistant's tts component needs its own requirements (mutagen); CI's HA image has them.
    mod = pytest.importorskip("custom_components.ai_workspace.tts")

    session = _PostSession(answers)
    monkeypatch.setattr(mod, "async_get_clientsession", lambda hass: session)
    agent = agent_from_mapping(
        "a1", "Kitchen", {"api_provider": provider, "api_key": "k", "tts_model": model, "tts_voice": voice_name}
    )
    entity = mod.AiWorkspaceTTSEntity(SimpleNamespace(title="AI"), agent)
    entity.hass = SimpleNamespace(data={})
    recorded = []

    async def record(**kwargs):
        recorded.append(kwargs)

    monkeypatch.setattr(entity, "_record_usage", record)
    return entity, session, recorded


def test_realtime_tts_falls_back_to_audio_speech(monkeypatch) -> None:
    from custom_components.ai_workspace import speech_realtime

    async def boom(*args, **kwargs):
        raise speech_realtime.RealtimeSpeechError("refused")

    monkeypatch.setattr(speech_realtime, "realtime_speech", boom)
    entity, session, _ = _tts_entity(monkeypatch, "openai", "gpt-realtime-2.1-mini", [(200, b"ID3mp3")], "nova")
    # nova is no Realtime voice; the entity speaks marin there, the fallback keeps marin.
    assert entity._tts_voice == "marin"
    ext, audio = asyncio.run(entity.async_get_tts_audio("Hallo", "de", {}))
    assert (ext, audio) == ("mp3", b"ID3mp3")
    url, _fields, body = session.posts[0]
    assert url.endswith("/audio/speech") and body["model"] == "gpt-4o-mini-tts" and body["voice"] == "marin"


def test_realtime_tts_success_is_wav(monkeypatch) -> None:
    from custom_components.ai_workspace import speech_realtime

    calls = []

    async def fake(session, **kwargs):
        calls.append(kwargs)
        return b"RIFFwav", {"input_tokens": 3, "output_tokens": 10}

    monkeypatch.setattr(speech_realtime, "realtime_speech", fake)
    entity, session, recorded = _tts_entity(monkeypatch, "openai", "gpt-realtime-2.1-mini", [], "Cedar")
    ext, audio = asyncio.run(entity.async_get_tts_audio("**Hallo** Welt", "de", {}))
    assert (ext, audio) == ("wav", b"RIFFwav")
    assert calls[0]["voice"] == "cedar" and calls[0]["text"] == "Hallo Welt" and calls[0]["model"] == "gpt-realtime-2.1-mini"
    assert session.posts == []
    assert recorded[0]["usage"].completion_tokens == 10


def test_realtime_tts_without_fallback_after_shutdown(monkeypatch) -> None:
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.ai_workspace import speech_realtime

    async def boom(*args, **kwargs):
        raise speech_realtime.RealtimeSpeechError("refused")

    monkeypatch.setattr(speech_realtime, "realtime_speech", boom)
    monkeypatch.setattr(life, "_today", lambda today=None: "2027-01-06")
    entity, session, _ = _tts_entity(monkeypatch, "openai", "gpt-realtime-2.1-mini", [])
    with pytest.raises(HomeAssistantError):
        asyncio.run(entity.async_get_tts_audio("Hallo", "de", {}))
    assert session.posts == []


def test_openrouter_gemini_tts_asks_for_wav_without_speed(monkeypatch) -> None:
    entity, session, _ = _tts_entity(monkeypatch, "openrouter", "google/gemini-3.8-flash-tts", [(200, b"RIFF")], "coral")
    entity._tts_speed = 1.5
    ext, _audio = asyncio.run(entity.async_get_tts_audio("Hallo", "de", {}))
    body = session.posts[0][2]
    assert ext == "wav" and body["response_format"] == "wav" and body["voice"] == "Kore" and "speed" not in body


def test_legacy_openai_tts_still_uses_audio_speech(monkeypatch) -> None:
    entity, session, _ = _tts_entity(monkeypatch, "openai", "gpt-4o-mini-tts", [(200, b"ID3")], "nova")
    ext, _audio = asyncio.run(entity.async_get_tts_audio("Hallo", "de", {}))
    body = session.posts[0][2]
    assert ext == "mp3" and body["model"] == "gpt-4o-mini-tts" and body["voice"] == "nova" and body["speed"] == 1.0


def test_gemini_tts_retries_without_language_code(monkeypatch) -> None:
    wav = base64.b64encode(b"RIFF" + b"\x00" * 40).decode()
    ok = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/wav", "data": wav}}]}}]}
    entity, session, _ = _tts_entity(monkeypatch, "gemini", "gemini-3.8-flash-tts", [(400, {}), (200, ok)], "kore")
    ext, audio = asyncio.run(entity.async_get_tts_audio("Hallo", "de", {}))
    assert ext == "wav" and audio.startswith(b"RIFF")
    assert "languageCode" in session.posts[0][2]["generationConfig"]["speechConfig"]
    assert "languageCode" not in session.posts[1][2]["generationConfig"]["speechConfig"]


# --- lifecycle and repairs ------------------------------------------------------------------


def test_speech_status_and_replacements() -> None:
    assert life.speech_status("openai", "stt", "whisper-1", TODAY) == "deprecated"
    assert life.speech_replacement("openai", "stt", "whisper-1", TODAY) == "gpt-transcribe"
    assert life.speech_replacement("openai", "stt", "gpt-4o-mini-transcribe", TODAY) == "gpt-transcribe"
    assert life.speech_status("openai", "tts", "gpt-4o-mini-tts", "2027-01-06") == "retired"
    assert life.speech_replacement("openai", "tts", "tts-1-hd", TODAY) == "gpt-realtime-2.1-mini"
    assert life.speech_status("openai", "stt", "gpt-transcribe", TODAY) == ""
    # OpenRouter dropped its OpenAI voices: shut down there now, switch to its default.
    assert life.speech_status("openrouter", "tts", "openai/gpt-4o-mini-tts", TODAY) == "retired"
    assert life.speech_replacement("openrouter", "tts", "openai/gpt-4o-mini-tts", TODAY) == "google/gemini-3.8-flash-tts"
    assert life.speech_status("openrouter", "stt", "openai/whisper-1", TODAY) == "deprecated"
    assert life.speech_replacement("openrouter", "stt", "openai/whisper-1", TODAY) == "openai/gpt-transcribe"
    assert life.speech_replacement("gemini", "tts", "gemini-2.5-flash-preview-tts", TODAY) == "gemini-3.8-flash-tts"
    assert life.speech_status("gemini", "tts", "gemini-3.1-flash-tts-preview", "2026-12-18") == "retired"


def _agent(provider, **raw):
    agent = agent_from_mapping("a1", "Kitchen", {"api_provider": provider, "api_key": "k", **raw})
    agent.subentry_id = "sub1"
    return agent


def test_speech_issue_per_option() -> None:
    issue = life.speech_issue(_agent("openai", stt_model="whisper-1"), "stt", TODAY)
    assert issue["issue_id"] == "model_lifecycle_sub1_stt"
    assert (issue["state"], issue["replacement"], issue["date"]) == ("deprecated", "gpt-transcribe", "2027-02-26")
    tts = life.speech_issue(_agent("openai", tts_model="gpt-4o-mini-tts"), "tts", TODAY)
    assert tts["issue_id"] == "model_lifecycle_sub1_tts" and tts["replacement"] == "gpt-realtime-2.1-mini"
    # Defaults are current: no repair for an agent that never picked a speech model.
    assert life.speech_issue(_agent("openai"), "stt", TODAY) is None
    assert life.speech_issue(_agent("openai"), "tts", TODAY) is None
    # Off, no key, custom server or xAI (no model to pick): nothing to repair.
    assert life.speech_issue(_agent("openai", stt_model="whisper-1", assist_stt=False), "stt", TODAY) is None
    assert life.speech_issue(_agent("openai", stt_model="whisper-1", api_key=""), "stt", TODAY) is None
    assert life.speech_issue(_agent("compatible", stt_model="whisper-1"), "stt", TODAY) is None
    assert life.speech_issue(_agent("xai", assist_tts=True), "tts", TODAY) is None
    gone = life.speech_issue(_agent("openrouter", tts_model="openai/gpt-4o-mini-tts"), "tts", TODAY)
    assert gone["state"] == "retired" and gone["replacement"] == "google/gemini-3.8-flash-tts"
    assert gone["date"] == "—"


class _Registry:
    def __init__(self):
        self.issues = {}


def test_update_issues_creates_speech_repairs(monkeypatch) -> None:
    from homeassistant.helpers import issue_registry as ir

    import custom_components.ai_workspace.agents as agents_mod

    registry = _Registry()
    created = {}

    def create(hass, domain, issue_id, **kwargs):
        created[issue_id] = kwargs
        registry.issues[(domain, issue_id)] = kwargs

    def delete(hass, domain, issue_id):
        registry.issues.pop((domain, issue_id), None)

    monkeypatch.setattr(ir, "async_create_issue", create)
    monkeypatch.setattr(ir, "async_delete_issue", delete)
    monkeypatch.setattr(ir, "async_get", lambda hass: registry)
    agent = _agent("openai", stt_model="whisper-1", tts_model="tts-1")
    monkeypatch.setattr(agents_mod, "entry_agents", lambda entry: [agent])
    registry.issues[("ai_workspace", "model_lifecycle_old_tts")] = {}
    wanted = life.update_issues(object(), SimpleNamespace(entry_id="e1"), TODAY)
    assert set(wanted) == {"model_lifecycle_sub1_stt", "model_lifecycle_sub1_tts"}
    stt_issue = created["model_lifecycle_sub1_stt"]
    assert stt_issue["translation_key"] == "stt_model_deprecated_fix" and stt_issue["is_fixable"]
    assert stt_issue["data"]["option"] == "stt_model" and stt_issue["data"]["provider"] == "openai"
    assert created["model_lifecycle_sub1_tts"]["translation_key"] == "tts_model_deprecated_fix"
    assert ("ai_workspace", "model_lifecycle_old_tts") not in registry.issues


def _hass_with(sub):
    entry = SimpleNamespace(entry_id="e1", subentries={"sub1": sub})
    updated = []

    def update(entry_arg, sub_arg, data):
        updated.append(data)
        sub_arg.data = data
        return True

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_get_entry=lambda eid: entry if eid == "e1" else None, async_update_subentry=update)
    )
    return hass, updated


def test_speech_repair_switches_model_and_drops_a_missing_voice() -> None:
    sub = SimpleNamespace(data={"api_provider": "openai", "tts_model": "gpt-4o-mini-tts", "tts_voice": "nova"}, title="K")
    hass, updated = _hass_with(sub)
    data = {
        "entry_id": "e1",
        "subentry_id": "sub1",
        "option": "tts_model",
        "provider": "openai",
        "model": "gpt-4o-mini-tts",
        "replacement": "gpt-realtime-2.1-mini",
    }
    assert life.switch_model(hass, data)
    assert updated[-1]["tts_model"] == "gpt-realtime-2.1-mini" and updated[-1]["tts_voice"] == ""
    assert updated[-1]["api_provider"] == "openai"
    assert not life.switch_model(hass, data)  # already switched
    keep = SimpleNamespace(data={"api_provider": "openai", "tts_model": "tts-1", "tts_voice": "coral"}, title="K")
    hass, updated = _hass_with(keep)
    assert life.switch_model(hass, {**data, "model": "tts-1"})
    assert updated[-1]["tts_voice"] == "coral"
    stt_sub = SimpleNamespace(data={"api_provider": "openai", "stt_model": "whisper-1", "model": "gpt-6.2-sol"}, title="K")
    hass, updated = _hass_with(stt_sub)
    stt_data = {**data, "option": "stt_model", "model": "whisper-1", "replacement": "gpt-transcribe"}
    assert life.switch_model(hass, stt_data)
    assert updated[-1] == {"api_provider": "openai", "stt_model": "gpt-transcribe", "model": "gpt-6.2-sol"}


def test_speech_picker_marks_old_models() -> None:
    from custom_components.ai_workspace.agent_flow import _speech_options

    options = _speech_options("openai", "stt", ["gpt-transcribe"], "whisper-1")
    assert options[0]["value"] == "whisper-1" and "⚠ → gpt-transcribe" in options[0]["label"]
    assert options[1] == {"value": "gpt-transcribe", "label": "gpt-transcribe"}
    gone = _speech_options("openrouter", "tts", ["google/gemini-3.8-flash-tts"], "openai/gpt-4o-mini-tts")
    assert "⛔ → google/gemini-3.8-flash-tts" in gone[0]["label"]


def test_speech_repair_strings_everywhere() -> None:
    for path in [BASE / "strings.json", *sorted((BASE / "translations").glob("*.json"))]:
        issues = json.loads(path.read_text(encoding="utf-8"))["issues"]
        for kind in ("stt", "tts"):
            for state in ("deprecated", "retired"):
                key = f"{kind}_model_{state}"
                assert set(issues[key]) == {"title", "description"}, (path.name, key)
                assert set(issues[f"{key}_fix"]) == {"title", "fix_flow"}, (path.name, key)
                confirm = issues[f"{key}_fix"]["fix_flow"]["step"]["confirm"]
                for holder in ("{agent}", "{model}", "{date}", "{replacement}"):
                    assert holder in confirm["description"] + confirm["title"], (path.name, key, holder)
                assert "{replacement}" not in issues[key]["description"]
                assert "model_changed" in issues[f"{key}_fix"]["fix_flow"]["abort"]


# --- weekly sync ----------------------------------------------------------------------------


def test_sync_covers_speech_models(tmp_path, monkeypatch) -> None:
    sync = _sync()
    raw = {
        "whisper-1": {"litellm_provider": "openai", "mode": "audio_transcription", "deprecation_date": "2027-02-26"},
        "gpt-4o-mini-tts": {"litellm_provider": "openai", "mode": "audio_speech", "deprecation_date": "2027-01-06"},
        "gemini/gemini-2.5-flash-preview-tts": {"litellm_provider": "gemini", "mode": "audio_speech", "deprecation_date": "2026-12-18"},
        "gpt-realtime-2.1-mini": {
            "litellm_provider": "openai",
            "mode": "realtime",
            "input_cost_per_token": 6e-7,
            "output_cost_per_token": 2.4e-6,
            "output_cost_per_audio_token": 2e-5,
        },
    }
    rows = sync.build_lifecycle(raw)["models"]
    assert rows["whisper-1"] == {"shutdown": "2027-02-26", "replacement": "gpt-transcribe"}
    assert rows["gpt-4o-mini-tts"]["replacement"] == "gpt-realtime-2.1-mini"
    assert rows["gemini-2.5-flash-preview-tts"]["replacement"] == "gemini-3.8-flash-tts"
    assert sync.build(raw)["speech"]["gpt-realtime-2.1-mini"] == {"input": 6e-7, "output": 2.4e-6, "audio_output": 2e-5}

    # OpenRouter lists: kept from last time when the fetch fails or comes back (nearly) empty.
    def fail(url):
        raise OSError("offline")

    monkeypatch.setattr(sync, "_load", fail)
    assert sync.fetch_openrouter_speech({"stt": ["a/b"], "tts": ["c/d"]}) == {"stt": ["a/b"], "tts": ["c/d"]}
    monkeypatch.setattr(sync, "_load", lambda url: {"data": [{"id": f"x/m{i}"} for i in range(6)]})
    assert sync.fetch_openrouter_speech({})["tts"][0] == "x/m0"
    monkeypatch.setattr(sync, "_load", lambda url: {"data": []})
    assert sync.fetch_openrouter_speech({"tts": ["c/d"]}) == {"tts": ["c/d"]}

    lifecycle = {"source": "s", "models": rows, "openrouter_speech": {"stt": ["openai/gpt-transcribe"], "tts": ["google/x"]}}
    assert json.loads(sync.dump_lifecycle(lifecycle))["openrouter_speech"]["tts"] == ["google/x"]
    const_file = tmp_path / "const.py"
    const_file.write_text(
        'API_OPENAI = "openai"\nAPI_OPENROUTER = "openrouter"\nAPI_COMPATIBLE = "compatible"\n'
        '_STT_MODEL = {API_OPENAI: "whisper-1", API_COMPATIBLE: "whisper-1"}\n'
        '_TTS_MODEL_CHOICES = {API_OPENROUTER: ["google/x", "openai/gpt-4o-mini-tts"]}\n',
        encoding="utf-8",
    )
    text = sync.report(lifecycle, TODAY, const_file)
    assert "`whisper-1` (openai speech-to-text default): shuts down 2027-02-26 → `gpt-transcribe`" in text
    assert "compatible" not in text
    assert "`openai/gpt-4o-mini-tts` (openrouter text-to-speech): no longer listed by OpenRouter" in text
    assert "`google/x`" not in text

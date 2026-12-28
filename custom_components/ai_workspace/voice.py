"""Speech through Home Assistant engines. Playback does not need HTTPS. Recording does."""

from __future__ import annotations

import base64
import re
import sys
import wave
from array import array
from io import BytesIO

from homeassistant.core import HomeAssistant

from .const import DOMAIN, STT_BROWSER, TTS_OFF, is_placeholder_tts

_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL = re.compile(r"https?://\S+")
_MARK = re.compile(r"[*_`#~]+")
_ARROW = re.compile(r"[→➡➜➤▶►▸▹↦⇒]+")
_RULE = re.compile(r"^\s*[-*_]{3,}\s*$", re.MULTILINE)
_NUMBERED = re.compile(r"^\d+\.\s")
_END_MARKS = (".", "!", "?", ":", ";", ",", "…")
_PCM_RATE = re.compile(r"rate=(\d+)", re.I)


def pcm_wav(pcm: bytes, *, sample_rate: int = 24000, channels: int = 1, sample_width: int = 2) -> bytes:
    """Wrap raw PCM in a WAV header so Home Assistant can play it."""
    buf = BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(max(1, int(channels)))
        handle.setsampwidth(max(1, int(sample_width)))
        handle.setframerate(max(1, int(sample_rate)))
        handle.writeframes(pcm)
    return buf.getvalue()


def gemini_speech_style(speed: float) -> str:
    """Gemini TTS has no numeric speed field. Map 1×–4× onto speech_metadata.style."""
    try:
        value = float(speed)
    except (TypeError, ValueError):
        return ""
    if abs(value - 1.0) < 0.05:
        return ""
    if value >= 3.5:
        return "speaking extremely fast"
    if value >= 2.5:
        return "speaking very rapidly"
    if value >= 1.75:
        return "speaking rapidly"
    if value >= 1.4:
        return "speaking quickly"
    if value > 1.05:
        return "speaking slightly quickly"
    if value <= 0.4:
        return "speaking extremely slowly"
    if value <= 0.7:
        return "speaking slowly"
    return "speaking slightly slowly"


def gemini_speech_payload(
    text: str, voice: str, language: str = "", speed: float = 1.0, *, plain: bool = False
) -> dict:
    """generateContent body for Gemini TTS. plain=True leaves out languageCode and the style hint.

    The 3.8 TTS models detect the language themselves; plain is the retry when a model refuses
    the extra fields (HTTP 400).
    """
    from .const import DEFAULT_GEMINI_TTS_VOICE, gemini_speech_language

    spoken = "" if plain else gemini_speech_language(language)
    name = str(voice or DEFAULT_GEMINI_TTS_VOICE).strip() or DEFAULT_GEMINI_TTS_VOICE
    config: dict = {
        "responseModalities": ["AUDIO"],
        "speechConfig": {
            "voiceConfig": {
                "prebuiltVoiceConfig": {"voiceName": name},
            }
        },
    }
    if spoken:
        config["speechConfig"]["languageCode"] = spoken
    part: dict = {"text": str(text or "")}
    style = "" if plain else gemini_speech_style(speed)
    if style:
        part["speech_metadata"] = {"style": style}
    return {
        "contents": [{"role": "user", "parts": [part]}],
        "generationConfig": config,
    }


XAI_TTS_MAX_CHARS = 60_000


def xai_speech_payload(text: str, voice: str, language: str = "", speed: float = 1.0) -> dict:
    """Body for xAI POST /v1/tts. MP3 24 kHz; speed only when not normal (0.7 to 1.5)."""
    from .const import DEFAULT_XAI_TTS_VOICE, xai_speech_language

    payload = {
        "text": str(text or "")[:XAI_TTS_MAX_CHARS],
        "voice_id": (str(voice or "").strip() or DEFAULT_XAI_TTS_VOICE).casefold(),
        "language": xai_speech_language(language),
        "output_format": {"codec": "mp3", "sample_rate": 24000, "bit_rate": 128000},
    }
    try:
        rate = float(speed or 1.0)
    except (TypeError, ValueError):
        rate = 1.0
    rate = max(0.7, min(1.5, rate))
    if abs(rate - 1.0) > 0.01:
        payload["speed"] = rate
    return payload


def gemini_transcribe_payload(audio: bytes, mime: str, language: str = "") -> dict:
    from .const import gemini_speech_language

    spoken = gemini_speech_language(language) if str(language or "").strip() else ""
    if spoken:
        instruction = (
            f"Transcribe this audio. The spoken language is {spoken}. "
            "Reply with the transcript only. Do not add commentary, labels, or quotation marks."
        )
    else:
        instruction = (
            "Transcribe this audio. Reply with the transcript only. "
            "Do not add commentary, labels, or quotation marks."
        )
    return {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": instruction},
                    {
                        "inlineData": {
                            "mimeType": str(mime or "audio/wav"),
                            "data": base64.b64encode(bytes(audio or b"")).decode("ascii"),
                        }
                    },
                ],
            }
        ]
    }


def is_gemini_transcribe_model(model: str) -> bool:
    """gemini-transcribe-1 and gemini-*-transcribe: dedicated speech-to-text, no prompt needed."""
    name = str(model or "").strip().lower().rsplit("/", 1)[-1]
    return "transcribe" in name and "live" not in name


def gemini_transcription_payload(audio: bytes, mime: str, language: str = "", *, hints: bool = True) -> dict:
    """generateContent body for gemini-transcribe-1: the audio only, verbatim mode, a language hint.

    aistudio.google.com/docs/transcribe: generationConfig.audioTranscriptionConfig (mode VERBATIM
    is the default; languageCodes as BCP-47, empty = detect). hints=False sends no config at all.
    """
    from .const import gemini_speech_language

    body: dict = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": str(mime or "audio/wav"),
                            "data": base64.b64encode(bytes(audio or b"")).decode("ascii"),
                        }
                    }
                ],
            }
        ]
    }
    spoken = gemini_speech_language(language) if hints and str(language or "").strip() else ""
    if spoken:
        body["generationConfig"] = {"audioTranscriptionConfig": {"languageCodes": [spoken]}}
    return body


def gemini_transcript_text(payload: dict) -> str:
    """Transcript from gemini-transcribe-1: audioTranscription.text per part, joined with spaces."""
    if not isinstance(payload, dict):
        return ""
    bits: list[str] = []
    for cand in payload.get("candidates") or []:
        content = cand.get("content") if isinstance(cand, dict) else None
        if not isinstance(content, dict):
            continue
        for part in content.get("parts") or []:
            if not isinstance(part, dict) or part.get("thought"):
                continue
            block = part.get("audioTranscription") or part.get("audio_transcription")
            text = block.get("text") if isinstance(block, dict) else part.get("text")
            if isinstance(text, str) and text.strip():
                bits.append(text.strip())
    return " ".join(bits).strip()


def openai_transcription_fields(
    model: str, provider: str, language: str = "", *, hints: bool = True
) -> list[tuple[str, str]]:
    """Form fields besides the file for POST /audio/transcriptions.

    gpt-transcribe takes `languages` (an array, sent as languages[]) instead of `language`;
    sending both is an error. OpenRouter and custom servers keep the single `language`.
    """
    from .const import API_OPENAI

    fields = [("model", str(model or "")), ("response_format", "json")]
    lang = str(language or "").split("-", 1)[0].split("_", 1)[0].strip().lower() if hints else ""
    if not lang:
        return fields
    name = str(model or "").strip().lower().rsplit("/", 1)[-1]
    if provider == API_OPENAI and name.startswith("gpt-transcribe"):
        fields.append(("languages[]", lang))
    else:
        fields.append(("language", lang))
    return fields


def gemini_response_text(payload: dict) -> str:
    """Plain text from a Gemini generateContent reply, skipping thought parts."""
    if not isinstance(payload, dict):
        return ""
    bits: list[str] = []
    for cand in payload.get("candidates") or []:
        content = cand.get("content") if isinstance(cand, dict) else None
        if not isinstance(content, dict):
            continue
        for part in content.get("parts") or []:
            if not isinstance(part, dict) or part.get("thought"):
                continue
            text = part.get("text")
            if isinstance(text, str) and text.strip():
                bits.append(text.strip())
    return "\n".join(bits).strip()


def gemini_inline_audio(payload: dict) -> bytes:
    """Decode Gemini generateContent audio (WAV or raw PCM) to a WAV body."""
    if not isinstance(payload, dict):
        return b""
    for cand in payload.get("candidates") or []:
        content = cand.get("content") if isinstance(cand, dict) else None
        if not isinstance(content, dict):
            continue
        for part in content.get("parts") or []:
            if not isinstance(part, dict):
                continue
            inline = part.get("inlineData") or part.get("inline_data") or {}
            if not isinstance(inline, dict):
                continue
            raw = inline.get("data")
            if not raw:
                continue
            try:
                audio = base64.b64decode(raw)
            except (ValueError, TypeError):
                continue
            if not audio:
                continue
            mime = str(inline.get("mimeType") or inline.get("mime_type") or "")
            if audio.startswith(b"RIFF") or "wav" in mime.casefold():
                return audio
            rate = 24000
            found = _PCM_RATE.search(mime)
            if found:
                rate = int(found.group(1))
            return pcm_wav(audio, sample_rate=rate)
    return b""


def match_speech_language(requested: str, supported: list[str] | tuple[str, ...] | None, default: str = "") -> str:
    """Map de-DE / de_DE onto what the engine actually lists (de, de_DE, …)."""
    tags = [str(item).strip() for item in (supported or []) if str(item).strip()]
    wanted = str(requested or "").replace("_", "-").strip()
    if wanted and wanted in tags:
        return wanted
    underscored = wanted.replace("-", "_")
    if underscored and underscored in tags:
        return underscored
    primary = wanted.split("-", 1)[0].casefold() if wanted else ""
    if primary:
        for tag in tags:
            norm = tag.replace("_", "-").casefold()
            if norm == wanted.casefold() or norm.split("-", 1)[0] == primary:
                return tag
    if default in tags:
        return default
    if default:
        return default
    return wanted or (tags[0] if tags else "")


_TABLE_LINE = re.compile(
    r"""
    ^\s*
    (
      \|.*\|                                 # | cell | cell |
      | \|?[\s:|-]*---[\s:|-]*               # --- | ---
      | [^\n|]+\s\|\s[^\n|]+(\s\|\s[^\n|]*)* # cell | cell
    )
    \s*$
    """,
    re.VERBOSE,
)


def _without_tables(text: str) -> str:
    """Keep the intro and closing line; skip markdown tables in between."""
    kept: list[str] = []
    for line in str(text or "").splitlines():
        if _TABLE_LINE.match(line):
            continue
        kept.append(line)
    return "\n".join(kept)


def speech_text(text: str, *, natural: bool = True) -> str:
    """Plain words for TTS — skip tables, markdown, links, and decorative symbols."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    if not natural:
        return raw[:4000]
    out = _without_tables(raw)
    out = _LINK.sub(r"\1", out)
    out = _URL.sub("", out)
    out = _MARK.sub("", out)
    out = _ARROW.sub(" ", out)
    out = _RULE.sub("", out)
    out = re.sub(r"^\s*>\s?", "", out, flags=re.MULTILINE)
    lines = [" ".join(line.split()) for line in out.splitlines()]
    # Keep "1." (some engines say "first"); end the item so it does not run into the next number.
    lines = [f"{line}." if _NUMBERED.match(line) and not line.endswith(_END_MARKS) else line for line in lines]
    return "\n".join(line for line in lines if line).strip()[:4000]


def _speech_rows(hass: HomeAssistant, kind: str) -> list[tuple[str, str, str]]:
    """(engine id, label, platform) of every HA speech engine of one kind (stt / tts)."""
    rows: list[tuple[str, str, str]] = []
    try:
        if kind == "stt":
            from homeassistant.components.stt import DATA_COMPONENT, DATA_PROVIDERS

            legacy = hass.data.get(DATA_PROVIDERS) or {}
        else:
            from homeassistant.components.tts import DATA_COMPONENT, DATA_TTS_MANAGER

            manager = hass.data.get(DATA_TTS_MANAGER)
            legacy = getattr(manager, "providers", {}) if manager is not None else {}
    except ImportError:
        return rows
    component = hass.data.get(DATA_COMPONENT)
    entities = getattr(component, "entities", []) if component is not None else []
    for entity in entities:
        entity_id = str(getattr(entity, "entity_id", "") or "")
        if not entity_id:
            continue
        name = str(getattr(entity, "name", "") or entity_id)
        device = getattr(entity, "device_info", None) or {}
        device_name = ""
        if isinstance(device, dict):
            device_name = str(device.get("name") or "").strip()
        else:
            device_name = str(getattr(device, "name", "") or "").strip()
        if device_name and name and name.casefold() not in device_name.casefold():
            name = f"{device_name} {name}"
        elif device_name:
            name = device_name
        platform = str(getattr(getattr(entity, "platform", None), "platform_name", "") or "")
        rows.append((entity_id, name, platform))
    for engine_id, provider in legacy.items():
        label = str(getattr(provider, "name", "") or engine_id)
        rows.append((str(engine_id), label, str(engine_id)))
    return rows


async def async_speech_engines(hass: HomeAssistant, kind: str) -> list[dict[str, str]]:
    options = [{"value": STT_BROWSER if kind == "stt" else TTS_OFF, "label": "Browser" if kind == "stt" else "Off"}]
    options.extend({"value": value, "label": label} for value, label, _platform in _speech_rows(hass, kind))
    return options


# Fallback dictation: engines that run in the house first (Wyoming faster-whisper, Vosk, …),
# then anything unknown, cloud services last.
_LOCAL_STT = ("wyoming", "whisper", "vosk", "speech_to_phrase", "speech-to-phrase", "sherpa", "local")
_CLOUD_STT = ("cloud", "google", "azure", "openai", "deepgram", "elevenlabs", "gemini", "assemblyai", DOMAIN)


def stt_rank(entity_id: str, label: str = "", platform: str = "") -> int:
    """0 = local engine, 1 = unknown, 2 = cloud service."""
    hay = f"{platform} {entity_id} {label}".casefold()
    if any(key in hay for key in _LOCAL_STT):
        return 0
    if any(key in hay for key in _CLOUD_STT):
        return 2
    return 1


def stt_fallback_options(stt: list[dict[str, str]]) -> list[dict[str, str]]:
    """Choices for the fallback field: Automatic, None, then every HA speech-to-text engine."""
    from .const import STT_FALLBACK_AUTO, STT_FALLBACK_NONE

    options = [
        {"value": STT_FALLBACK_AUTO, "label": "Automatic"},
        {"value": STT_FALLBACK_NONE, "label": "None"},
    ]
    options.extend(item for item in stt if item.get("value") and item.get("value") != STT_BROWSER)
    return options


def pick_stt_fallback(choice: str, rows: list[tuple[str, str, str]], down: set[str] | None = None) -> str:
    """Engine id for the fallback setting. "none" = off; a saved engine that is gone = automatic."""
    from .const import STT_FALLBACK_AUTO, STT_FALLBACK_NONE

    chosen = str(choice or "").strip() or STT_FALLBACK_AUTO
    if chosen == STT_FALLBACK_NONE:
        return ""
    ids = [row[0] for row in rows]
    if chosen != STT_FALLBACK_AUTO and chosen in ids:
        return chosen
    down = down or set()
    ranked = sorted(rows, key=lambda row: (row[0] in down, stt_rank(*row)))
    return ranked[0][0] if ranked else ""


def stt_fallback_engine(hass: HomeAssistant, settings) -> tuple[str, str]:
    """(engine id, label) the chat records with when browser dictation fails; ("", "") when none.

    Only while "Speech to text" is the browser: a chosen HA engine never needs a fallback.
    """
    if str(getattr(settings, "stt_engine", "") or STT_BROWSER) != STT_BROWSER:
        return "", ""
    rows = _speech_rows(hass, "stt")
    down = set()
    for entity_id, _label, _platform in rows:
        state = hass.states.get(entity_id) if "." in entity_id else None
        if state is not None and state.state == "unavailable":
            down.add(entity_id)
    engine = pick_stt_fallback(str(getattr(settings, "stt_fallback", "") or ""), rows, down)
    if not engine:
        return "", ""
    label = next((row[1] for row in rows if row[0] == engine), engine)
    state = hass.states.get(engine) if "." in engine else None
    friendly = str(state.attributes.get("friendly_name") or "") if state is not None else ""
    return engine, friendly or label


def recording_engine(hass: HomeAssistant, settings) -> str:
    """HA engine for recorded audio: the chosen engine, or the browser fallback."""
    engine = str(getattr(settings, "stt_engine", "") or "")
    if engine and engine != STT_BROWSER:
        return engine
    return stt_fallback_engine(hass, settings)[0]


def _tts_engine_exists(hass: HomeAssistant, engine: str) -> bool:
    chosen = str(engine or "").strip()
    if not chosen or chosen == TTS_OFF:
        return False
    try:
        from homeassistant.helpers import entity_registry as er

        row = er.async_get(hass).async_get(chosen)
    except Exception:
        row = None
    if row is not None:
        return row.domain == "tts" and row.disabled_by is None
    try:
        from homeassistant.components.tts import DATA_COMPONENT, DATA_TTS_MANAGER

        component = hass.data.get(DATA_COMPONENT)
        for entity in getattr(component, "entities", []) or []:
            if str(getattr(entity, "entity_id", "") or "") == chosen:
                return True
        manager = hass.data.get(DATA_TTS_MANAGER)
        providers = getattr(manager, "providers", {}) if manager is not None else {}
        if chosen in providers:
            return True
    except Exception:
        pass
    try:
        return hass.states.get(chosen) is not None
    except Exception:
        return False


def resolved_overlay_tts(hass: HomeAssistant, engine: str) -> str:
    """Keep the saved overlay voice. Off if that engine is gone."""
    chosen = str(engine or "").strip() or TTS_OFF
    if chosen == TTS_OFF:
        return TTS_OFF
    if _tts_engine_exists(hass, chosen):
        return chosen
    return TTS_OFF


def overlay_tts_heavy(hass: HomeAssistant, engine: str) -> bool:
    """True when overlay TTS is an AI Workspace OpenAI-style engine (slow per clip)."""
    chosen = str(engine or "").strip()
    if not chosen or chosen == TTS_OFF or is_placeholder_tts(chosen):
        return False
    try:
        from homeassistant.helpers import entity_registry as er

        row = er.async_get(hass).async_get(chosen)
    except Exception:
        row = None
    if row is None:
        return False
    return str(getattr(row, "platform", "") or "") == DOMAIN


STT_RATE = 16000
_FFMPEG_TIMEOUT = 60


def wav_pcm(audio: bytes) -> tuple[bytes, int, int, int]:
    """(frames, sample rate, channels, sample width in bytes) of a WAV file."""
    with wave.open(BytesIO(audio), "rb") as handle:
        return (
            handle.readframes(handle.getnframes()),
            handle.getframerate(),
            handle.getnchannels(),
            handle.getsampwidth(),
        )


def _samples(pcm: bytes, width: int) -> list[int]:
    """Signed 16-bit samples from 8/16/24/32-bit little-endian PCM (8-bit WAV is unsigned)."""
    if width == 2:
        data = array("h")
        data.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        if sys.byteorder == "big":
            data.byteswap()
        return data.tolist()
    if width == 1:
        return [(byte - 128) << 8 for byte in pcm]
    if width in (3, 4):
        out = []
        for i in range(0, len(pcm) - width + 1, width):
            out.append(int.from_bytes(pcm[i : i + width], "little", signed=True) >> (8 * (width - 2)))
        return out
    raise RuntimeError("Recorded audio has a sample size this engine does not accept.")


def pcm16_mono(pcm: bytes, rate: int, channels: int, width: int, target_rate: int = STT_RATE) -> bytes:
    """16-bit mono PCM at target_rate: what Home Assistant speech engines take (Wyoming: 16 kHz)."""
    samples = _samples(pcm, width)
    channels = max(1, int(channels or 1))
    if channels > 1:
        frames = len(samples) // channels
        samples = [sum(samples[i * channels : (i + 1) * channels]) // channels for i in range(frames)]
    rate = int(rate or target_rate)
    if rate != target_rate and samples:
        samples = _resample(samples, rate, target_rate)
    out = array("h", (max(-32768, min(32767, int(value))) for value in samples))
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def _resample(samples: list[int], src: int, dst: int) -> list[int]:
    """Linear resampling; going down first averages over the step so speech keeps no aliasing hiss."""
    try:
        import numpy as np
    except ImportError:
        np = None
    count = max(1, int(round(len(samples) * dst / src)))
    step = src / dst
    if np is not None:
        data = np.asarray(samples, dtype=np.float64)
        width = int(round(step))
        if width > 1:
            data = np.convolve(data, np.ones(width) / width, mode="same")
        where = np.arange(count) * step
        return np.rint(np.interp(where, np.arange(len(data)), data)).astype(np.int64).tolist()
    width = int(round(step))
    if width > 1:
        smooth = []
        total = 0
        for i, value in enumerate(samples):
            total += value
            if i >= width:
                total -= samples[i - width]
            smooth.append(total / min(i + 1, width))
        samples = smooth
    last = len(samples) - 1
    out = []
    for i in range(count):
        pos = i * step
        left = int(pos)
        if left >= last:
            out.append(int(samples[last]))
            continue
        frac = pos - left
        out.append(int(round(samples[left] * (1 - frac) + samples[left + 1] * frac)))
    return out


def is_wav(audio: bytes) -> bool:
    return len(audio) >= 12 and audio[:4] == b"RIFF" and audio[8:12] == b"WAVE"


async def _ffmpeg_pcm(hass: HomeAssistant, audio: bytes, rate: int) -> bytes:
    """Decode compressed recordings (MediaRecorder webm/opus, ogg, mp4) to 16-bit mono PCM."""
    import asyncio

    binary = "ffmpeg"
    try:
        from homeassistant.components.ffmpeg import get_ffmpeg_manager

        binary = get_ffmpeg_manager(hass).binary or binary
    except Exception:
        pass
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            str(rate),
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise RuntimeError("This recording format needs ffmpeg, which is not available.") from exc
    try:
        out, _err = await asyncio.wait_for(proc.communicate(audio), _FFMPEG_TIMEOUT)
    except asyncio.TimeoutError as exc:
        proc.kill()
        raise RuntimeError("Converting the recording took too long.") from exc
    if proc.returncode != 0 or not out:
        raise RuntimeError("Could not read the recorded audio.")
    return out


def pick_sample_rate(supported, current: int = 0) -> int:
    """16 kHz when the engine takes it (Whisper's own rate), else the recording's, else the nearest."""
    rates = sorted({int(item) for item in supported or []})
    if not rates or STT_RATE in rates:
        return STT_RATE
    if current in rates:
        return current
    return min(rates, key=lambda value: (abs(value - STT_RATE), value))


async def async_stt_pcm(hass: HomeAssistant, audio: bytes, supported_rates=None) -> tuple[bytes, int]:
    """(16-bit mono PCM, sample rate) for a recording (WAV of any rate/width, or webm/ogg via ffmpeg)."""
    if not audio:
        raise RuntimeError("No audio.")
    if is_wav(audio):
        try:
            pcm, rate, channels, width = wav_pcm(audio)
        except (wave.Error, EOFError) as exc:
            raise RuntimeError("Could not read the recorded audio.") from exc
        target = pick_sample_rate(supported_rates, rate)
        if rate == target and channels == 1 and width == 2:
            return pcm, target
        return await hass.async_add_executor_job(pcm16_mono, pcm, rate, channels, width, target), target
    target = pick_sample_rate(supported_rates)
    return await _ffmpeg_pcm(hass, audio, target), target


def _engine_language(engine, requested: str, fallback: str) -> str:
    supported = list(getattr(engine, "supported_languages", None) or [])
    default = str(getattr(engine, "default_language", "") or "") or fallback
    return match_speech_language(requested or fallback, supported, default)


async def async_transcribe(hass: HomeAssistant, engine_id: str, audio: bytes, language: str) -> str:
    """Recorded audio through a Home Assistant speech-to-text engine.

    Engines take raw PCM chunks with metadata (format WAV, codec PCM), like the Assist pipeline
    sends them; Wyoming (faster-whisper) reads them as 16 kHz, 16-bit mono whatever the header says,
    so the recording is converted to exactly that first.
    """
    from homeassistant.components.stt import (
        AudioBitRates,
        AudioChannels,
        AudioCodecs,
        AudioFormats,
        AudioSampleRates,
        SpeechMetadata,
        SpeechResultState,
        async_get_speech_to_text_engine,
    )

    engine = async_get_speech_to_text_engine(hass, engine_id)
    if engine is None:
        raise RuntimeError("That speech-to-text engine is not available.")
    pcm, rate = await async_stt_pcm(hass, audio, getattr(engine, "supported_sample_rates", None))
    if not pcm:
        raise RuntimeError("No audio.")
    sample = next((item for item in AudioSampleRates if int(item) == rate), None)
    if sample is None:
        raise RuntimeError("Recorded audio is not a sample rate this engine accepts.")
    spoken = _engine_language(engine, language, str(hass.config.language or "en"))

    async def chunks():
        step = rate * 2  # one second per chunk
        for start in range(0, len(pcm), step):
            yield pcm[start : start + step]

    metadata = SpeechMetadata(
        language=spoken or hass.config.language or "en",
        format=AudioFormats.WAV,
        codec=AudioCodecs.PCM,
        bit_rate=AudioBitRates.BITRATE_16,
        sample_rate=sample,
        channel=AudioChannels.CHANNEL_MONO,
    )
    result = await engine.async_process_audio_stream(metadata, chunks())
    if getattr(result, "result", None) != SpeechResultState.SUCCESS:
        raise RuntimeError("Speech-to-text did not understand that.")
    return str(getattr(result, "text", "") or "").strip()


async def async_speak(
    hass: HomeAssistant,
    engine_id: str,
    text: str,
    language: str,
    *,
    natural: bool = True,
) -> tuple[bytes, str]:
    from homeassistant.components.tts import async_create_stream

    try:
        from homeassistant.components.tts.helper import get_engine_instance
    except ImportError:
        get_engine_instance = None

    message = speech_text(text, natural=natural)
    if not message:
        return b"", ""
    engine = get_engine_instance(hass, engine_id) if get_engine_instance else None
    spoken = _engine_language(engine, language, str(hass.config.language or "en")) if engine is not None else (
        language or hass.config.language or "en"
    )
    getter = getattr(engine, "async_internal_get_tts_audio", None) if engine is not None else None
    if callable(getter):
        options = dict(getattr(engine, "default_options", None) or {})
        extension, data = await getter(message, spoken or "", options)
        if not data:
            raise RuntimeError("Text-to-speech returned no audio.")
        ext = str(extension or "mp3").lstrip(".")
        mime = f"audio/{'mpeg' if ext == 'mp3' else ext}"
        return data, mime
    stream = async_create_stream(hass, engine_id, spoken or None)
    stream.async_set_message(message)
    chunks = getattr(stream, "async_stream_result", None)
    if not callable(chunks):
        raise RuntimeError("Text-to-speech returned no audio.")
    data = b"".join([piece async for piece in chunks()])
    if not data:
        raise RuntimeError("Text-to-speech returned no audio.")
    ext = str(getattr(stream, "extension", "") or "mp3").lstrip(".")
    mime = str(getattr(stream, "content_type", "") or "") or f"audio/{ext or 'mpeg'}"
    return data, mime

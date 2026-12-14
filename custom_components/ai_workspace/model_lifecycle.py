"""Deprecated and shut-down models: marks in the pickers, a hint on errors, one repair per agent.

model_lifecycle.json (scripts/sync_model_prices.py) holds the shutdown date per model id
(LiteLLM `deprecation_date`) plus the replacement to offer. OpenAI's own /models rows can carry
`shutdown_date`; those dates win (note_live_dates). A model is

- "deprecated" before its shutdown date, or after it when the provider redirects the old id,
- "retired" from the shutdown date on: requests fail, so lists hide it.

The configured model is never switched silently: a repair offers the replacement, the user confirms.

Speech models (speech-to-text, text-to-speech) get the same treatment, one repair per agent and
option. OpenRouter's speech lists (synced weekly into `openrouter_speech`) also count: a model
OpenRouter no longer lists is shut down there, whatever the original provider's date says.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .const import (
    API_AZURE,
    API_COMPATIBLE,
    API_OLLAMA,
    API_OPENROUTER,
    CONF_MODEL,
    CONF_STT_MODEL,
    CONF_TTS_MODEL,
    CONF_TTS_VOICE,
    DOMAIN,
    MODE_CURSOR,
    default_stt_model,
    default_tts_model,
    provider_has_tts_model,
    stt_model_choices,
    tts_model_choices,
    tts_voices,
)

_LOGGER = logging.getLogger(__name__)

DEPRECATED = "deprecated"
RETIRED = "retired"
ISSUE_PREFIX = "model_lifecycle_"
# Cursor serves its own model list; Ollama, Azure and custom servers name their own models.
_NOT_TRACKED = {MODE_CURSOR, API_OLLAMA, API_AZURE, API_COMPATIBLE}
_DATED = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")
# Provider wording for a model that is gone (404 not_found_error, "does not exist", ...).
_GONE = re.compile(
    r"model_not_found|not_found_error|model[^.]{0,80}(not (been )?found|does not exist|no longer|"
    r"deprecated|retired|decommissioned|shut ?down|not supported|unknown)|(unknown|invalid) model",
    re.IGNORECASE,
)


STT = "stt"
TTS = "tts"
SPEECH_OPTION = {STT: CONF_STT_MODEL, TTS: CONF_TTS_MODEL}


def _read() -> dict:
    """Read at import, off the event loop."""
    try:
        raw = json.loads(Path(__file__).with_name("model_lifecycle.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _load(raw: dict | None = None) -> dict[str, dict]:
    rows = (raw if raw is not None else _read()).get("models")
    return {str(k).lower(): v for k, v in (rows or {}).items() if isinstance(v, dict)}


def _load_openrouter_speech(raw: dict | None = None) -> dict[str, set[str]]:
    """{"stt": ids, "tts": ids} OpenRouter listed at the last sync; empty when unknown."""
    block = (raw if raw is not None else _read()).get("openrouter_speech")
    out: dict[str, set[str]] = {}
    for kind in (STT, TTS):
        ids = block.get(kind) if isinstance(block, dict) else None
        if isinstance(ids, list) and ids:
            out[kind] = {str(item).strip().lower() for item in ids if str(item).strip()}
    return out


_RAW = _read()
_DATA = _load(_RAW)
_OPENROUTER_SPEECH = _load_openrouter_speech(_RAW)
# Shutdown dates the provider's own /models list reported (OpenAI `shutdown_date`).
_LIVE: dict[str, str] = {}


def _split(model: str) -> tuple[str, str]:
    """("openai/", "gpt-5") for an OpenRouter id; ("", "gpt-5") otherwise."""
    name = str(model or "").strip()
    if name.startswith("models/"):
        name = name[len("models/") :]
    prefix, _, base = name.rpartition("/")
    return (f"{prefix}/" if prefix else ""), base.lower()


def _today(today: date | str | None) -> str:
    if isinstance(today, str):
        return today[:10]
    return (today or datetime.now(timezone.utc).date()).isoformat()


def _day(value: Any) -> str:
    """YYYY-MM-DD from an ISO string or a Unix timestamp; "" when neither."""
    if isinstance(value, bool) or value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value).strip()
    if text.isdigit():
        return _day(int(text))
    return text[:10] if _DAY.match(text) else ""


def note_live_dates(rows: Any) -> None:
    """Remember `shutdown_date` from a provider's /models rows (OpenAI lists it on old models)."""
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        day = _day(row.get("shutdown_date") or row.get("deprecation_date"))
        ident = _split(str(row.get("id") or ""))[1]
        if day and ident:
            _LIVE[ident] = day


def info(model: str) -> dict[str, Any]:
    """{"shutdown", "replacement", "redirect"} for a model id, a dated snapshot or an OpenRouter id."""
    _prefix, name = _split(model)
    if not name:
        return {}
    # OpenRouter writes Claude versions with a dot (anthropic/claude-opus-4.5).
    dashed = name.replace(".", "-") if name.startswith("claude-") else name
    row = _DATA.get(name) or _DATA.get(dashed) or _DATA.get(_DATED.sub("", dashed)) or {}
    live = _LIVE.get(name)
    if live:
        row = {**row, "shutdown": live}
    return dict(row)


def status(model: str, today: date | str | None = None) -> str:
    row = info(model)
    if not row:
        return ""
    day = str(row.get("shutdown") or "")
    if day and day <= _today(today) and not row.get("redirect"):
        return RETIRED
    return DEPRECATED


def replacement(model: str) -> str:
    """The id to switch to, with the same OpenRouter prefix; "" when none is known."""
    prefix, _name = _split(model)
    repl = str(info(model).get("replacement") or "").strip()
    if not repl or status(repl):
        # Never suggest a model that is on its way out itself.
        return ""
    return f"{prefix}{repl}"


def labels(models: list[str], today: date | str | None = None) -> dict[str, dict[str, str]]:
    """{model: {"state", "date", "replacement"}} for the deprecated or retired ones in a list."""
    out: dict[str, dict[str, str]] = {}
    for model in models:
        state = status(model, today)
        if state:
            out[model] = {
                "state": state,
                "date": str(info(model).get("shutdown") or ""),
                "replacement": replacement(model),
            }
    return out


def option_label(model: str, today: date | str | None = None) -> str:
    """Dropdown text: the id, plus a mark and the replacement for a deprecated or retired one."""
    state = status(model, today)
    if not state:
        return model
    mark = "⛔" if state == RETIRED else "⚠"
    repl = replacement(model)
    return f"{model}  {mark} → {repl}" if repl else f"{model}  {mark}"


def gone_hint(model: str, status_code: int, message: str) -> str:
    """For a provider error that says the model is gone: the sentence naming its replacement."""
    if status_code not in {400, 404, 410} or not _GONE.search(str(message or "")):
        return ""
    repl = replacement(model)
    if not repl:
        return ""
    return f"{model} is no longer offered; its replacement is {repl} (agent settings → Model, or Settings → Repairs)."


def with_gone_hint(model: str, status_code: int, message: str) -> str:
    hint = gone_hint(model, status_code, message)
    return f"{message} {hint}".strip() if hint else message


def _speech_default(provider: str, kind: str) -> str:
    return default_stt_model(provider) if kind == STT else default_tts_model(provider)


def _speech_choices(provider: str, kind: str) -> list[str]:
    return stt_model_choices(provider) if kind == STT else tts_model_choices(provider)


def speech_status(provider: str, kind: str, model: str, today: date | str | None = None) -> str:
    """Like status(), plus: a speech model OpenRouter no longer lists is shut down there."""
    name = str(model or "").strip()
    if not name:
        return ""
    listed = _OPENROUTER_SPEECH.get(kind) if provider == API_OPENROUTER else None
    if listed and name.lower() not in listed:
        return RETIRED
    return status(name, today)


def speech_replacement(provider: str, kind: str, model: str, today: date | str | None = None) -> str:
    """What to switch a deprecated speech model to on this provider; "" when nothing fits.

    The provider's own successor when this provider offers it (whisper-1 → gpt-transcribe),
    else the provider's current default (OpenRouter has no OpenAI voice any more → Gemini TTS).
    """
    choices = _speech_choices(provider, kind)
    found = replacement(model)
    if found and found != model and (not choices or found in choices) and not speech_status(provider, kind, found, today):
        return found
    default = _speech_default(provider, kind)
    if default and default != model and not speech_status(provider, kind, default, today):
        return default
    return ""


def speech_issue(agent: Any, kind: str, today: date | str | None = None) -> dict[str, Any] | None:
    """The repair for an agent whose speech-to-text or text-to-speech model is on its way out."""
    provider = str(getattr(agent, "provider", "") or "")
    if provider in _NOT_TRACKED or getattr(agent, "mode", "") == MODE_CURSOR or not getattr(agent, "api_key", ""):
        return None
    if kind == STT:
        if not getattr(agent, "assist_stt", False):
            return None
        model = str(getattr(agent, "stt_model", "") or "").strip()
    else:
        if not getattr(agent, "assist_tts", False) or not provider_has_tts_model(provider):
            return None
        model = str(getattr(agent, "tts_model", "") or "").strip()
    state = speech_status(provider, kind, model, today)
    if not state:
        return None
    # Dropped from OpenRouter's list: the original provider's (later) date would mislead.
    unlisted = state == RETIRED and status(model, today) != RETIRED
    return {
        "issue_id": f"{ISSUE_PREFIX}{getattr(agent, 'subentry_id', '') or getattr(agent, 'id', '')}_{kind}",
        "state": state,
        "kind": kind,
        "provider": provider,
        "model": model,
        "date": "—" if unlisted else str(info(model).get("shutdown") or "—"),
        "replacement": speech_replacement(provider, kind, model, today),
        "agent": str(getattr(agent, "title", "") or getattr(agent, "id", "")),
        "subentry_id": str(getattr(agent, "subentry_id", "") or ""),
    }


def agent_issue(agent: Any, today: date | str | None = None) -> dict[str, Any] | None:
    """The repair for one agent whose configured model is deprecated or retired; None when fine."""
    model = str(getattr(agent, "model", "") or "").strip()
    if not model or getattr(agent, "provider", "") in _NOT_TRACKED or getattr(agent, "mode", "") == MODE_CURSOR:
        return None
    state = status(model, today)
    if not state:
        return None
    return {
        "issue_id": f"{ISSUE_PREFIX}{getattr(agent, 'subentry_id', '') or getattr(agent, 'id', '')}",
        "state": state,
        "model": model,
        "date": str(info(model).get("shutdown") or "—"),
        "replacement": replacement(model),
        "agent": str(getattr(agent, "title", "") or getattr(agent, "id", "")),
        "subentry_id": str(getattr(agent, "subentry_id", "") or ""),
    }


def update_issues(hass: Any, entry: Any, today: date | str | None = None) -> list[str]:
    """Create one repair per agent on a deprecated or retired model; remove the ones that are fixed."""
    from homeassistant.helpers import issue_registry as ir

    from .agents import entry_agents

    wanted: list[str] = []
    for agent in entry_agents(entry):
        for found in (agent_issue(agent, today), speech_issue(agent, STT, today), speech_issue(agent, TTS, today)):
            if found:
                wanted.append(found["issue_id"])
                _create_issue(hass, ir, entry, found)
    registry = ir.async_get(hass)
    for domain, issue_id in list(registry.issues):
        if domain == DOMAIN and issue_id.startswith(ISSUE_PREFIX) and issue_id not in wanted:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    return wanted


def _create_issue(hass: Any, ir: Any, entry: Any, found: dict[str, Any]) -> None:
    repl = found["replacement"]
    fixable = bool(repl and found["subentry_id"])
    kind = found.get("kind") or ""
    # hassfest: an issue has either a description or a fix flow, so two keys per state.
    key = f"{kind}_model_{found['state']}" if kind else f"model_{found['state']}"
    data = {
        "entry_id": entry.entry_id,
        "subentry_id": found["subentry_id"],
        "model": found["model"],
        "replacement": repl,
        "agent": found["agent"],
        "date": found["date"],
    }
    if kind:
        data.update(option=SPEECH_OPTION[kind], provider=found["provider"])
    ir.async_create_issue(
        hass,
        DOMAIN,
        found["issue_id"],
        is_fixable=fixable,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR if found["state"] == RETIRED else ir.IssueSeverity.WARNING,
        translation_key=f"{key}_fix" if fixable else key,
        translation_placeholders={
            "agent": found["agent"],
            "model": found["model"],
            "date": found["date"],
            "replacement": repl or "—",
        },
        data=data,
    )


def switch_model(hass: Any, data: dict[str, Any]) -> bool:
    """Put the replacement on the agent, only while it still uses the model the repair is about.

    `option` names the field (chat model by default, or stt_model / tts_model). An empty speech
    field means the provider default, so it counts as that model. A text-to-speech switch drops
    a voice the new model does not have; the new model's default voice speaks then.
    """
    entry = hass.config_entries.async_get_entry(str(data.get("entry_id") or ""))
    sub = (getattr(entry, "subentries", None) or {}).get(str(data.get("subentry_id") or "")) if entry else None
    option = str(data.get("option") or CONF_MODEL)
    model = str(data.get("model") or "").strip()
    repl = str(data.get("replacement") or "").strip()
    if sub is None or not repl:
        return False
    current = str(sub.data.get(option) or "").strip()
    provider = str(data.get("provider") or "")
    if not current and option in (CONF_STT_MODEL, CONF_TTS_MODEL):
        current = _speech_default(provider, STT if option == CONF_STT_MODEL else TTS)
    if current != model:
        return False
    new = {**sub.data, option: repl}
    if option == CONF_TTS_MODEL:
        voice = str(sub.data.get(CONF_TTS_VOICE) or "").strip()
        known = {name.casefold() for name in tts_voices(provider, repl)}
        if voice and known and voice.casefold() not in known:
            new[CONF_TTS_VOICE] = ""
    hass.config_entries.async_update_subentry(entry, sub, data=new)
    _LOGGER.info("AI Workspace agent %s: %s %s replaced by %s (repair)", sub.title, option, model, repl)
    return True

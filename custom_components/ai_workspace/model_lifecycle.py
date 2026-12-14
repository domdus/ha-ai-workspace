"""Deprecated and shut-down models: marks in the pickers, a hint on errors, one repair per agent.

model_lifecycle.json (scripts/sync_model_prices.py) holds the shutdown date per model id
(LiteLLM `deprecation_date`) plus the replacement to offer. OpenAI's own /models rows can carry
`shutdown_date`; those dates win (note_live_dates). A model is

- "deprecated" before its shutdown date, or after it when the provider redirects the old id,
- "retired" from the shutdown date on: requests fail, so lists hide it.

The configured model is never switched silently: a repair offers the replacement, the user confirms.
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
    CONF_MODEL,
    DOMAIN,
    MODE_CURSOR,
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


def _load() -> dict[str, dict]:
    """Read at import, off the event loop."""
    try:
        raw = json.loads(Path(__file__).with_name("model_lifecycle.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = raw.get("models") if isinstance(raw, dict) else None
    return {str(k).lower(): v for k, v in (rows or {}).items() if isinstance(v, dict)}


_DATA = _load()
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
        found = agent_issue(agent, today)
        if not found:
            continue
        wanted.append(found["issue_id"])
        repl = found["replacement"]
        fixable = bool(repl and found["subentry_id"])
        ir.async_create_issue(
            hass,
            DOMAIN,
            found["issue_id"],
            is_fixable=fixable,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR if found["state"] == RETIRED else ir.IssueSeverity.WARNING,
            # hassfest: an issue has either a description or a fix flow, so two keys per state.
            translation_key=f"model_{found['state']}_fix" if fixable else f"model_{found['state']}",
            translation_placeholders={
                "agent": found["agent"],
                "model": found["model"],
                "date": found["date"],
                "replacement": repl or "—",
            },
            data={
                "entry_id": entry.entry_id,
                "subentry_id": found["subentry_id"],
                "model": found["model"],
                "replacement": repl,
                "agent": found["agent"],
                "date": found["date"],
            },
        )
    registry = ir.async_get(hass)
    for domain, issue_id in list(registry.issues):
        if domain == DOMAIN and issue_id.startswith(ISSUE_PREFIX) and issue_id not in wanted:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    return wanted


def switch_model(hass: Any, data: dict[str, Any]) -> bool:
    """Put the replacement on the agent, only while it still uses the model the repair is about."""
    entry = hass.config_entries.async_get_entry(str(data.get("entry_id") or ""))
    sub = (getattr(entry, "subentries", None) or {}).get(str(data.get("subentry_id") or "")) if entry else None
    model = str(data.get("model") or "").strip()
    repl = str(data.get("replacement") or "").strip()
    if sub is None or not repl or str(sub.data.get(CONF_MODEL) or "").strip() != model:
        return False
    hass.config_entries.async_update_subentry(entry, sub, data={**sub.data, CONF_MODEL: repl})
    _LOGGER.info("AI Workspace agent %s: model %s replaced by %s (repair)", sub.title, model, repl)
    return True

"""Claude fields that left the App options in 1.6.0b12: read the old values once more, quietly.

Up to 1.6.0b11 the App had claude_oauth_token, anthropic_api_key and claude_model. Since then
Claude signs in on the agent in Home Assistant (Claude Code keeps its own login), and Docker
runtimes use CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY / CLAUDE_MODEL.

So nobody loses Claude on update:

* A Plan token in the old options keeps working (read, never copied) until the user signs in through
  Claude Code's own login (app.claude_login), which retires it.
* An old Anthropic API key and Claude model keep working as a fallback, without a field.

The Supervisor writes /data/options.json through the App's schema on every start, so fields that
left the schema are no longer in that file. The App's stored options still have them, and an App
may read its own info (``/addons/self/info``) with the SUPERVISOR_TOKEN it always gets. Both
places are read; the file wins. Nothing here is ever logged except which fields were found.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from dataclasses import replace
from typing import Any

from app.settings import LEGACY_CLAUDE_OPTIONS, Settings

logger = logging.getLogger(__name__)

_SUPERVISOR = "http://supervisor"


def supervisor_options(timeout: float = 3.0) -> dict[str, Any]:
    """The App's stored options from the Supervisor, or {} outside Home Assistant OS or on any error."""
    token = os.environ.get("SUPERVISOR_TOKEN", "").strip()
    if not token:
        return {}
    base = (os.environ.get("SUPERVISOR_URL", "").strip() or _SUPERVISOR).rstrip("/")
    request = urllib.request.Request(
        f"{base}/addons/self/info",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310 - fixed Supervisor URL
            body = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception as exc:  # noqa: BLE001 - optional, a start must never fail here
        logger.debug("Supervisor App info not available: %s", type(exc).__name__)
        return {}
    data = body.get("data") if isinstance(body, dict) else None
    options = data.get("options") if isinstance(data, dict) else None
    return dict(options) if isinstance(options, dict) else {}


def _text(options: dict[str, Any], key: str) -> str:
    return str((options or {}).get(key) or "").strip()


def with_legacy_options(settings: Settings, stored: dict[str, Any] | None) -> Settings:
    """Fill what /data/options.json no longer carries from the App's stored options.

    Environment variables and the file come first (they are already in ``settings``).
    """
    stored = stored or {}
    changes: dict[str, Any] = {}
    found = list(settings.legacy_claude_options)
    for key, attr, current in (
        ("claude_oauth_token", "legacy_claude_token", settings.legacy_claude_token),
        ("anthropic_api_key", "anthropic_api_key", settings.anthropic_api_key),
        ("claude_model", "claude_model", settings.claude_model),
    ):
        value = _text(stored, key)
        if value and not current:
            changes[attr] = value
            if key not in found:
                found.append(key)
    if not changes:
        return settings
    ordered = tuple(key for key in LEGACY_CLAUDE_OPTIONS if key in found)
    return replace(settings, **changes, legacy_claude_options=ordered)


_TOKEN_NOTE = (
    "the old Plan token keeps working until you sign in with Claude again on the agent "
    "(the new sign-in runs Claude Code's own login and then retires the old token)"
)


def apply_legacy_options(settings: Settings, stored: dict[str, Any] | None = None) -> Settings:
    """Runtime start: merge the old options, move the Plan token, say so once in the log."""
    settings = with_legacy_options(settings, stored)
    found = list(settings.legacy_claude_options)
    if not found:
        return settings
    notes = [_TOKEN_NOTE] if "claude_oauth_token" in found else []
    if "anthropic_api_key" in found:
        notes.append("the Anthropic API key is still used when nobody signed in")
    if "claude_model" in found:
        notes.append("the Claude model is still the default")
    logger.info(
        "Old Claude App options found (%s). The App no longer shows them: sign in with Claude on the agent "
        "in Home Assistant (Docker: CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY / CLAUDE_MODEL). %s.",
        ", ".join(found),
        _sentence("; ".join(notes)) or "Nothing else to do",
    )
    return settings



def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]

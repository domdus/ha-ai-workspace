"""Repair notices about the Runtime's Claude plan sign-in.

1. ``claude_signin_expiring``: a few weeks before the sign-in runs out. The Runtime reports the date
   Claude Code gives in ``claude auth status`` (GET /api/auth/claude, never a token).
2. ``claude_relogin`` (1.6.6b2): Claude plan sign-in now runs through the unmodified Claude Code CLI
   (``claude auth login``), which keeps its own login; Anthropic's rules do not let third-party code
   hold Claude.ai tokens. Setups from before still use an old Plan token (in the Runtime's data folder
   or on an agent here). That keeps working, but this notice asks to sign in again. Once the Runtime
   reports Claude Code's own sign-in, plan tokens are removed from the agents and the notice goes.

Home Assistant checks this a few times a day while a Claude (runtime) agent exists.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

ISSUE_ID = "claude_signin_expiring"
RELOGIN_ID = "claude_relogin"
WARN_DAYS = 30
_CHECK_EVERY = 6 * 3600
_CHECKED = f"{DOMAIN}_claude_signin_checked"


def days_left(status: dict[str, Any] | None, now: datetime | None = None) -> tuple[int, str] | None:
    """(whole days until the sign-in runs out, date) for a Runtime signed in here; else None."""
    if not isinstance(status, dict) or status.get("credential") != "signed-in":
        return None
    signed = status.get("signed_in")
    expires = str((signed or {}).get("expires_at") or "") if isinstance(signed, dict) else ""
    try:
        when = datetime.fromisoformat(expires)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return int((when - current).total_seconds() // 86400), when.date().isoformat()


def update_issue(hass: HomeAssistant, left: tuple[int, str] | None) -> None:
    """Show the notice from WARN_DAYS before the date (and after it); remove it otherwise."""
    if left is None or left[0] > WARN_DAYS:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_ID)
        return
    days, date = left
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR if days < 0 else ir.IssueSeverity.WARNING,
        translation_key=ISSUE_ID,
        translation_placeholders={"date": date, "days": str(max(days, 0))},
    )


def is_plan_token(key: object) -> bool:
    return str(key or "").strip().startswith("sk-ant-oat")


def cli_signed_in(status: dict[str, Any] | None) -> bool:
    """The Runtime runs on Claude Code's own sign-in (1.6.6b2+), not on an old token."""
    if not isinstance(status, dict) or status.get("credential") != "signed-in" or status.get("legacy"):
        return False
    signed = status.get("signed_in")
    return isinstance(signed, dict) and signed.get("by") == "claude-code"


def agents_with_plan_tokens(hass: HomeAssistant) -> list[tuple[Any, Any]]:
    """(entry, subentry) of every Claude agent that still carries a Plan token from before 1.6.6b2."""
    from .const import CONF_CLAUDE_API_KEY

    found = []
    entries = getattr(hass, "config_entries", None)
    if entries is None:
        return found
    for entry in entries.async_entries(DOMAIN):
        for sub in getattr(entry, "subentries", {}).values():
            if is_plan_token((sub.data or {}).get(CONF_CLAUDE_API_KEY)):
                found.append((entry, sub))
    return found


def remove_plan_tokens(hass: HomeAssistant) -> int:
    """After Claude Code's own sign-in: drop the old Plan tokens from the agents (the sign-in replaces them)."""
    from .const import CONF_CLAUDE_API_KEY

    removed = 0
    for entry, sub in agents_with_plan_tokens(hass):
        hass.config_entries.async_update_subentry(entry, sub, data={**sub.data, CONF_CLAUDE_API_KEY: ""})
        removed += 1
    if removed:
        _LOGGER.info("Removed the old Claude Plan token from %s agent(s); they use the Runtime's sign-in now", removed)
    return removed


def needs_relogin(hass: HomeAssistant, status: dict[str, Any] | None) -> bool:
    """An old Plan token is still in use: on the Runtime, or on an agent here."""
    if cli_signed_in(status):
        return False
    if isinstance(status, dict) and status.get("legacy"):
        return True
    return bool(agents_with_plan_tokens(hass))


def update_relogin(hass: HomeAssistant, status: dict[str, Any] | None) -> None:
    """Show, or clear and clean up, the "sign in to Claude again" notice for this Runtime status."""
    if cli_signed_in(status):
        remove_plan_tokens(hass)
        ir.async_delete_issue(hass, DOMAIN, RELOGIN_ID)
        return
    if not needs_relogin(hass, status):
        ir.async_delete_issue(hass, DOMAIN, RELOGIN_ID)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        RELOGIN_ID,
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=RELOGIN_ID,
        learn_more_url="https://code.claude.com/docs/en/legal-and-compliance",
    )


def signed_in_again(hass: HomeAssistant, status: dict[str, Any] | None = None) -> None:
    """A new sign-in on the agent form: the notices go now, old Plan tokens leave the agents."""
    try:
        hass.data.pop(_CHECKED, None)
        ir.async_delete_issue(hass, DOMAIN, ISSUE_ID)
        if status is None or cli_signed_in(status):
            remove_plan_tokens(hass)
            ir.async_delete_issue(hass, DOMAIN, RELOGIN_ID)
    except Exception:  # noqa: BLE001 - never stop the sign-in step over a notice.
        _LOGGER.debug("Claude sign-in notice not removed", exc_info=True)


async def async_check_claude_signin(hass: HomeAssistant, data: dict, url: str, token: str) -> None:
    """Read the Runtime's Claude sign-in date at most every few hours and update the notice."""
    providers = (data.get("providers") or {}).values()
    if not any(getattr(item, "kind", "") == "claude" for item in providers):
        ir.async_delete_issue(hass, DOMAIN, ISSUE_ID)
        ir.async_delete_issue(hass, DOMAIN, RELOGIN_ID)
        return
    now = time.monotonic()
    last = hass.data.get(_CHECKED)
    if last is not None and now - float(last) < _CHECK_EVERY:
        return
    hass.data[_CHECKED] = now
    from .runtime_auth import async_auth_status

    try:
        status = await async_auth_status(hass, url, token, "claude")
    except Exception:  # noqa: BLE001 - a reminder must never break binding the Runtime.
        _LOGGER.debug("Claude sign-in date not read from the Runtime", exc_info=True)
        return
    update_issue(hass, days_left(status))
    update_relogin(hass, status)

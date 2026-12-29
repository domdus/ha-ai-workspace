"""Repair flows: switch an agent from a deprecated or retired model to its replacement, on confirm;
sign in to Claude again through Claude Code's own login (1.6.6b2); restrict Assist without a user (1.6.7)."""

from __future__ import annotations

from typing import Any

from homeassistant import data_entry_flow
from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .model_lifecycle import ISSUE_PREFIX, switch_model


class ModelReplaceFlow(RepairsFlow):
    """One confirm step; nothing changes before the user presses Submit."""

    def __init__(self, issue_id: str, data: dict[str, Any] | None) -> None:
        self._issue_id = issue_id
        self._data = dict(data or {})

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> data_entry_flow.FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> data_entry_flow.FlowResult:
        if user_input is not None:
            if not switch_model(self.hass, self._data):
                return self.async_abort(reason="model_changed")
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                key: str(self._data.get(key) or "") for key in ("agent", "model", "date", "replacement")
            },
        )


class ClaudeReloginFlow(RepairsFlow):
    """Explains the new Claude sign-in and where to start it; Submit checks whether it is done.

    The sign-in itself runs in the agent's settings (it needs the code from Anthropic's page). When the
    Runtime reports Claude Code's own sign-in, old Plan tokens leave the agents and the issue goes.
    """

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> data_entry_flow.FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> data_entry_flow.FlowResult:
        from .signin_reminder import RELOGIN_ID, cli_signed_in, signed_in_again

        if user_input is not None:
            status = await _claude_status(self.hass)
            if not cli_signed_in(status):
                return self.async_abort(reason="not_signed_in")
            signed_in_again(self.hass, status)
            ir.async_delete_issue(self.hass, DOMAIN, RELOGIN_ID)
            return self.async_create_entry(data={})
        return self.async_show_form(step_id="confirm")


class AssistWithoutUserFlow(RepairsFlow):
    """Installs from before 1.6.7 keep the administrator's tools for Assist without a user.

    Submit restricts it; Ignore (in Repairs) keeps it. Either way the choice stays in the options.
    """

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> data_entry_flow.FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> data_entry_flow.FlowResult:
        from .const import ASSIST_RESTRICTED, ASSIST_WITHOUT_USER_ISSUE, CONF_ASSIST_WITHOUT_USER

        if user_input is not None:
            entries = self.hass.config_entries.async_entries(DOMAIN)
            if not entries:
                return self.async_abort(reason="not_set_up")
            for entry in entries:
                if entry.options.get(CONF_ASSIST_WITHOUT_USER) != ASSIST_RESTRICTED:
                    # The entry's update listener reloads AI Workspace with the new setting.
                    self.hass.config_entries.async_update_entry(
                        entry, options={**entry.options, CONF_ASSIST_WITHOUT_USER: ASSIST_RESTRICTED}
                    )
            ir.async_delete_issue(self.hass, DOMAIN, ASSIST_WITHOUT_USER_ISSUE)
            return self.async_create_entry(data={})
        return self.async_show_form(step_id="confirm")


async def _claude_status(hass: HomeAssistant) -> dict[str, Any] | None:
    """GET /api/auth/claude on the bound Runtime, or None."""
    from .runtime_auth import RuntimeAuthError, async_auth_status

    data = hass.data.get(DOMAIN) or {}
    url = str(data.get("runtime_url") or "")
    token = str(data.get("runtime_token") or "")
    if not url:
        return None
    try:
        return await async_auth_status(hass, url, token, "claude")
    except RuntimeAuthError:
        return None


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    if issue_id.startswith(ISSUE_PREFIX):
        return ModelReplaceFlow(issue_id, data)
    if issue_id == "claude_relogin":
        return ClaudeReloginFlow()
    from .const import ASSIST_WITHOUT_USER_ISSUE

    if issue_id == ASSIST_WITHOUT_USER_ISSUE:
        return AssistWithoutUserFlow()
    return ConfirmRepairFlow()

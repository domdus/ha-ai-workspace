"""Repair flows: switch an agent from a deprecated or retired model to its replacement, on confirm."""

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
                "model": str(self._data.get("model") or ""),
                "replacement": str(self._data.get("replacement") or ""),
            },
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    if issue_id.startswith(ISSUE_PREFIX):
        return ModelReplaceFlow(issue_id, data)
    return ConfirmRepairFlow()

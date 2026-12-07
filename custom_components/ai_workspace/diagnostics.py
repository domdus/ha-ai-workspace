"""Diagnostics: integration and Runtime versions side by side (they are released separately)."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .discovery import version_info


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    bucket = hass.data.get(DOMAIN) or {}
    providers = (bucket.get("providers") or {}).values()
    return {
        **version_info(bucket),
        "runtime_connected": bool(bucket.get("runtime_url")),
        "runtime_notice": (bucket.get("runtime_notice") or [None])[0],
        "agents": [
            {
                "kind": str(getattr(item, "kind", "")),
                "available": bool(getattr(getattr(item, "info", None), "available", False)),
            }
            for item in providers
        ],
    }

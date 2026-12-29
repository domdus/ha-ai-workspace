"""Extra options for registering the AI Workspace sidebar panel."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any


def safe_area_kwargs(register: Callable[..., Any]) -> dict[str, bool]:
    """Opt out of Home Assistant's own safe-area padding around the panel.

    Newer Home Assistant pads every custom panel by the safe-area insets (status bar, home
    indicator) unless it is registered with ``handle_safe_area``. The panel draws its toolbar
    with ``ha-top-app-bar-fixed``, which already pads by ``--safe-area-inset-top`` like a
    dashboard does, so the extra padding left an empty band below the status bar on phones.
    Older Home Assistant does not know the option and does not pad, so it is left out there.
    """
    try:
        params = inspect.signature(register).parameters
    except (TypeError, ValueError):
        return {}
    if "handle_safe_area" in params:
        return {"handle_safe_area": True}
    return {}

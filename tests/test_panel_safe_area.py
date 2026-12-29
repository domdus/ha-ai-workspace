"""The sidebar panel handles the safe area itself (ha-top-app-bar-fixed), so Home Assistant must
not pad it a second time: that left an empty band below the Android status bar (1.6.7b2)."""

import ast
import importlib.util
from pathlib import Path

INTEGRATION = Path(__file__).resolve().parents[1] / "custom_components" / "ai_workspace"


def _load():
    spec = importlib.util.spec_from_file_location("ai_ws_panel_options", INTEGRATION / "panel_options.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_opts_out_when_home_assistant_supports_it():
    async def register(hass, frontend_url_path, webcomponent_name, *, embed_iframe=False, handle_safe_area=False):
        return None

    assert _load().safe_area_kwargs(register) == {"handle_safe_area": True}


def test_left_out_on_older_home_assistant():
    async def register(hass, frontend_url_path, webcomponent_name, *, embed_iframe=False, require_admin=False):
        return None

    assert _load().safe_area_kwargs(register) == {}


def test_panel_registration_passes_the_option():
    tree = ast.parse((INTEGRATION / "__init__.py").read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "async_register_panel"
    ]
    assert calls, "panel registration not found"
    for call in calls:
        spread = [kw.value for kw in call.keywords if kw.arg is None]
        assert any(
            isinstance(v, ast.Call) and getattr(v.func, "id", "") == "safe_area_kwargs" for v in spread
        ), "async_register_panel must get **safe_area_kwargs(...)"


def test_panel_toolbar_pads_by_the_safe_area_itself():
    """The opt-out is only right while the panel keeps HA's own top bar, which pads the top inset."""
    panel = (INTEGRATION / "www" / "panel.js").read_text(encoding="utf-8")
    assert 'createElement("ha-top-app-bar-fixed")' in panel

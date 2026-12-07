"""The /ui answer carries the integration version so an open page with older JS offers a reload."""

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "ai_workspace"


def test_ui_view_reports_integration_version():
    tree = ast.parse((INTEGRATION / "http.py").read_text(encoding="utf-8"))
    view = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "UiView")
    keys = {
        k.value: v
        for node in ast.walk(view)
        if isinstance(node, ast.Dict)
        for k, v in zip(node.keys, node.values)
        if isinstance(k, ast.Constant)
    }
    assert isinstance(keys.get("version"), ast.Name) and keys["version"].id == "VERSION"


def test_panel_url_carries_the_integration_version():
    """The panel URL uses the integration version. The Runtime has its own version (config.yaml,
    app/version.py) that only moves with the Runtime image; see test_bps_key and AGENTS.md."""
    const = (INTEGRATION / "const.py").read_text(encoding="utf-8")
    assert 'panel.js?v={VERSION}' in const
    runtime = (ROOT / "ai_workspace" / "app" / "version.py").read_text(encoding="utf-8")
    config = (ROOT / "ai_workspace" / "config.yaml").read_text(encoding="utf-8")
    version = config.split('version: "', 1)[1].split('"', 1)[0]
    assert f'"{version}"' in runtime

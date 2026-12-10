"""Swipe between chats with a new reply (1.6.4b22): option on by default, in /ui, translated."""

import json
from pathlib import Path

BASE = Path(__file__).resolve().parents[1] / "custom_components" / "ai_workspace"


def test_swipe_option_defaults_on() -> None:
    from custom_components.ai_workspace import const, yaml_config
    from custom_components.ai_workspace.models import Settings

    assert const.CONF_SWIPE_UNREAD == "swipe_unread"
    assert Settings.__dataclass_fields__["swipe_unread"].default is True
    assert yaml_config.YAML_OPTION_DEFAULTS[const.CONF_SWIPE_UNREAD] is True


def test_swipe_option_in_chat_section_and_ui() -> None:
    from custom_components.ai_workspace import config_flow, const

    keys = [str(key) for key in config_flow._chat_schema({}).schema]
    assert const.CONF_SWIPE_UNREAD in keys
    field = next(key for key in config_flow._chat_schema({}).schema if str(key) == const.CONF_SWIPE_UNREAD)
    assert field.default() is True
    off = next(key for key in config_flow._chat_schema({const.CONF_SWIPE_UNREAD: False}).schema if str(key) == const.CONF_SWIPE_UNREAD)
    assert off.default() is False
    http = (BASE / "http.py").read_text(encoding="utf-8")
    assert '"swipe_unread": bool(getattr(settings, "swipe_unread", True))' in http


def test_swipe_option_translated() -> None:
    files = [BASE / "strings.json", *sorted((BASE / "translations").glob("*.json"))]
    assert len(files) == 16
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        for step in (data["config"]["step"]["user"], data["options"]["step"]["init"]):
            chat = step["sections"]["chat"]
            assert chat["data"]["swipe_unread"], path.name
            assert chat["data_description"]["swipe_unread"], path.name
    de = json.loads((BASE / "translations" / "de.json").read_text(encoding="utf-8"))
    label = de["options"]["step"]["init"]["sections"]["chat"]["data"]["swipe_unread"]
    assert label == "Wischen zwischen Chats mit neuer Antwort"

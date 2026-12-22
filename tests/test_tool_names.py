"""Tool end events get the name of their start (Claude SDK results only say "tool")."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "custom_components" / "ai_workspace" / "tool_names.py"
_SPEC = importlib.util.spec_from_file_location("ai_workspace_tool_names", _PATH)
tool_names = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tool_names)


def test_end_event_gets_start_name() -> None:
    names: dict[str, str] = {}
    start = {"type": "tool", "name": "mcp__mcp__ha_get_state", "phase": "start", "text": "Calling mcp__mcp__ha_get_state...", "id": "t1"}
    assert tool_names.name_tool_event(start, names) == start
    end = {"type": "tool", "name": "tool", "phase": "end", "text": "Finished", "id": "t1"}
    named = tool_names.name_tool_event(end, names)
    assert named["name"] == "mcp__mcp__ha_get_state"
    assert named["text"] == "Finished mcp__mcp__ha_get_state"
    assert end["name"] == "tool"  # the original event is not changed


def test_failed_end_and_parallel_calls() -> None:
    names: dict[str, str] = {}
    for call_id, name in (("a", "mcp__mcp__ha_config_get_automation"), ("b", "mcp__mcp__ha_get_state")):
        tool_names.name_tool_event({"type": "tool", "name": name, "phase": "start", "text": "x", "id": call_id}, names)
    b = tool_names.name_tool_event({"type": "tool", "name": "tool", "phase": "end", "text": "Tool failed", "id": "b"}, names)
    a = tool_names.name_tool_event({"type": "tool", "name": "tool", "phase": "end", "text": "Finished", "id": "a"}, names)
    assert (b["name"], b["text"]) == ("mcp__mcp__ha_get_state", "mcp__mcp__ha_get_state failed")
    assert a["name"] == "mcp__mcp__ha_config_get_automation"


def test_unknown_call_stays_and_real_names_pass() -> None:
    names: dict[str, str] = {}
    end = {"type": "tool", "name": "tool", "phase": "end", "text": "Finished", "id": "zz"}
    assert tool_names.name_tool_event(end, names) == end
    codex = {"type": "tool", "name": "shell", "phase": "end", "text": "Finished shell", "id": "c"}
    assert tool_names.name_tool_event(codex, names) == codex


def test_start_gets_entity_target() -> None:
    names: dict[str, str] = {}
    start = {
        "type": "tool",
        "name": "mcp__mcp__ha_get_state",
        "phase": "start",
        "text": "x",
        "id": "t",
        "detail": '{"entity_id": "light.kueche_decke"}',
    }
    assert tool_names.name_tool_event(start, names)["target"] == "light.kueche_decke"
    many = {**start, "detail": '{"entity_ids": ["switch.a", "switch.b"]}'}
    assert tool_names.name_tool_event(many, names)["target"] == "switch.a"
    notes = {**start, "name": "mcp__notes__workspace_notes", "detail": '{"action": "add", "text": "x"}'}
    assert "target" not in tool_names.name_tool_event(notes, names)


def test_http_stream_uses_it() -> None:
    src = (_PATH.parent / "http.py").read_text(encoding="utf-8")
    assert "event = name_tool_event(event, tool_names)" in src
    assert '**({"target": event["target"]} if event.get("target") else {}),' in src

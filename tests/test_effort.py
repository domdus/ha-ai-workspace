"""Reasoning effort per chat: levels per engine and model, what a turn sends, persistence, tasks, Runtime."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import voluptuous as vol

try:  # Home Assistant 2026.x validates with probatio.
    import probatio

    INVALID = (vol.Invalid, probatio.Invalid)
except ImportError:  # pragma: no cover
    INVALID = (vol.Invalid,)

from custom_components.ai_workspace.agents import ClaudeAgent, CodexAgent, CursorAgent, agent_from_mapping
from custom_components.ai_workspace.api_provider import ApiProvider
from custom_components.ai_workspace.config_flow import _chat_schema
from custom_components.ai_workspace.const import CONF_EFFORT_SWITCHER, EFFORTS
from custom_components.ai_workspace.effort import (
    EFFORT_RUNTIME_MIN,
    LEVELS,
    clamp,
    legacy_token,
    levels_for,
    normalize,
    provider_kind,
    provider_model,
    turn_effort,
    with_effort,
)
from custom_components.ai_workspace.http import _chat_effort, _effort_choices, _effort_provider, _session_dict
from custom_components.ai_workspace.model_list import _note_efforts, live_efforts
from custom_components.ai_workspace.models import Settings
from custom_components.ai_workspace.store import Store
from custom_components.ai_workspace.tasks import RUN_TASK_SCHEMA, build_automation, parse_automation

NEW = EFFORT_RUNTIME_MIN
OLD = "1.6.7"
FULL = ["low", "medium", "high", "xhigh", "max"]


def _settings(provider: str, **overrides) -> Settings:
    values = {
        "data_dir": Path("/tmp"),
        "workspace_dir": Path("/tmp/workspace"),
        "state_dir": Path("/tmp/state"),
        "cursor_api_key": "",
        "model": "gpt-6.2-sol",
        "mcp_servers": {},
        "api_provider": provider,
        "api_key": "k",
        "agent_id": "agent-1",
        "agent_title": "Agent",
    }
    values.update(overrides)
    return Settings(**values)


class _Hass:
    def __init__(self) -> None:
        self.data: dict = {}


# --- scale ----------------------------------------------------------------------------------------


def test_normalize_maps_old_agent_tokens_and_drops_unknown() -> None:
    assert normalize("High") == "high"
    assert normalize("fast") == "low"
    assert normalize("high_fast") == "medium"
    assert normalize("default") == ""
    assert normalize("ultra") == ""
    assert normalize(None) == ""
    assert set(LEVELS) <= set(EFFORTS), "the agent option offers every level"


def test_clamp_moves_to_the_nearest_offered_level() -> None:
    assert clamp("xhigh", ["low", "medium", "high", "max"]) == "high", "tie: the lower one"
    assert clamp("max", ["low", "medium", "high"]) == "high"
    assert clamp("minimal", FULL) == "low"
    assert clamp("medium", ["low", "high", "max"]) == "low"
    assert clamp("high", []) == ""
    assert clamp("", FULL) == ""


# --- levels per engine and model ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "model", "levels"),
    [
        # Claude Agent SDK / Claude Code
        ("claude", "claude-opus-5-5", FULL),
        ("claude", "claude-sonnet-5", FULL),
        ("claude", "claude-fable-5-2", FULL),
        ("claude", "claude-opus-4-8", FULL),
        ("claude", "claude-opus-4-7", FULL),
        ("claude", "claude-opus-4-6", ["low", "medium", "high", "max"]),
        ("claude", "claude-sonnet-4-6", ["low", "medium", "high", "max"]),
        ("claude", "claude-opus-4-5", ["low", "medium", "high"]),
        ("claude", "claude-sonnet-4-5", []),
        ("claude", "claude-haiku-4-5", []),
        ("claude", "claude-haiku-5-5", []),
        ("claude", "opus", FULL),
        ("claude", "haiku", []),
        ("claude", "", FULL),
        # Anthropic API
        ("anthropic", "claude-opus-5-5", FULL),
        ("anthropic", "claude-haiku-4-5", []),
        # OpenAI API / Azure
        ("openai", "gpt-6.2-sol", FULL),
        ("openai", "gpt-5.6-terra", FULL),
        ("openai", "gpt-5.5", ["low", "medium", "high", "xhigh"]),
        ("openai", "gpt-5.2", ["low", "medium", "high", "xhigh"]),
        ("openai", "gpt-5.1", ["low", "medium", "high"]),
        ("openai", "gpt-5-mini", ["minimal", "low", "medium", "high"]),
        ("openai", "o4-mini", ["low", "medium", "high"]),
        ("openai", "gpt-4.1", []),
        ("openai", "gpt-4o", []),
        ("openai", "gpt-5.5-pro", []),
        ("azure", "gpt-6.1-sol", FULL),
        # Gemini (OpenAI compatible reasoning_effort)
        ("gemini", "gemini-3.8-flash", ["low", "medium", "high"]),
        ("gemini", "gemini-2.5-pro", ["low", "medium", "high"]),
        ("gemini", "gemma-4-31b-it", []),
        # xAI
        ("xai", "grok-4.7", ["low", "medium", "high", "xhigh"]),
        ("xai", "grok-4.3", ["low", "medium", "high"]),
        ("xai", "grok-4.20-reasoning", []),
        ("xai", "grok-4.20-non-reasoning", []),
        # DeepSeek
        ("deepseek", "deepseek-v4-pro", ["low", "high", "max"]),
        ("deepseek", "deepseek-v3.2", []),
        # OpenRouter: by vendor
        ("openrouter", "openai/gpt-6.2-sol", FULL),
        ("openrouter", "anthropic/claude-opus-4.6", ["low", "medium", "high", "max"]),
        ("openrouter", "google/gemini-3.5-flash", ["low", "medium", "high"]),
        ("openrouter", "meta-llama/llama-4", []),
        # No effort: Qwen, Ollama, compatible endpoints; Cursor without its own list
        ("qwen", "qwen3.8-max", []),
        ("ollama", "gpt-oss:20b-cloud", []),
        ("compatible", "anything", []),
        ("cursor", "composer-2.5", []),
        # Codex without its own list: the OpenAI table, Codex's default model low–high
        ("codex", "gpt-5.5", ["low", "medium", "high", "xhigh"]),
        ("codex", "", ["low", "medium", "high"]),
    ],
)
def test_levels_per_engine_and_model(kind: str, model: str, levels: list[str]) -> None:
    assert levels_for(kind, model) == levels


def test_engine_lists_win_over_the_tables() -> None:
    assert levels_for("codex", "gpt-5.5", ["minimal", "low", "medium", "high", "xhigh", "none", "ultra"]) == [
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
    ]
    assert levels_for("cursor", "claude-opus-5-5", ["low", "medium", "high", "max"]) == ["low", "medium", "high", "max"]
    assert levels_for("cursor", "composer-2.5", []) == [], "Cursor model without an effort parameter"
    assert levels_for("codex", "gpt-5.5", []) == ["low", "medium", "high", "xhigh"], "empty Codex list: table"


# --- what a turn sends ----------------------------------------------------------------------------


def test_turn_effort_chat_level_wins_and_is_clamped() -> None:
    assert turn_effort("claude", "claude-opus-5-5", "max", "fast", runtime_version=NEW) == "max"
    assert turn_effort("claude", "claude-opus-4-6", "xhigh", "", runtime_version=NEW) == "high"
    assert turn_effort("openai", "gpt-5.1", "max", "") == "high"
    assert turn_effort("anthropic", "claude-opus-5-5", "minimal", "") == "low"


def test_turn_effort_standard_keeps_the_agent_setting() -> None:
    assert turn_effort("cursor", "composer-2.5", "", "high_fast", runtime_version=NEW) == "high_fast", "old token as is"
    assert turn_effort("claude", "claude-opus-5-5", "", "", runtime_version=NEW) == ""
    assert turn_effort("openai", "gpt-6.2-sol", "", "xhigh") == "xhigh"
    assert turn_effort("openai", "gpt-5.1", "", "max") == "high", "agent default clamped too"
    assert turn_effort("openai", "gpt-4.1", "", "high") == "high", "old token: unchanged behaviour"
    assert turn_effort("openai", "gpt-4.1", "", "medium") == "", "a new level on a model without effort: nothing"


def test_turn_effort_model_without_effort_falls_back_to_the_agent() -> None:
    assert turn_effort("openai", "gpt-4.1", "high", "") == ""
    assert turn_effort("claude", "claude-haiku-4-5", "high", "fast", runtime_version=NEW) == "fast"


def test_old_runtime_ignores_the_chat_level_and_gets_old_tokens() -> None:
    assert turn_effort("claude", "claude-opus-5-5", "max", "", runtime_version=OLD) == ""
    assert turn_effort("codex", "gpt-5.5", "low", "medium", runtime_version=OLD) == "high_fast"
    assert turn_effort("cursor", "composer-2.5", "low", "xhigh", runtime_version=OLD) == "high"
    assert turn_effort("claude", "opus", "", "high", runtime_version="") == "high"
    assert [legacy_token(level) for level in LEVELS] == ["fast", "fast", "high_fast", "high", "high", "high"]


def test_with_effort_clones_and_leaves_the_shared_agent_alone() -> None:
    api = ApiProvider(None, _settings("openai"), None)
    high = with_effort(api, "high")
    assert high is not api and high.settings.effort == "high" and api.settings.effort == ""
    assert with_effort(api, "high") is high, "one copy per level: a refused level stays refused"
    assert with_effort(api, "") is api
    claude = ClaudeAgent(agent_from_mapping("c1", "Claude", {"api_provider": "claude", "effort": "fast"}), True, None)
    other = with_effort(claude, "max")
    assert (other.effort, claude.effort) == ("max", "fast")
    assert with_effort(claude, "fast") is claude


def test_provider_kind_and_model() -> None:
    cursor = CursorAgent(agent_from_mapping("c1", "Cursor", {"api_provider": "cursor"}), True, None)
    assert (provider_kind(cursor), provider_model(cursor)) == ("cursor", "composer-2.5")
    codex = CodexAgent(agent_from_mapping("x1", "Codex", {"api_provider": "codex"}), True, None)
    assert (provider_kind(codex), provider_model(codex)) == ("codex", "")
    api = ApiProvider(None, _settings("gemini", model="gemini-3.8-flash"), None)
    assert (provider_kind(api), provider_model(api)) == ("gemini", "gemini-3.8-flash")
    assert provider_kind(SimpleNamespace()) == ""


def test_effort_provider_uses_runtime_version_and_engine_lists() -> None:
    hass = _Hass()
    codex = CodexAgent(agent_from_mapping("x1", "Codex", {"api_provider": "codex", "model": "gpt-5.5"}), True, None)
    data = {"runtime_version": NEW}
    _note_efforts(hass, "codex", [{"id": "gpt-5.5", "efforts": ["minimal", "low", "medium", "high"]}])
    assert live_efforts(hass, "codex", "gpt-5.5") == ["minimal", "low", "medium", "high"]
    assert _effort_provider(hass, data, codex, "xhigh").effort == "high", "the engine's own list, clamped"
    assert _effort_provider(hass, {"runtime_version": OLD}, codex, "xhigh") is codex
    assert _effort_provider(hass, data, None, "high") is None


# --- what the chat picker gets --------------------------------------------------------------------


def test_effort_choices_per_model_and_hidden_for_old_runtime() -> None:
    hass = _Hass()
    claude = ClaudeAgent(
        agent_from_mapping("c1", "Claude", {"api_provider": "claude", "model": "claude-opus-5-5", "effort": "medium"}),
        True,
        None,
    )
    found = _effort_choices(hass, {"runtime_version": NEW}, claude, ["claude-opus-5-5", "claude-haiku-4-5"])
    assert found["efforts"][""] == FULL
    assert found["efforts"]["claude-haiku-4-5"] == []
    assert found["effort_default"] == "medium"
    old = _effort_choices(hass, {"runtime_version": OLD}, claude, ["claude-opus-5-5"])
    assert old["efforts"] == {"": [], "claude-opus-5-5": []}, "Runtime too old: picker hidden"
    api = ApiProvider(None, _settings("openai", effort="fast"), None)
    found = _effort_choices(hass, {}, api, ["gpt-6.2-sol", "gpt-4.1"])
    assert found["efforts"]["gpt-4.1"] == [] and found["efforts"][""] == FULL
    assert found["effort_default"] == "low", "old token shown on the new scale"
    assert _effort_choices(hass, {}, None, []) == {"efforts": {}, "effort_default": ""}


def test_codex_default_model_levels_come_from_the_default_row() -> None:
    hass = _Hass()
    _note_efforts(
        hass,
        "codex",
        [{"id": "gpt-6-codex", "efforts": ["low", "medium", "high", "xhigh", "max"], "default": True}, {"id": "x"}],
    )
    assert live_efforts(hass, "codex", "") == FULL
    assert live_efforts(hass, "codex", "x") is None, "a row without efforts says nothing"
    codex = CodexAgent(agent_from_mapping("x1", "Codex", {"api_provider": "codex"}), True, None)
    assert _effort_choices(hass, {"runtime_version": NEW}, codex, [])["efforts"][""] == FULL


def test_chat_effort_follows_the_option() -> None:
    session = SimpleNamespace(effort="max")
    assert _chat_effort({"settings": SimpleNamespace(effort_switcher=True)}, session) == "max"
    assert _chat_effort({"settings": SimpleNamespace(effort_switcher=False)}, session) == ""
    assert _chat_effort({"settings": SimpleNamespace()}, session) == "max", "on by default"


def test_option_is_on_by_default_in_the_form() -> None:
    schema = _chat_schema({})
    key = next(key for key in schema.schema if getattr(key, "schema", key) == CONF_EFFORT_SWITCHER)
    assert key.default() is True
    assert Settings(data_dir=Path("/tmp"), workspace_dir=Path("/tmp"), state_dir=Path("/tmp"), cursor_api_key="", model="", mcp_servers={}).effort_switcher is True


# --- persistence ----------------------------------------------------------------------------------


def test_chat_keeps_its_effort_without_moving_up(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    session = store.create_session("user-1", "claude")
    assert session.effort == ""
    changed = store.set_effort("user-1", session.id, "xhigh")
    assert changed.effort == "xhigh"
    assert changed.updated_at == session.updated_at
    assert _session_dict(changed)["effort"] == "xhigh"
    assert store.set_effort("user-2", session.id, "low") is None, "only the owner"
    store.close()
    again = Store(tmp_path / "db.sqlite")
    assert again.get_session("user-1", session.id).effort == "xhigh", "survives a restart"
    assert again.set_choice("user-1", session.id, "codex", "").effort == "xhigh", "an agent switch keeps it"
    assert again.set_effort("user-1", session.id, "").effort == ""
    again.close()


def test_old_database_gets_the_column(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, provider TEXT NOT NULL, title TEXT NOT NULL,"
        " agent_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO sessions VALUES ('s1', 'u1', 'cursor', 'Old', NULL, 'x', 'x')")
    conn.commit()
    conn.close()
    store = Store(path)
    assert store.get_session("u1", "s1").effort == ""
    store.close()


# --- API providers --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "effort", "body"),
    [
        ("anthropic", "max", {"output_config": {"effort": "max"}}),
        ("anthropic", "minimal", {"output_config": {"effort": "low"}}),
        ("openai", "xhigh", {"reasoning_effort": "xhigh"}),
        ("gemini", "medium", {"reasoning_effort": "medium"}),
        ("xai", "low", {"reasoning_effort": "low"}),
        ("deepseek", "max", {"reasoning_effort": "max"}),
        ("openrouter", "high", {"reasoning": {"effort": "high"}}),
        ("openai", "fast", {"reasoning_effort": "low"}),
        ("openai", "high_fast", {"reasoning_effort": "high"}),
        ("ollama", "high", {}),
        ("openai", "", {}),
        ("openai", "turbo", {}),
    ],
)
def test_api_effort_body(provider: str, effort: str, body: dict) -> None:
    api = ApiProvider(None, _settings(provider, effort=effort), None)
    payload: dict = {}
    api._effort_body(payload)
    assert payload == body


# --- tasks ----------------------------------------------------------------------------------------


def test_run_task_takes_an_optional_effort() -> None:
    assert RUN_TASK_SCHEMA({"prompt": "x"})["effort"] == ""
    assert RUN_TASK_SCHEMA({"prompt": "x", "effort": "High"})["effort"] == "high"
    assert RUN_TASK_SCHEMA({"prompt": "x", "effort": "default"})["effort"] == "default"
    with pytest.raises(INVALID):
        RUN_TASK_SCHEMA({"prompt": "x", "effort": "turbo"})


def test_task_form_round_trip_keeps_the_effort() -> None:
    form = {"name": "Brief", "prompt": "Weather", "schedule": {"kind": "daily", "time": "07:00"}, "effort": "max"}
    config = build_automation(form)
    step = config["actions"][0]["data"]
    assert step["effort"] == "max"
    assert parse_automation(config)["effort"] == "max"
    plain = build_automation({**form, "effort": ""})
    assert "effort" not in plain["actions"][0]["data"], "Standard writes nothing"
    assert "effort" not in parse_automation(plain), "Standard: no field"


def test_task_chain_passes_the_effort_to_each_agent(monkeypatch) -> None:
    import asyncio

    from custom_components.ai_workspace import tasks

    seen: list[str] = []

    async def fake_turn(hass, data, provider, session, user_id, outbound, question, handoff, policy, usage, effort=""):
        seen.append(effort)
        return tasks._Turn(answer="done")

    async def fake_open(hass, data, provider, user_id, chat_id, title):
        return SimpleNamespace(id="s1", title=title)

    async def fake_drop(*args, **kwargs):
        return None

    class _Store:
        def add_message(self, *args):
            return None

    class _H:
        async def async_add_executor_job(self, func, *args):
            return func(*args)

    monkeypatch.setattr(tasks, "_one_turn", fake_turn)
    monkeypatch.setattr(tasks, "_open_session", fake_open)
    monkeypatch.setattr(tasks, "_drop_session", fake_drop)
    monkeypatch.setattr(tasks, "_not_ready", lambda data, provider: "")
    provider = SimpleNamespace(info=SimpleNamespace(id="a1", title="A", label="A"))
    result = tasks.RunResult()
    asyncio.run(
        tasks._run_chain(_H(), {"store": _Store()}, [provider], "u", "p", "p", {}, False, "", "T", result, effort="xhigh")
    )
    assert seen == ["xhigh"]
    assert result.response == "done"


# --- Runtime --------------------------------------------------------------------------------------


def test_runtime_claude_takes_the_new_levels() -> None:
    from app.providers.claude import sdk_effort

    assert [sdk_effort(level) for level in LEVELS] == ["low", "low", "medium", "high", "xhigh", "max"]
    assert (sdk_effort("fast"), sdk_effort("high_fast"), sdk_effort("")) == ("low", "medium", None)


def test_runtime_codex_takes_the_new_levels() -> None:
    from app.providers.codex import _efforts_of, effort_for

    assert [effort_for(level) for level in LEVELS] == list(LEVELS)
    assert (effort_for("fast"), effort_for("ultra"), effort_for("")) == ("low", None, None)
    item = SimpleNamespace(
        supported_reasoning_efforts=[
            SimpleNamespace(reasoning_effort=SimpleNamespace(value="none")),
            SimpleNamespace(reasoning_effort=SimpleNamespace(value="low")),
            {"reasoningEffort": "xhigh"},
        ]
    )
    assert _efforts_of(item) == ["low", "xhigh"]


def test_runtime_cursor_sends_the_models_effort_parameter() -> None:
    from app.providers import cursor

    def params(value):
        raw = value.get("params") if isinstance(value, dict) else [
            {"id": item.id, "value": item.value} for item in value.params
        ]
        return [(item["id"], item["value"]) for item in raw]

    assert params(cursor._sdk_model("claude-opus-5-5", "max")) == [("effort", "max")]
    assert params(cursor._sdk_model("composer-2.5", "low")) == [("fast", "true"), ("effort", "low")]
    assert params(cursor._sdk_model("composer-2.5", "high")) == [("fast", "false"), ("effort", "high")], "old meaning"
    assert params(cursor._sdk_model("composer-2.5", "fast")) == [("fast", "true")]
    assert cursor._sdk_model("gpt-5.5", "") == "gpt-5.5"
    cursor.EFFORT_PARAMS["grok-4.7"] = "reasoning"
    try:
        assert params(cursor._sdk_model("grok-4.7", "medium")) == [("reasoning", "medium")]
    finally:
        cursor.EFFORT_PARAMS.pop("grok-4.7", None)
    model = SimpleNamespace(
        parameters=[
            SimpleNamespace(id="fast", values=[SimpleNamespace(value="true")]),
            SimpleNamespace(id="effort", values=[SimpleNamespace(value=v) for v in ("low", "medium", "high", "max", "odd")]),
        ]
    )
    assert cursor.model_efforts(model) == ("effort", ["low", "medium", "high", "max"])
    assert cursor.model_efforts(SimpleNamespace(parameters=[])) == ("", [])

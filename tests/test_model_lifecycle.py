"""Model list ranking, hidden ids, deprecated/shut-down models, their repair and the weekly sync."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from custom_components.ai_workspace import model_lifecycle as life
from custom_components.ai_workspace.agents import agent_from_mapping
from custom_components.ai_workspace.const import (
    API_OPENAI,
    _API_DEFAULT_MODEL,
    _API_MODEL_CHOICES,
    _STT_MODEL_CHOICES,
    _TTS_MODEL_CHOICES,
    default_api_model,
)
from custom_components.ai_workspace.model_list import family_key, hidden, rank_models

TODAY = "2026-12-14"
ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "custom_components" / "ai_workspace"


def _sync():
    spec = importlib.util.spec_from_file_location("sync_model_prices", ROOT / "scripts" / "sync_model_prices.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_defaults_and_favourites_are_current() -> None:
    assert default_api_model(API_OPENAI) == "gpt-6.2-sol"
    for kind, model in _API_DEFAULT_MODEL.items():
        assert life.status(model, TODAY) == "", (kind, model)
    for table in (_API_MODEL_CHOICES, _STT_MODEL_CHOICES, _TTS_MODEL_CHOICES):
        for kind, names in table.items():
            # Custom servers name their own speech models (whisper-1, tts-1 on a local server).
            if kind == "compatible" and table is not _API_MODEL_CHOICES:
                continue
            for name in names:
                assert life.status(name, TODAY) == "", (kind, name)
    assert not any(name.startswith("gemini-2.5") for names in _STT_MODEL_CHOICES.values() for name in names)
    assert not any("2.5" in name for name in _TTS_MODEL_CHOICES["gemini"])
    assert _API_MODEL_CHOICES["cursor"][0] == "composer-2.5"
    assert _API_MODEL_CHOICES["claude"][:4] == ["opus", "sonnet", "haiku", "fable"]


def test_lifecycle_states_and_replacements() -> None:
    assert life.status("gpt-5", TODAY) == "retired"
    assert life.replacement("gpt-5") == "gpt-6.2-sol"
    assert life.status("gpt-5-2025-08-07", TODAY) == "retired"
    assert life.replacement("gpt-5-mini") == "gpt-6.1-terra"
    assert life.replacement("gpt-5-nano") == "gpt-6-luna"
    assert life.status("o4-mini", TODAY) == "retired"
    assert life.status("gpt-4.1", TODAY) == "deprecated"
    assert life.status("claude-sonnet-4-5", TODAY) == "retired"
    assert life.replacement("claude-sonnet-4-5") == "claude-sonnet-5-5"
    assert life.status("claude-opus-4-5", TODAY) == "deprecated"
    # Google keeps answering shut-down Gemini ids with the replacement: deprecated, never hidden.
    assert life.status("gemini-2.5-pro", TODAY) == "deprecated"
    assert life.replacement("gemini-2.5-flash") == "gemini-3.5-flash-lite"
    assert life.status("deepseek-chat", TODAY) == "retired"
    assert life.replacement("deepseek-reasoner") == "deepseek-flash"
    # OpenRouter ids keep their prefix; Claude versions there use a dot.
    assert life.status("openai/gpt-5", TODAY) == "retired"
    assert life.replacement("openai/gpt-5") == "openai/gpt-6.2-sol"
    assert life.replacement("anthropic/claude-sonnet-4.5") == "anthropic/claude-sonnet-5-5"
    for current in ("gpt-6.2-sol", "claude-sonnet-5-5", "gemini-4-carbon", "grok-4.7", "deepseek-flash", "sonnet", ""):
        assert life.status(current, TODAY) == ""


def test_live_shutdown_dates_win(monkeypatch) -> None:
    monkeypatch.setattr(life, "_LIVE", {})
    life.note_live_dates([{"id": "gpt-6-sol", "shutdown_date": 1796083200}, {"id": "gpt-6.2-sol"}, "x"])
    assert life.info("gpt-6-sol")["shutdown"] == "2026-12-01"
    assert life.status("gpt-6-sol", TODAY) == "retired"
    assert life.status("gpt-6.2-sol", TODAY) == ""
    life.note_live_dates([{"id": "gpt-6-astra", "shutdown_date": "2027-03-01T00:00:00Z"}])
    assert life.status("gpt-6-astra", TODAY) == "deprecated"


def test_rank_live_list() -> None:
    live = [
        "o3",
        "gpt-5",
        "gpt-4.1",
        "gpt-5.4",
        "gpt-6-luna",
        "gpt-6.2-sol",
        "gpt-6.3-astra",
        "gpt-6-astra",
        "gpt-6.2-astra",
        "gpt-6.1-terra",
        "gpt-5.6-sol",
        "gpt-6-rosalind",
        "gpt-6.2-sol-healthcare",
        "gpt-6.2-astra-law",
        "gpt-6-cyber",
        "gpt-5.3-codex",
        "gpt-5.2-chat-latest",
        "o3-deep-research",
        "gpt-6-daybreak-preview",
        "ft:gpt-6-luna:acme",
    ]
    got = rank_models("openai", "", live, today=TODAY)
    assert got[:4] == ["gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.1-terra", "gpt-6-luna"]
    assert got[4:] == ["gpt-6.2-astra", "gpt-6-astra", "gpt-5.6-sol", "gpt-5.4", "gpt-4.1"]
    # Configured stays first, even when shut down or hidden.
    assert rank_models("openai", "gpt-5", live, today=TODAY)[0] == "gpt-5"
    assert rank_models("openai", "gpt-6-rosalind", live, today=TODAY)[0] == "gpt-6-rosalind"


def test_rank_families_and_versions() -> None:
    grok = rank_models("xai", "", ["grok-4.20", "grok-4.3", "grok-4.7-latest", "grok-4.5", "grok-4.6", "grok-4.7"], today=TODAY)
    assert grok == ["grok-4.7", "grok-4.6", "grok-4.5", "grok-4.3", "grok-4.20"]
    claude = rank_models(
        "anthropic",
        "",
        ["claude-haiku-4-5", "claude-opus-4-8", "claude-sonnet-5", "claude-mythos-5-2", "claude-opus-4-5", "claude-sonnet-4-5"],
        today=TODAY,
    )
    assert claude == ["claude-sonnet-5", "claude-opus-4-8", "claude-haiku-4-5", "claude-opus-4-5"]
    gemini = rank_models(
        "gemini", "", ["gemini-2.5-pro", "gemini-3.6-flash", "gemini-4-argon", "gemini-3.1-pro-preview", "gemini-4-neon"], today=TODAY
    )
    assert gemini == ["gemini-4-neon", "gemini-3.6-flash", "gemini-4-argon", "gemini-2.5-pro"]
    assert family_key("gpt-6.2-sol") < family_key("gpt-5.6-sol") < family_key("gpt-4.1") < family_key("o3")
    assert family_key("openai/gpt-6") < family_key("anthropic/claude-sonnet-5.5") < family_key("meta/llama-4")


def test_hidden_rules_per_kind() -> None:
    assert hidden("openai", "gpt-5.3-codex")
    assert not hidden("cursor", "gpt-5.3-codex")
    assert hidden("cursor", "gpt-6-rosalind")
    assert hidden("claude", "claude-mythos-5")
    assert hidden("openrouter", "openai/gpt-6.2-sol-healthcare")
    assert not hidden("openai", "gpt-6.1-terra")
    assert not hidden("openai", "gpt-5.4-mini")


def test_bundled_lists_skip_shut_down_models() -> None:
    for kind in ("openai", "anthropic", "gemini", "xai", "deepseek", "claude"):
        ranked = rank_models(kind, "", [], today=TODAY)
        assert ranked[0] == _API_MODEL_CHOICES[kind][0]
        assert not [name for name in ranked if life.status(name, TODAY) == "retired"], kind
        late = [name for name in ranked if life.status(name, TODAY) == "deprecated"]
        assert ranked[len(ranked) - len(late) :] == late, kind
    assert "deepseek-chat" not in rank_models("deepseek", "", [], today=TODAY)
    cursor = rank_models("cursor", "", [], today=TODAY)
    assert cursor[0] == "composer-2.5"


def test_labels_and_hint() -> None:
    marks = life.labels(["gpt-5", "gpt-6.2-sol", "gpt-4.1"], TODAY)
    assert marks == {
        "gpt-5": {"state": "retired", "date": "2026-12-11", "replacement": "gpt-6.2-sol"},
        "gpt-4.1": {"state": "deprecated", "date": "2027-01-14", "replacement": "gpt-6-luna"},
    }
    assert life.option_label("gpt-6.2-sol", TODAY) == "gpt-6.2-sol"
    assert "gpt-6.2-sol" in life.option_label("gpt-5", TODAY)
    msg = "The model `gpt-5` does not exist or you do not have access to it."
    assert "gpt-6.2-sol" in life.with_gone_hint("gpt-5", 404, msg)
    assert life.with_gone_hint("gpt-5", 429, msg) == msg
    assert life.with_gone_hint("gpt-6.2-sol", 404, msg) == msg
    assert "claude-sonnet-5-5" in life.gone_hint("claude-sonnet-4-5", 404, '{"type": "not_found_error"}')


def test_repair_only_for_tracked_agents() -> None:
    old = agent_from_mapping("a1", "Kitchen", {"api_provider": "openai", "model": "gpt-5"})
    old.subentry_id = "sub1"
    issue = life.agent_issue(old, TODAY)
    assert issue["issue_id"] == "model_lifecycle_sub1"
    assert (issue["state"], issue["replacement"], issue["agent"]) == ("retired", "gpt-6.2-sol", "Kitchen")
    fine = agent_from_mapping("a2", "New", {"api_provider": "openai", "model": "gpt-6.2-sol"})
    assert life.agent_issue(fine, TODAY) is None
    assert life.agent_issue(agent_from_mapping("a3", "C", {"api_provider": "cursor", "model": "gpt-5"}), TODAY) is None
    assert life.agent_issue(agent_from_mapping("a4", "Local", {"api_provider": "compatible", "model": "gpt-5"}), TODAY) is None
    claude = agent_from_mapping("a5", "Claude", {"api_provider": "anthropic", "use_claude_runtime": True, "model": "claude-sonnet-4-5"})
    assert life.agent_issue(claude, TODAY)["replacement"] == "claude-sonnet-5-5"


def test_repair_switches_only_the_same_model() -> None:
    sub = SimpleNamespace(data={"model": "gpt-5", "api_provider": "openai"}, title="Kitchen")
    entry = SimpleNamespace(entry_id="e1", subentries={"sub1": sub})
    updated = []

    def update(entry_arg, sub_arg, data):
        updated.append(data)
        sub_arg.data = data
        return True

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_get_entry=lambda eid: entry if eid == "e1" else None, async_update_subentry=update)
    )
    data = {"entry_id": "e1", "subentry_id": "sub1", "model": "gpt-5", "replacement": "gpt-6.2-sol"}
    assert life.switch_model(hass, data)
    assert updated == [{"model": "gpt-6.2-sol", "api_provider": "openai"}]
    # Already changed (or by hand): nothing happens.
    assert not life.switch_model(hass, data)
    assert not life.switch_model(hass, {**data, "subentry_id": "gone"})


def test_repair_strings_everywhere() -> None:
    for path in [BASE / "strings.json", *sorted((BASE / "translations").glob("*.json"))]:
        issues = json.loads(path.read_text(encoding="utf-8"))["issues"]
        # hassfest: either a description (no replacement known) or a fix flow, never both.
        for key in ("model_deprecated", "model_retired"):
            assert set(issues[key]) == {"title", "description"}, (path.name, key)
            assert set(issues[f"{key}_fix"]) == {"title", "fix_flow"}, (path.name, key)
            assert "model_changed" in issues[f"{key}_fix"]["fix_flow"]["abort"]
            assert "{replacement}" in issues[f"{key}_fix"]["fix_flow"]["step"]["confirm"]["description"]


def test_sync_writes_lifecycle_and_drops_shut_down_models(tmp_path) -> None:
    sync = _sync()
    raw = {
        "gpt-5": {"litellm_provider": "openai", "mode": "chat", "deprecation_date": "2026-12-11"},
        "gpt-5-2025-08-07": {"litellm_provider": "openai", "mode": "chat", "deprecation_date": "2026-12-11"},
        "gpt-6.2-sol": {"litellm_provider": "openai", "mode": "chat"},
        "gpt-4.1": {"litellm_provider": "openai", "mode": "chat", "deprecation_date": "2027-01-14"},
        "gemini/gemini-2.5-pro": {"litellm_provider": "gemini", "mode": "chat", "deprecation_date": "2026-12-01"},
        "openrouter/openai/gpt-5": {"litellm_provider": "openrouter", "mode": "chat", "deprecation_date": "2020-01-01"},
    }
    lifecycle = sync.build_lifecycle(raw)
    rows = lifecycle["models"]
    assert rows["gpt-5"] == {"shutdown": "2026-12-11", "replacement": "gpt-6.2-sol"}
    assert rows["gpt-5-2025-08-07"]["replacement"] == "gpt-6.2-sol"
    assert rows["gemini-2.5-pro"]["redirect"] is True
    assert "gpt-6.2-sol" not in rows
    catalog = sync.build_catalog(raw, None, lifecycle, TODAY)
    assert catalog["openai"] == ["gpt-6.2-sol", "gpt-4.1"]
    assert catalog["gemini"] == ["gemini-2.5-pro"]
    assert json.loads(sync.dump_lifecycle(lifecycle))["models"]["gpt-5"]["shutdown"] == "2026-12-11"
    const = tmp_path / "const.py"
    const.write_text(
        'API_OPENAI = "openai"\n_API_DEFAULT_MODEL = {API_OPENAI: "gpt-5"}\n'
        '_API_MODEL_CHOICES = {API_OPENAI: ["gpt-6.2-sol", "gpt-4.1"]}\n',
        encoding="utf-8",
    )
    text = sync.report(lifecycle, TODAY, const)
    assert "`gpt-5` (openai default): shut down 2026-12-11 → `gpt-6.2-sol`" in text
    assert "`gpt-4.1` (openai favourite): shuts down 2027-01-14" in text
    assert "gpt-6.2-sol` (" not in text


def test_bundled_files_agree() -> None:
    rows = json.loads((BASE / "model_lifecycle.json").read_text(encoding="utf-8"))["models"]
    catalog = json.loads((BASE / "model_catalog.json").read_text(encoding="utf-8"))
    for kind, names in catalog.items():
        if kind == "cursor":
            continue
        for name in names:
            row = rows.get(name) or {}
            gone = row.get("shutdown") and row["shutdown"] <= TODAY and not row.get("redirect")
            assert not gone, (kind, name)
    workflow = (ROOT / ".github" / "workflows" / "model-prices.yml").read_text(encoding="utf-8")
    for name in ("model_prices.json", "model_catalog.json", "model_lifecycle.json"):
        assert f"custom_components/ai_workspace/{name}" in workflow

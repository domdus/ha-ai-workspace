"""Reasoning effort per chat: which levels an engine and model take, and what a turn sends.

One scale for every engine: minimal < low < medium < high < xhigh < max. "" means Standard: nothing is
set and the agent's own effort (or the engine's and model's default) applies.

Where each level ends up:

- Claude Agent SDK / Claude Code (Runtime): ``ClaudeAgentOptions.effort`` (low … max; xhigh falls back to
  high on models without it). Opus 4.5: low–high; Opus/Sonnet 4.6: + max; Opus 4.7+, every 5.x model
  (Opus, Sonnet, Fable, Mythos): low, medium, high, xhigh, max. Haiku has no effort.
- OpenAI Codex (Runtime): the turn's reasoning effort (``model_reasoning_effort``). Codex lists the levels
  each model takes (``supportedReasoningEfforts``); without that list the OpenAI table below applies.
- Cursor SDK (Runtime): the model's own ``effort`` parameter, when Cursor's model list has one.
- Anthropic API: ``output_config.effort``. OpenAI, Azure, Gemini (OpenAI compatible), xAI, DeepSeek:
  ``reasoning_effort``. OpenRouter: ``reasoning.effort`` (it maps to the nearest level a model takes).

A level the model does not take is moved to the nearest one it does. A model without effort gets
nothing (the picker is hidden). An API that refuses the setting anyway gets the request again without it
(api_provider). Runtimes before EFFORT_RUNTIME_MIN only know the old agent effort tokens (fast,
high_fast, high): they get those, and the chat picker stays hidden for their engines.
"""

from __future__ import annotations

import copy
import re
from dataclasses import replace
from typing import Any

LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")
# The agent option's older values (Cursor's Fast / High / High fast) on the new scale.
LEGACY = {"fast": "low", "high_fast": "medium", "high": "high"}
# The oldest Runtime that takes the levels above (and reports Codex and Cursor levels per model).
EFFORT_RUNTIME_MIN = "1.6.8b2"
RUNTIME_KINDS = frozenset({"claude", "codex", "cursor"})

_CLAUDE_FULL = ("low", "medium", "high", "xhigh", "max")
_CLAUDE_46 = ("low", "medium", "high", "max")
_THREE = ("low", "medium", "high")
_OPENAI_5 = ("minimal", "low", "medium", "high")
_OPENAI_52 = ("low", "medium", "high", "xhigh")
_OPENAI_56 = ("low", "medium", "high", "xhigh", "max")
_CLAUDE_ALIASES = {"", "default", "opus", "sonnet", "opusplan", "best", "fable", "mythos"}


def normalize(value: Any) -> str:
    """A level on the common scale, "" for Standard or anything unknown."""
    text = str(value or "").strip().lower()
    if text in LEVELS:
        return text
    return LEGACY.get(text, "")


def _base(model: str) -> str:
    name = str(model or "").strip().lower()
    name = name.rpartition("/")[2]
    # claude-opus-5-5[1m], gpt-5.5:online and similar suffixes.
    return re.sub(r"[\[:].*$", "", name)


def claude_levels(model: str) -> tuple[str, ...]:
    name = _base(model)
    if name in _CLAUDE_ALIASES:
        return _CLAUDE_FULL
    if name == "haiku":
        return ()
    m = re.match(r"claude-(opus|sonnet|haiku|fable|mythos)-(\d+)(?:[-.](\d{1,2}))?(?:-|$)", name)
    if not m:
        return ()
    tier, major, minor = m.group(1), int(m.group(2)), int(m.group(3) or 0)
    if tier == "haiku":
        return ()
    if major >= 5:
        return _CLAUDE_FULL
    if major == 4 and tier == "opus" and minor >= 7:
        return _CLAUDE_FULL
    if major == 4 and minor == 6 and tier in {"opus", "sonnet"}:
        return _CLAUDE_46
    if major == 4 and minor == 5 and tier == "opus":
        return _THREE
    return ()


def openai_levels(model: str) -> tuple[str, ...]:
    name = _base(model)
    if re.match(r"o\d+(?:-mini)?$", name):
        return _THREE
    if name.startswith("gpt-oss"):
        return _THREE
    m = re.match(r"gpt-(\d+)(?:\.(\d+))?(?:-|$)", name)
    if not m:
        return ()
    if re.search(r"-pro(?:-|$)|chat|audio|realtime|search", name):
        return ()
    major, minor = int(m.group(1)), int(m.group(2) or 0)
    if major >= 6 or (major == 5 and minor >= 6):
        return _OPENAI_56
    if major == 5 and minor >= 2:
        return _OPENAI_52
    if major == 5 and minor == 1:
        return _THREE
    if major == 5:
        return _OPENAI_5
    return ()


def gemini_levels(model: str) -> tuple[str, ...]:
    name = _base(model)
    if name.startswith("gemma") or "gemma" in name:
        return ()
    if re.match(r"gemini-(?:pro|flash)(?:-lite)?-latest$", name):
        return _THREE
    m = re.match(r"gemini-(\d+)(?:\.(\d+))?", name)
    if not m:
        return ()
    major, minor = int(m.group(1)), int(m.group(2) or 0)
    if major >= 3 or (major == 2 and minor >= 5):
        return _THREE
    return ()


def xai_levels(model: str) -> tuple[str, ...]:
    name = _base(model)
    if "non-reasoning" in name or "multi-agent" in name:
        return ()
    if re.match(r"grok-3-mini", name):
        return ("low", "high")
    m = re.match(r"grok-(\d+)(?:\.(\d+))?(?:-|$)", name)
    if not m:
        return ()
    major, minor = int(m.group(1)), int(m.group(2) or 0)
    # grok-4.20 came before grok-4.3 (the minor part is a fraction) and takes no effort.
    if major == 4 and minor >= 10:
        return ()
    if major >= 5 or (major == 4 and minor >= 6):
        return ("low", "medium", "high", "xhigh")
    if major == 4 and minor >= 3:
        return _THREE
    return ()


def deepseek_levels(model: str) -> tuple[str, ...]:
    name = _base(model)
    if re.match(r"deepseek-v(\d+)", name) and int(re.match(r"deepseek-v(\d+)", name).group(1)) >= 4:
        return ("low", "high", "max")
    return ()


def openrouter_levels(model: str) -> tuple[str, ...]:
    vendor = str(model or "").strip().lower().partition("/")[0]
    if vendor == "openai":
        return openai_levels(model)
    if vendor == "anthropic":
        name = _base(model).replace(".", "-")
        return claude_levels(name if name.startswith("claude") else f"claude-{name}")
    if vendor == "google":
        return gemini_levels(model)
    if vendor == "x-ai":
        return xai_levels(model)
    if vendor == "deepseek":
        return deepseek_levels(model)
    return ()


def levels_for(kind: str, model: str, live: list[str] | tuple[str, ...] | None = None) -> list[str]:
    """Levels the chat picker offers for an engine (claude, codex, cursor or an API provider) and model.

    live: what the engine itself reported for this model (Codex, Cursor), preferred over the tables.
    """
    kind = str(kind or "").strip().lower()
    if live is not None:
        found = [level for level in LEVELS if level in {normalize(item) for item in live}]
        if found or kind == "cursor":
            return found
    if kind == "claude" or kind == "anthropic":
        found = claude_levels(model)
        if kind == "anthropic" and not str(model or "").strip():
            found = ()
    elif kind == "cursor":
        found = ()
    elif kind == "codex":
        found = openai_levels(model) if str(model or "").strip() else _THREE
    elif kind in {"openai", "azure"}:
        found = openai_levels(model)
    elif kind == "gemini":
        found = gemini_levels(model)
    elif kind == "xai":
        found = xai_levels(model)
    elif kind == "deepseek":
        found = deepseek_levels(model)
    elif kind == "openrouter":
        found = openrouter_levels(model)
    else:
        found = ()
    return list(found)


def clamp(level: str, levels: list[str] | tuple[str, ...]) -> str:
    """The level itself when offered, else the nearest offered one (the lower one on a tie)."""
    level = normalize(level)
    if not level or not levels:
        return ""
    if level in levels:
        return level
    want = LEVELS.index(level)
    ranked = sorted(
        (level_ for level_ in levels if level_ in LEVELS),
        key=lambda item: (abs(LEVELS.index(item) - want), LEVELS.index(item)),
    )
    return ranked[0] if ranked else ""


def legacy_token(level: str) -> str:
    """An old Runtime's agent effort token for a level (it ignores anything else)."""
    level = normalize(level)
    if level in {"minimal", "low"}:
        return "fast"
    if level == "medium":
        return "high_fast"
    if level in {"high", "xhigh", "max"}:
        return "high"
    return ""


def version_ok(have: str, want: str = EFFORT_RUNTIME_MIN) -> bool:
    from .discovery import _version_key

    have_key, want_key = _version_key(str(have or "")), _version_key(want)
    return have_key is not None and want_key is not None and have_key >= want_key


def provider_kind(provider: Any) -> str:
    """claude, codex, cursor (Runtime engines) or the API provider (openai, anthropic, gemini, …)."""
    kind = str(getattr(provider, "kind", "") or "")
    if kind in RUNTIME_KINDS:
        return kind
    settings = getattr(provider, "settings", None)
    return str(getattr(settings, "api_provider", "") or "")


def provider_model(provider: Any) -> str:
    if str(getattr(provider, "kind", "") or "") in RUNTIME_KINDS:
        # An empty model is the engine's default; the agent's info names it where it is known.
        return str(getattr(provider, "model", "") or getattr(getattr(provider, "info", None), "model", "") or "")
    settings = getattr(provider, "settings", None)
    return str(getattr(settings, "model", "") or "")


def provider_effort(provider: Any) -> str:
    """The agent's own effort setting, as stored (may be an old token such as fast)."""
    if str(getattr(provider, "kind", "") or "") in RUNTIME_KINDS:
        return str(getattr(provider, "effort", "") or "")
    settings = getattr(provider, "settings", None)
    return str(getattr(settings, "effort", "") or "")


def turn_effort(
    kind: str,
    model: str,
    chat: str,
    agent: str,
    *,
    runtime_version: str = "",
    live: list[str] | None = None,
) -> str:
    """What one turn sends: the chat's level (moved to one the model takes), else the agent's own.

    The agent's old tokens (fast, high, high_fast) go out unchanged, as before. Runtime engines on a
    Runtime older than EFFORT_RUNTIME_MIN get old tokens only.
    """
    runtime = kind in RUNTIME_KINDS
    new_runtime = not runtime or version_ok(runtime_version)
    chat_level = normalize(chat)
    if chat_level and new_runtime:
        level = clamp(chat_level, levels_for(kind, model, live))
        if level:
            return level
    raw = str(agent or "").strip().lower()
    if not raw or raw == "default":
        return ""
    if raw in LEGACY:
        return raw
    if raw not in LEVELS:
        return ""
    if runtime and not new_runtime:
        return legacy_token(raw)
    levels = levels_for(kind, model, live)
    # An agent default on a model without effort: nothing (the API would refuse it).
    return clamp(raw, levels) if levels else ("" if not runtime else raw)


def with_effort(provider: Any, effort: str) -> Any:
    """The same agent with another effort for one turn. The shared agent is not changed."""
    effort = str(effort or "").strip()
    if provider is None or effort == provider_effort(provider):
        return provider
    if str(getattr(provider, "kind", "") or "") in RUNTIME_KINDS:
        clone = copy.copy(provider)
        clone.effort = effort
        return clone
    settings = getattr(provider, "settings", None)
    if settings is None:
        return provider
    # One copy per effort, kept on the agent: a level the model refused stays refused (api_provider).
    clones = provider.__dict__.setdefault("_effort_clones", {})
    clone = clones.get(effort)
    if clone is None:
        clone = clones[effort] = type(provider)(provider.hass, replace(settings, effort=effort), provider.store)
    return clone

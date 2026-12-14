#!/usr/bin/env python3
"""Refresh custom_components/ai_workspace/model_prices.json from LiteLLM.

LiteLLM keeps a community-maintained list of model prices:
https://github.com/BerriAI/litellm (model_prices_and_context_window.json, MIT).
We keep only the providers AI Workspace talks to and only the cost fields.

It also writes model_catalog.json: the chat model ids each provider offers, used
as suggestions in the agent forms when the provider's own list cannot be fetched,
and model_lifecycle.json: shutdown dates (LiteLLM `deprecation_date`) plus the
replacement to offer. Models already shut down are left out of the catalog.
Speech models are covered too: LiteLLM's audio_transcription / audio_speech rows give the
dates, LIFECYCLE_HAND the successors, and OpenRouter's public speech model lists
(/audio/speech/models, /audio/transcriptions/models) are stored as `openrouter_speech`:
an OpenRouter speech model that is no longer listed counts as shut down there.

Usage: python3 scripts/sync_model_prices.py [--catalog-only] [--report FILE] [path-or-url]
--report writes the pull request text, flagging defaults and favourites with a shutdown date.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import re
import sys
import urllib.request
from pathlib import Path

SOURCE = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
OUT = Path(__file__).resolve().parents[1] / "custom_components" / "ai_workspace" / "model_prices.json"
CATALOG = OUT.with_name("model_catalog.json")
LIFECYCLE = OUT.with_name("model_lifecycle.json")
CONST = OUT.with_name("const.py")
OPENROUTER_SPEECH = {
    "stt": "https://openrouter.ai/api/v1/audio/transcriptions/models",
    "tts": "https://openrouter.ai/api/v1/audio/speech/models",
}

# First provider wins when two list the same model name.
PROVIDERS = ("openai", "anthropic", "gemini", "xai", "deepseek", "dashscope", "mistral")
CHAT_MODES = {"chat", "responses"}
FIELDS = {
    "input": "input_cost_per_token",
    "output": "output_cost_per_token",
    "cache_read": "cache_read_input_token_cost",
    "cache_write": "cache_creation_input_token_cost",
    # Anthropic: a cache entry kept for an hour costs more to write than the 5-minute one.
    "cache_write_1h": "cache_creation_input_token_cost_above_1hr",
}
# Long prompts cost more on some models (Gemini Pro above 200k, GPT-5.4 above 272k).
# The tier is picked by the size of one request's input.
TIERS = (100, 128, 200, 272)
for _tier in TIERS:
    FIELDS[f"input_above_{_tier}k"] = f"input_cost_per_token_above_{_tier}k_tokens"
    FIELDS[f"output_above_{_tier}k"] = f"output_cost_per_token_above_{_tier}k_tokens"
    FIELDS[f"cache_read_above_{_tier}k"] = f"cache_read_input_token_cost_above_{_tier}k_tokens"
    FIELDS[f"cache_write_above_{_tier}k"] = f"cache_creation_input_token_cost_above_{_tier}k_tokens"
# Speech priced per second is turned into per character (about 15 spoken characters per second).
CHARS_PER_SECOND = 15
CHARS_PER_TOKEN = 4


# LiteLLM provider -> AI Workspace provider whose model dropdown lists it.
CATALOG_PROVIDERS = {
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "gemini",
    "xai": "xai",
    "deepseek": "deepseek",
    "dashscope": "qwen",
    "ollama": "ollama",
}
# OpenRouter lists its models without a key; its form stays free text when that list is not reachable.
# Dated snapshots and non-chat variants make the dropdowns noisy; they can still be typed in.
_SKIP = re.compile(
    r"(-\d{4}-\d{2}-\d{2}|-\d{8}|-\d{2}-\d{4}|-\d{4}|-\d{3})$"
    r"|audio|realtime|tts|transcribe|search|image|embed|moderation|computer-use|robotics"
    r"|deep-research|experimental|-exp|preview-\d|gv2|customtools|vision-exp|lyria|-\d{4}-|^container$"
)
# Kept as-is on regenerate: the Cursor SDK lists its own models (scripts cannot reach it without a key).
_KEEP = ("cursor",)
# Providers whose shutdown dates count (OpenRouter and Ollama ids are the same models or local).
LIFECYCLE_PROVIDERS = ("openai", "anthropic", "gemini", "xai", "deepseek", "dashscope")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Hand-kept, from the providers' deprecation pages: what to switch to, and dates LiteLLM lacks.
# "redirect": the provider keeps answering the old id with the replacement after the date
# (still offered with a deprecated mark, never hidden).
LIFECYCLE_HAND: dict[str, dict] = {
    # OpenAI (developers.openai.com/api/docs/deprecations)
    "gpt-5": {"replacement": "gpt-6.2-sol"},
    "o3": {"replacement": "gpt-6.2-sol"},
    "gpt-5-pro": {"replacement": "gpt-6.2-sol"},
    "o3-pro": {"replacement": "gpt-6.2-sol"},
    "gpt-5-mini": {"replacement": "gpt-6.1-terra"},
    "gpt-5-nano": {"replacement": "gpt-6-luna"},
    "gpt-5.1": {"replacement": "gpt-6.2-sol"},
    "gpt-5.3-codex": {"replacement": "gpt-6.2-sol"},
    "gpt-5.4-nano": {"replacement": "gpt-6-luna"},
    "o1": {"replacement": "gpt-6.2-sol"},
    "o1-pro": {"replacement": "gpt-6.2-sol"},
    "o3-mini": {"replacement": "gpt-6.2-sol"},
    "o4-mini": {"replacement": "gpt-6.1-terra"},
    "gpt-4.1": {"replacement": "gpt-6-luna"},
    "gpt-4.1-mini": {"replacement": "gpt-6-luna"},
    "gpt-4.1-nano": {"replacement": "gpt-6-luna"},
    "gpt-4o": {"shutdown": "2027-01-14", "replacement": "gpt-6-luna"},
    "gpt-4o-mini": {"shutdown": "2027-01-14", "replacement": "gpt-6-luna"},
    "gpt-4-turbo": {"shutdown": "2026-10-23", "replacement": "gpt-6.2-sol"},
    "gpt-4": {"shutdown": "2026-10-23", "replacement": "gpt-6.2-sol"},
    "gpt-3.5-turbo": {"shutdown": "2026-10-23", "replacement": "gpt-6-luna"},
    "gpt-5-chat-latest": {"replacement": "gpt-6.2-sol"},
    "gpt-5.1-chat-latest": {"replacement": "gpt-6.2-sol"},
    "gpt-5.2-chat-latest": {"replacement": "gpt-6.2-sol"},
    "gpt-5.3-chat-latest": {"replacement": "gpt-6.2-sol"},
    # Anthropic (platform.claude.com/docs/en/about-claude/model-deprecations)
    "claude-sonnet-4-5": {"shutdown": "2026-11-30", "replacement": "claude-sonnet-5-5"},
    "claude-opus-4-5": {"shutdown": "2027-01-22", "replacement": "claude-opus-5-5"},
    "claude-opus-4-1": {"shutdown": "2026-08-05", "replacement": "claude-opus-5-5"},
    "claude-sonnet-4-0": {"shutdown": "2026-06-15", "replacement": "claude-sonnet-5-5"},
    "claude-sonnet-4": {"shutdown": "2026-06-15", "replacement": "claude-sonnet-5-5"},
    "claude-opus-4-0": {"shutdown": "2026-06-15", "replacement": "claude-opus-5-5"},
    "claude-opus-4": {"shutdown": "2026-06-15", "replacement": "claude-opus-5-5"},
    "claude-3-7-sonnet": {"shutdown": "2026-02-19", "replacement": "claude-sonnet-5-5"},
    "claude-3-5-haiku": {"shutdown": "2026-02-19", "replacement": "claude-haiku-5-5"},
    "claude-3-haiku": {"shutdown": "2026-04-20", "replacement": "claude-haiku-5-5"},
    # Gemini (aistudio.google.com/docs/deprecations): requests move on to the replacement.
    "gemini-2.5-pro": {"replacement": "gemini-3.8-flash", "redirect": True},
    "gemini-2.5-flash": {"replacement": "gemini-3.5-flash-lite", "redirect": True},
    "gemini-4-argon": {"replacement": "gemini-4-carbon", "redirect": True},
    "gemini-3.1-flash-lite-preview": {"replacement": "gemini-3.1-flash-lite"},
    "gemini-3.1-flash-lite": {"replacement": "gemini-3.5-flash-lite"},
    # DeepSeek (api-docs.deepseek.com/updates)
    "deepseek-chat": {"replacement": "deepseek-flash"},
    "deepseek-reasoner": {"replacement": "deepseek-flash"},
    "deepseek-v4-flash": {"replacement": "deepseek-flash", "redirect": True},
    # Speech. OpenAI: speech-to-text moves to gpt-transcribe (2027-02-26); text-to-speech to
    # gpt-realtime-2.1-mini on the Realtime API (2027-01-06).
    "whisper-1": {"replacement": "gpt-transcribe"},
    "gpt-4o-transcribe": {"replacement": "gpt-transcribe"},
    "gpt-4o-mini-transcribe": {"replacement": "gpt-transcribe"},
    "gpt-4o-mini-transcribe-2025-12-15": {"replacement": "gpt-transcribe"},
    "gpt-4o-mini-transcribe-2025-03-20": {"replacement": "gpt-transcribe"},
    "gpt-4o-transcribe-diarize": {"replacement": "gpt-transcribe"},
    "tts-1": {"replacement": "gpt-realtime-2.1-mini"},
    "tts-1-hd": {"replacement": "gpt-realtime-2.1-mini"},
    "gpt-4o-mini-tts": {"replacement": "gpt-realtime-2.1-mini"},
    # Gemini TTS previews end 2026-12-18.
    "gemini-2.5-flash-preview-tts": {"shutdown": "2026-12-18", "replacement": "gemini-3.8-flash-tts"},
    "gemini-2.5-pro-preview-tts": {"shutdown": "2026-12-18", "replacement": "gemini-3.8-flash-tts"},
    "gemini-3.1-flash-tts-preview": {"shutdown": "2026-12-18", "replacement": "gemini-3.8-flash-tts"},
}


def _load(where: str) -> dict:
    if where.startswith("http"):
        with urllib.request.urlopen(where, timeout=60) as resp:
            return json.load(resp)
    return json.loads(Path(where).read_text(encoding="utf-8"))


def _name(key: str) -> str:
    return key.rsplit("/", 1)[-1].strip().lower()


def _num(value: object) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out >= 0 else None


def _speech_rate(row: dict) -> float | None:
    per_char = _num(row.get("input_cost_per_character"))
    if per_char is not None:
        return per_char
    per_second = _num(row.get("output_cost_per_second"))
    if per_second is None:
        return None
    per_token = _num(row.get("input_cost_per_token")) or 0.0
    return per_second / CHARS_PER_SECOND + per_token / CHARS_PER_TOKEN


def build(raw: dict) -> dict:
    rank = {p: i for i, p in enumerate(PROVIDERS)}
    rows = [
        (rank[row["litellm_provider"]], "/" in key, key, row)
        for key, row in raw.items()
        if isinstance(row, dict) and row.get("litellm_provider") in rank
    ]
    models: dict[str, dict[str, float]] = {}
    speech: dict[str, dict[str, float]] = {}
    for _rank, _prefixed, key, row in sorted(rows):
        name = _name(key)
        mode = row.get("mode")
        if mode in CHAT_MODES and name not in models:
            price = {short: _num(row.get(field)) for short, field in FIELDS.items()}
            if price["input"] is None or price["output"] is None:
                continue
            models[name] = {k: v for k, v in price.items() if v is not None}
        elif mode == "audio_speech" and name not in speech:
            rate = _speech_rate(row)
            if rate is not None:
                speech[name] = {"character": round(rate, 12)}
        elif mode == "realtime" and name.startswith("gpt-realtime") and name not in speech:
            # Realtime voices read text aloud: text in, audio out, priced per token.
            audio = _num(row.get("output_cost_per_audio_token"))
            text_in = _num(row.get("input_cost_per_token"))
            if audio is not None and text_in is not None:
                rates = {"input": text_in, "audio_output": audio}
                if _num(row.get("output_cost_per_token")) is not None:
                    rates["output"] = _num(row.get("output_cost_per_token"))
                speech[name] = rates
    return {"source": SOURCE, "models": dict(sorted(models.items())), "speech": dict(sorted(speech.items()))}


def _natural(name: str) -> list:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


def build_lifecycle(raw: dict) -> dict:
    """Shutdown date, replacement and redirect flag per model id (dated snapshots included)."""
    models: dict[str, dict] = {}
    for key, row in raw.items():
        if not isinstance(row, dict) or row.get("litellm_provider") not in LIFECYCLE_PROVIDERS:
            continue
        date = str(row.get("deprecation_date") or "").strip()
        if not _DATE.match(date):
            continue
        name = _name(key)
        known = models.get(name)
        if not known or date < known["shutdown"]:
            models[name] = {"shutdown": date}
    for name, extra in LIFECYCLE_HAND.items():
        row = {**models.get(name, {}), **extra}
        if row.get("shutdown") or row.get("redirect"):
            models[name] = row
    for name, row in list(models.items()):
        # A dated snapshot inherits the replacement of its alias.
        base = re.sub(r"-(\d{4}-\d{2}-\d{2}|\d{8})$", "", name)
        if base != name and "replacement" not in row and models.get(base, {}).get("replacement"):
            row["replacement"] = models[base]["replacement"]
            if models[base].get("redirect"):
                row["redirect"] = True
    return {"source": SOURCE, "models": {name: models[name] for name in sorted(models)}}


def fetch_openrouter_speech(previous: dict | None = None) -> dict:
    """{"stt": [ids], "tts": [ids]} from OpenRouter (no key needed); the previous lists on failure."""
    out: dict[str, list[str]] = {}
    for kind, url in OPENROUTER_SPEECH.items():
        try:
            rows = _load(url)
            rows = rows.get("data") if isinstance(rows, dict) else rows
            ids = sorted({str(row.get("id")).strip() for row in rows or [] if isinstance(row, dict) and row.get("id")})
        except Exception as err:  # noqa: BLE001 - keep the last good list
            print(f"OpenRouter {kind} list not reachable ({err}); keeping the previous one.", file=sys.stderr)
            ids = []
        # An empty or tiny answer is an outage, not a catalogue: never mark everything shut down.
        if len(ids) < 5:
            ids = list(((previous or {}).get(kind)) or [])
        if ids:
            out[kind] = ids
    return out


def retired(lifecycle: dict, name: str, today: str) -> bool:
    """Shut down and not redirected: requests fail."""
    row = (lifecycle.get("models") or {}).get(name) or {}
    date = str(row.get("shutdown") or "")
    return bool(date and date <= today and not row.get("redirect"))


def dump_lifecycle(data: dict) -> str:
    lines = ["{", f'  "source": {json.dumps(data["source"])},', '  "models": {']
    items = list(data["models"].items())
    for i, (name, row) in enumerate(items):
        comma = "," if i < len(items) - 1 else ""
        lines.append(f"    {json.dumps(name)}: {json.dumps(row, sort_keys=True)}{comma}")
    speech = data.get("openrouter_speech") or {}
    if speech:
        lines += ["  },", '  "openrouter_speech": {']
        kinds = sorted(speech)
        for i, kind in enumerate(kinds):
            comma = "," if i < len(kinds) - 1 else ""
            lines.append(f"    {json.dumps(kind)}: {json.dumps(speech[kind])}{comma}")
    lines += ["  }", "}"]
    return "\n".join(lines) + "\n"


def _const_lists(path: Path = CONST) -> dict[str, list[str]]:
    """Defaults and favourites in const.py, labelled e.g. "openai default", without importing HA."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: dict[str, str] = {}
    out: dict[str, list[str]] = {}
    wanted = {
        "_API_DEFAULT_MODEL": "default",
        "_API_MODEL_CHOICES": "favourite",
        "_STT_MODEL": "speech-to-text default",
        "_STT_MODEL_CHOICES": "speech-to-text",
        "_TTS_MODEL": "text-to-speech default",
        "_TTS_MODEL_CHOICES": "text-to-speech",
    }
    # Custom servers name their own models (whisper-1, tts-1 on a local server keep working).
    skip = {"compatible", "ollama", "azure"}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        target = node.targets[0].id
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            names[target] = node.value.value
        if target not in wanted or not isinstance(node.value, ast.Dict):
            continue
        for key, value in zip(node.value.keys, node.value.values):
            kind = key.value if isinstance(key, ast.Constant) else names.get(getattr(key, "id", ""), "?")
            if kind in skip:
                continue
            items = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
            for item in items:
                if isinstance(item, ast.Constant) and isinstance(item.value, str) and item.value:
                    out.setdefault(item.value, []).append(f"{kind} {wanted[target]}")
    return out


def report(lifecycle: dict, today: str, const: Path = CONST) -> str:
    """Pull request text: the usual note plus every default/favourite that has a shutdown date."""
    rows = lifecycle.get("models") or {}
    listed = {kind: set(ids) for kind, ids in (lifecycle.get("openrouter_speech") or {}).items()}
    flagged = []
    for model, where in sorted(_const_lists(const).items()):
        for kind, label in (("stt", "openrouter speech-to-text"), ("tts", "openrouter text-to-speech")):
            if listed.get(kind) and any(w.startswith(label) for w in where) and model not in listed[kind]:
                flagged.append(f"- `{model}` ({', '.join(where)}): no longer listed by OpenRouter")
        row = rows.get(model.rsplit("/", 1)[-1])
        if not row:
            continue
        date = row.get("shutdown") or "?"
        state = "shut down" if date != "?" and date <= today else "shuts down"
        repl = f" → `{row['replacement']}`" if row.get("replacement") else ""
        redirect = " (redirected)" if row.get("redirect") else ""
        flagged.append(f"- `{model}` ({', '.join(where)}): {state} {date}{redirect}{repl}")
    text = [
        "Weekly refresh of `model_prices.json`, `model_catalog.json` and `model_lifecycle.json` from",
        "[LiteLLM's price list](https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json).",
        "Check the diff for surprising price jumps before merging.",
        "",
    ]
    if flagged:
        text += [
            "**Defaults / favourites with a shutdown date** – update `_API_DEFAULT_MODEL` / `_API_MODEL_CHOICES`"
            " (speech: `_STT_MODEL` / `_TTS_MODEL` and their `_CHOICES`) in `const.py`, and `LIFECYCLE_HAND`"
            " in `scripts/sync_model_prices.py` for the replacement:",
            "",
            *flagged,
        ]
    else:
        text.append("No default or favourite model has a shutdown date.")
    return "\n".join(text) + "\n"


def build_catalog(raw: dict, previous: dict | None = None, lifecycle: dict | None = None, today: str = "") -> dict[str, list[str]]:
    found: dict[str, set[str]] = {}
    for key, row in raw.items():
        if not isinstance(row, dict) or row.get("mode") not in CHAT_MODES:
            continue
        target = CATALOG_PROVIDERS.get(str(row.get("litellm_provider") or ""))
        if not target:
            continue
        name = key.strip()
        prefix = f"{row['litellm_provider']}/"
        if name.startswith(prefix):
            name = name[len(prefix):]
        if target != "openrouter":
            name = _name(name)
        if not name or _SKIP.search(name.lower()):
            continue
        if lifecycle and today and retired(lifecycle, _name(name), today):
            continue
        found.setdefault(target, set()).add(name)
    out = {kind: sorted(names, key=_natural, reverse=True) for kind, names in sorted(found.items())}
    for kind in _KEEP:
        if previous and previous.get(kind):
            out[kind] = previous[kind]
    return dict(sorted(out.items()))


def dump_catalog(data: dict[str, list[str]]) -> str:
    lines = ["{"]
    items = list(data.items())
    for i, (kind, names) in enumerate(items):
        comma = "," if i < len(items) - 1 else ""
        lines.append(f"  {json.dumps(kind)}: {json.dumps(names)}{comma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def dump(data: dict) -> str:
    lines = ["{", f'  "source": {json.dumps(data["source"])},']
    for section in ("models", "speech"):
        items = list(data[section].items())
        lines.append(f'  "{section}": {{')
        for i, (name, price) in enumerate(items):
            comma = "," if i < len(items) - 1 else ""
            lines.append(f"    {json.dumps(name)}: {json.dumps(price, sort_keys=True)}{comma}")
        lines.append("  }," if section == "models" else "  }")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main() -> int:
    argv = sys.argv[1:]
    report_path = ""
    if "--report" in argv:
        at = argv.index("--report")
        report_path = argv[at + 1] if at + 1 < len(argv) else ""
        del argv[at : at + 2]
    args = [arg for arg in argv if not arg.startswith("--")]
    raw = _load(args[0] if args else SOURCE)
    today = dt.date.today().isoformat()
    lifecycle = build_lifecycle(raw)
    previous_lifecycle = json.loads(LIFECYCLE.read_text(encoding="utf-8")) if LIFECYCLE.is_file() else {}
    speech = fetch_openrouter_speech(previous_lifecycle.get("openrouter_speech"))
    if speech:
        lifecycle["openrouter_speech"] = speech
    LIFECYCLE.write_text(dump_lifecycle(lifecycle), encoding="utf-8")
    print(f"Wrote {len(lifecycle['models'])} lifecycle rows to {LIFECYCLE}")
    if report_path:
        Path(report_path).write_text(report(lifecycle, today), encoding="utf-8")
    previous = json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.is_file() else None
    catalog = build_catalog(raw, previous, lifecycle, today)
    CATALOG.write_text(dump_catalog(catalog), encoding="utf-8")
    print(f"Wrote {sum(len(v) for v in catalog.values())} model ids for {len(catalog)} providers to {CATALOG}")
    if "--catalog-only" in argv:
        return 0
    data = build(raw)
    if len(data["models"]) < 100:
        print(f"Only {len(data['models'])} models found; refusing to overwrite.", file=sys.stderr)
        return 1
    OUT.write_text(dump(data), encoding="utf-8")
    print(f"Wrote {len(data['models'])} models and {len(data['speech'])} voices to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

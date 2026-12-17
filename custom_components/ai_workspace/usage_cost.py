"""Mini LiteLLM-style cost math: vendor prices + usage from provider replies.

List prices come from model_prices.json, a filtered copy of LiteLLM's price list
(https://github.com/BerriAI/litellm) refreshed by scripts/sync_model_prices.py.
Cursor billed cents win when the SDK reports them. Cloud agents use list prices
(per token) plus cache/reasoning when those fields exist. Unknown models still
record tokens with cost left empty.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import logging
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

SIGNAL_USAGE_UPDATE = "ai_workspace_usage_update"
EVENT_USAGE = "ai_workspace_usage"

PRICE_FILE = Path(__file__).with_name("model_prices.json")

# USD per token for models LiteLLM does not list. Cursor values are estimates
# unless charged_cents is present on the turn.
_EXTRA_PRICES: dict[str, dict[str, float]] = {
    "composer-2.5": {"input": 1.25e-6, "output": 6.0e-6, "cache_read": 1.25e-7},
    "composer-2": {"input": 1.25e-6, "output": 6.0e-6, "cache_read": 1.25e-7},
    "composer-1.5": {"input": 1.25e-6, "output": 6.0e-6, "cache_read": 1.25e-7},
    "cursor-small": {"input": 1.5e-7, "output": 6.0e-7},
    "claude-opus-4-1": {"input": 1.5e-5, "output": 7.5e-5, "cache_read": 1.5e-6, "cache_write": 1.875e-5},
    "gemini-1.5-pro": {"input": 1.25e-6, "output": 5.0e-6},
    "gemini-1.5-flash": {"input": 7.5e-8, "output": 3.0e-7},
    "qwen3-plus": {"input": 4.0e-7, "output": 1.2e-6, "cache_read": 1.0e-7},
    "qwen2.5": {"input": 4.0e-7, "output": 1.2e-6},
    "grok-4": {"input": 3.0e-6, "output": 1.5e-5, "cache_read": 7.5e-7},
    "gemini-2.5-flash-preview-tts": {"input": 5.0e-7, "output": 1.0e-5},
    "gemini-2.5-flash-tts": {"input": 5.0e-7, "output": 1.0e-5},
    # LiteLLM gemini/gemini-3.8-flash(-lite)-tts: audio output per token.
    "gemini-3.8-flash-tts": {"input": 5.0e-7, "output": 9.0e-6},
    "gemini-3.8-flash-lite-tts": {"input": 5.0e-7, "output": 6.0e-6},
}

# Local models run on your own hardware; these always win.
_LOCAL_PRICES: dict[str, dict[str, float]] = {
    "llama3.2": {"input": 0.0, "output": 0.0},
    "llama3.1": {"input": 0.0, "output": 0.0},
    "mistral": {"input": 0.0, "output": 0.0},
    "gemma3": {"input": 0.0, "output": 0.0},
}


def _load_price_file(path: Path = PRICE_FILE) -> tuple[dict, dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        _LOGGER.warning("Model price list %s could not be read: %s", path.name, err)
        return {}, {}
    return dict(data.get("models") or {}), dict(data.get("speech") or {})


_SYNCED_PRICES, _SYNCED_SPEECH = _load_price_file()
_PRICES: dict[str, dict[str, float]] = {**_EXTRA_PRICES, **_SYNCED_PRICES, **_LOCAL_PRICES}

_ALIASES = {
    "gpt-5-chat-latest": "gpt-5",
    "gpt-4o-2024-08-06": "gpt-4o",
    "gpt-4o-mini-2024-07-18": "gpt-4o-mini",
    "claude-3-5-sonnet-latest": "claude-3-5-sonnet",
    "claude-3-5-haiku-latest": "claude-3-5-haiku",
    "claude-sonnet-4-5-20250929": "claude-sonnet-4-5",
    "claude-haiku-4-5-20251001": "claude-haiku-4-5",
    "deepseek-chat-v3": "deepseek-chat",
    "qwen2.5:latest": "qwen2.5",
    "llama3.2:latest": "llama3.2",
    "openai/gpt-4o-mini-tts": "gpt-4o-mini-tts",
    "openai/tts-1": "tts-1",
    "openai/tts-1-hd": "tts-1-hd",
}

# USD per character for /audio/speech. Separate from chat token prices so
# gpt-4o-mini-tts never inherits gpt-4o-mini chat rates. gpt-4o-mini-tts is
# billed per audio second (about $0.015 a minute, roughly 15 characters a second).
_SPEECH_PRICES: dict[str, dict[str, float]] = {
    "gpt-4o-mini-tts": {"character": 0.015 / 60 / 15},
    "tts-1": {"character": 15.0 / 1_000_000},
    "tts-1-hd": {"character": 30.0 / 1_000_000},
    # xAI text-to-speech, beta list price.
    "grok-tts": {"character": 4.20 / 1_000_000},
    # Realtime voices (text in, audio out), per token; LiteLLM gpt-realtime-2.1(-mini).
    "gpt-realtime-2.1-mini": {"input": 6.0e-7, "output": 2.4e-6, "audio_output": 2.0e-5},
    "gpt-realtime-2.1": {"input": 4.0e-6, "output": 2.4e-5, "audio_output": 6.4e-5},
    **_SYNCED_SPEECH,
}


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    # Part of cache_write_tokens that Anthropic keeps for an hour (priced higher).
    cache_write_1h_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    characters: int = 0
    cost_usd: float | None = None
    charged_cents: int | None = None
    cost_source: str = ""
    model: str = ""
    run_id: str = ""

    def add(self, other: "TokenUsage") -> "TokenUsage":
        cost = None
        if self.cost_usd is not None or other.cost_usd is not None:
            cost = (self.cost_usd or 0.0) + (other.cost_usd or 0.0)
        cents = None
        if self.charged_cents is not None or other.charged_cents is not None:
            cents = (self.charged_cents or 0) + (other.charged_cents or 0)
        prompt = self.prompt_tokens + other.prompt_tokens
        completion = self.completion_tokens + other.completion_tokens
        cache_read = self.cache_read_tokens + other.cache_read_tokens
        cache_write = self.cache_write_tokens + other.cache_write_tokens
        return TokenUsage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            cache_write_1h_tokens=self.cache_write_1h_tokens + other.cache_write_1h_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
            total_tokens=counted_tokens(
                prompt,
                completion,
                cache_read,
                cache_write,
                self.total_tokens + other.total_tokens,
            ),
            characters=self.characters + other.characters,
            cost_usd=cost,
            charged_cents=cents,
            cost_source=other.cost_source or self.cost_source,
            model=other.model or self.model,
            run_id=other.run_id or self.run_id,
        )

    def update(self, other: "TokenUsage") -> "TokenUsage":
        """Merge a later report of the same request.

        Anthropic streams usage twice per request: message_start with the input, then
        message_delta with running totals that may repeat the input. Adding them would
        count the input twice, so each count keeps the larger value.
        """
        prompt = max(self.prompt_tokens, other.prompt_tokens)
        completion = max(self.completion_tokens, other.completion_tokens)
        cache_read = max(self.cache_read_tokens, other.cache_read_tokens)
        cache_write = max(self.cache_write_tokens, other.cache_write_tokens)
        return replace(
            self,
            prompt_tokens=prompt,
            completion_tokens=completion,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            cache_write_1h_tokens=max(self.cache_write_1h_tokens, other.cache_write_1h_tokens),
            reasoning_tokens=max(self.reasoning_tokens, other.reasoning_tokens),
            total_tokens=counted_tokens(prompt, completion, cache_read, cache_write, 0),
            model=other.model or self.model,
        )

    def empty(self) -> bool:
        return not (
            self.prompt_tokens
            or self.completion_tokens
            or self.total_tokens
            or self.cache_read_tokens
            or self.cache_write_tokens
            or self.characters
            or self.charged_cents
            or (self.cost_usd is not None and self.cost_usd != 0)
        )


def _int(value: object) -> int:
    try:
        if value is None or value is False:
            return 0
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _float(value: object) -> float | None:
    try:
        if value is None or value is False:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_dict(value: object) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for name in (
        "prompt_tokens",
        "completion_tokens",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cache_write_1h_tokens",
        "cache_creation",
        "reasoning_tokens",
        "promptTokenCount",
        "candidatesTokenCount",
        "totalTokenCount",
        "cachedContentTokenCount",
        "thoughtsTokenCount",
        "prompt_tokens_details",
        "completion_tokens_details",
        "input_tokens_details",
        "output_tokens_details",
        "usageMetadata",
        "usage",
        "cost",
        "total_cost",
        "charged_cents",
        "total_cents",
        "model",
        "run_id",
    ):
        if hasattr(value, name):
            out[name] = getattr(value, name)
    return out


def normalize_model(name: str) -> str:
    text = str(name or "").strip().lower()
    if not text:
        return ""
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    if ":" in text and not text.startswith("gpt"):
        text = text.split(":", 1)[0]
    return text


def lookup_price(model: str) -> tuple[str, dict[str, float] | None]:
    raw = normalize_model(model)
    if not raw:
        return "", None
    key = _ALIASES.get(raw, raw)
    if key in _PRICES:
        return key, _PRICES[key]
    # OpenRouter writes claude-sonnet-4.5 where Anthropic uses claude-sonnet-4-5.
    dashed = key.replace(".", "-")
    if dashed in _PRICES:
        return dashed, _PRICES[dashed]
    best = ""
    for candidate in _PRICES:
        if key.startswith(candidate) and len(candidate) > len(best):
            best = candidate
    if best:
        return best, _PRICES[best]
    parts = key.split("-")
    while len(parts) > 2:
        parts.pop()
        guess = "-".join(parts)
        if guess in _PRICES:
            return guess, _PRICES[guess]
    return key, None


def lookup_speech_price(model: str) -> tuple[str, dict[str, float] | None]:
    raw = normalize_model(model)
    if not raw:
        return "", None
    key = _ALIASES.get(raw, raw)
    if key in _SPEECH_PRICES:
        return key, _SPEECH_PRICES[key]
    best = ""
    for candidate in _SPEECH_PRICES:
        if key.startswith(candidate) and len(candidate) > len(best):
            best = candidate
    if best:
        return best, _SPEECH_PRICES[best]
    return key, None


def parse_usage(blob: object, *, model: str = "", run_id: str = "") -> TokenUsage:
    data = _as_dict(blob)
    nested = data.get("usage") or data.get("usageMetadata")
    if isinstance(nested, dict) or nested is not None:
        inner = _as_dict(nested)
        if inner:
            data = {**inner, **{k: v for k, v in data.items() if k not in inner}}
    details_in = _as_dict(data.get("prompt_tokens_details") or data.get("input_tokens_details"))
    details_out = _as_dict(data.get("completion_tokens_details") or data.get("output_tokens_details"))
    prompt = _int(
        data.get("prompt_tokens")
        or data.get("input_tokens")
        or data.get("promptTokenCount")
        or data.get("inputTokenCount")
    )
    completion = _int(
        data.get("completion_tokens")
        or data.get("output_tokens")
        or data.get("candidatesTokenCount")
        or data.get("outputTokenCount")
    )
    cache_read = _int(
        data.get("cache_read_tokens")
        or data.get("cache_read_input_tokens")
        or data.get("cachedContentTokenCount")
        or details_in.get("cached_tokens")
        or details_in.get("cache_read")
    )
    cache_write = _int(
        data.get("cache_write_tokens")
        or data.get("cache_creation_input_tokens")
        or details_in.get("cache_write")
        or details_in.get("cache_creation")
    )
    created = _as_dict(data.get("cache_creation"))
    cache_write_1h = min(
        cache_write,
        _int(data.get("cache_write_1h_tokens") or created.get("ephemeral_1h_input_tokens")),
    )
    reasoning = _int(
        data.get("reasoning_tokens")
        or data.get("thoughtsTokenCount")
        or details_out.get("reasoning_tokens")
    )
    total = counted_tokens(
        prompt,
        completion,
        cache_read,
        cache_write,
        _int(data.get("total_tokens") or data.get("totalTokenCount")),
    )
    cost = _float(data.get("cost") if data.get("cost") is not None else data.get("total_cost"))
    cents = data.get("charged_cents")
    if cents is None:
        cents = data.get("total_cents")
    charged = _int(cents) if cents is not None else None
    if charged == 0 and cents is None:
        charged = None
    source = ""
    if charged is not None:
        source = "cursor_sdk"
        cost = charged / 100.0
    elif cost is not None:
        source = "provider"
    elif _float(data.get("cost_usd")) is not None:
        cost = _float(data.get("cost_usd"))
        # Our own usage event, read back, keeps the estimate made per request. Any other
        # cost_usd was reported by the provider (Claude Code, the Cursor SDK) and must not
        # be replaced by a list-price estimate.
        source = "estimate" if data.get("cost_source") == "estimate" else "provider"
    used_model = str(data.get("model") or model or "").strip()
    used_run = str(data.get("run_id") or run_id or "").strip()
    return TokenUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        cache_write_1h_tokens=cache_write_1h,
        reasoning_tokens=reasoning,
        total_tokens=total,
        cost_usd=cost,
        charged_cents=charged,
        cost_source=source,
        model=used_model,
        run_id=used_run,
    )


def counted_tokens(
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    total_tokens: int = 0,
) -> int:
    """Tokens Anthropic-style invoices count.

    OpenAI folds cache into ``prompt_tokens``. Claude reports uncached input
    separately, so cache read/write must be added or a house-check looks like a
    few thousand tokens while the bill is hundreds of thousands.
    """
    prompt = int(prompt_tokens or 0)
    completion = int(completion_tokens or 0)
    read = int(cache_read_tokens or 0)
    write = int(cache_write_tokens or 0)
    stored = int(total_tokens or 0)
    if prompt >= read + write:
        return stored or (prompt + completion)
    return prompt + read + write + completion


def uncached_prompt_tokens(prompt_tokens: int, cache_read_tokens: int, cache_write_tokens: int) -> int:
    prompt = int(prompt_tokens or 0)
    cached = int(cache_read_tokens or 0) + int(cache_write_tokens or 0)
    if prompt >= cached:
        return max(0, prompt - cached)
    return max(0, prompt)


# Input sizes above which some models charge more, highest first.
_TIERS = (272, 200, 128, 100)


def input_tokens(prompt_tokens: int, cache_read_tokens: int, cache_write_tokens: int) -> int:
    """All input of one request, cached or not. Anthropic reports the uncached part only."""
    prompt = int(prompt_tokens or 0)
    cached = int(cache_read_tokens or 0) + int(cache_write_tokens or 0)
    return prompt if prompt >= cached else prompt + cached


def tier_rates(rates: dict[str, float], size: int) -> dict[str, float]:
    """The rates for a request of this many input tokens.

    The tier applies to input, cache, and output of that request, as the providers bill it.
    A rate the tier does not list stays at the normal rate.
    """
    for tier in _TIERS:
        if size > tier * 1000 and f"input_above_{tier}k" in rates:
            out = dict(rates)
            for kind in ("input", "output", "cache_read", "cache_write"):
                value = rates.get(f"{kind}_above_{tier}k")
                if value is not None:
                    out[kind] = value
            return out
    return rates


def estimate_cost(usage: TokenUsage, model: str = "") -> TokenUsage:
    """List-price cost of one request.

    Price each request on its own, then add them up: the long-context tier depends on the
    size of a single request, not on the sum over a turn. A sum that is already priced
    (cost_source "estimate") keeps its cost.
    """
    if usage.charged_cents is not None:
        return replace(usage, cost_usd=usage.charged_cents / 100.0, cost_source="cursor_sdk")
    if usage.cost_usd is not None and usage.cost_source in {"provider", "estimate"}:
        tokens = counted_tokens(
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
            usage.total_tokens,
        )
        return replace(usage, total_tokens=tokens)
    name, rates = lookup_price(model or usage.model)
    out = replace(usage, model=usage.model or name)
    tokens = counted_tokens(
        out.prompt_tokens,
        out.completion_tokens,
        out.cache_read_tokens,
        out.cache_write_tokens,
        out.total_tokens,
    )
    out = replace(out, total_tokens=tokens)
    if not rates:
        return out
    rates = tier_rates(rates, input_tokens(out.prompt_tokens, out.cache_read_tokens, out.cache_write_tokens))
    billed_prompt = uncached_prompt_tokens(out.prompt_tokens, out.cache_read_tokens, out.cache_write_tokens)
    cost = billed_prompt * rates.get("input", 0.0)
    cost += out.cache_read_tokens * rates.get("cache_read", rates.get("input", 0.0) * 0.1)
    hour = min(out.cache_write_1h_tokens, out.cache_write_tokens)
    cost += (out.cache_write_tokens - hour) * rates.get("cache_write", rates.get("input", 0.0) * 1.25)
    cost += hour * rates.get("cache_write_1h", rates.get("input", 0.0) * 2.0)
    output_tokens = out.completion_tokens
    # Some providers already fold reasoning into completion_tokens.
    if out.reasoning_tokens and out.reasoning_tokens > out.completion_tokens:
        output_tokens = out.reasoning_tokens
    cost += output_tokens * rates.get("output", 0.0)
    return replace(out, cost_usd=round(cost, 8), cost_source="estimate")


def estimate_worker_cost(usage: TokenUsage) -> TokenUsage:
    """Cost of a worker job: billed cents, else the engine's own cost, else list price.

    The list price needs a model the price list knows. Without one (Codex reports no
    price and often no model) the tokens are kept and the cost stays unknown, marked as
    an estimate so it never reads as a provider charge.
    """
    out = estimate_cost(usage, model=usage.model)
    if out.cost_usd is None:
        return replace(out, cost_source="estimate")
    return out


def estimate_tts_cost(text: str, model: str = "") -> TokenUsage:
    """List-price estimate for OpenAI-style /audio/speech (characters, not tokens)."""
    chars = len(str(text or ""))
    name, rates = lookup_speech_price(model)
    out = TokenUsage(model=str(model or name or "").strip(), characters=chars)
    if not chars or not rates or "character" not in rates:
        # Token-priced voices (Realtime) have no per-character rate: cost unknown, not zero.
        return out
    cost = chars * float(rates.get("character") or 0.0)
    return replace(out, cost_usd=round(cost, 8), cost_source="estimate")


def realtime_speech_usage(usage: object, model: str, text: str = "") -> TokenUsage:
    """List-price cost of one Realtime voice clip from `response.done` usage.

    Text in at the input rate, audio out at the audio rate, the transcript the model writes
    alongside at the text output rate. Without usage the clip is counted by characters only.
    """
    data = _as_dict(usage)
    if not data:
        return estimate_tts_cost(text, model)
    details_in = _as_dict(data.get("input_token_details"))
    details_out = _as_dict(data.get("output_token_details"))
    prompt = _int(data.get("input_tokens"))
    completion = _int(data.get("output_tokens"))
    cached = _int(details_in.get("cached_tokens"))
    audio_out = _int(details_out.get("audio_tokens")) if details_out else completion
    text_out = max(0, completion - audio_out)
    name, rates = lookup_speech_price(model)
    out = TokenUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        cache_read_tokens=cached,
        total_tokens=counted_tokens(prompt, completion, cached, 0, _int(data.get("total_tokens"))),
        characters=len(str(text or "")),
        model=str(model or name or "").strip(),
    )
    if not rates or "audio_output" not in rates:
        return out
    cost = max(0, prompt - cached) * rates.get("input", 0.0)
    cost += cached * rates.get("cache_read", rates.get("input", 0.0) * 0.1)
    cost += audio_out * rates["audio_output"] + text_out * rates.get("output", 0.0)
    return replace(out, cost_usd=round(cost, 8), cost_source="estimate")


def usage_payload(usage: TokenUsage) -> dict[str, Any]:
    return {
        "type": "usage",
        "model": usage.model,
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
        "cache_write_1h_tokens": usage.cache_write_1h_tokens,
        "reasoning_tokens": usage.reasoning_tokens,
        "total_tokens": counted_tokens(
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
            usage.total_tokens,
        ),
        "characters": usage.characters,
        "cost_usd": usage.cost_usd,
        "cost_source": usage.cost_source,
        "charged_cents": usage.charged_cents,
        "run_id": usage.run_id,
    }


def empty_summary() -> dict[str, Any]:
    return {
        "turns": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "total_tokens": 0,
        "characters": 0,
        "cost_usd": 0.0,
        "missing_cost": False,
    }

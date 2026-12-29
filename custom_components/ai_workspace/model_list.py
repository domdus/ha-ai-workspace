"""Model ids an agent can pick: the provider's own list when it answers, else the bundled catalog.

Every list goes through rank_models: the configured model first, then the favourites
(const._API_MODEL_CHOICES) in their order, then the rest by family and newest version first,
deprecated models at the end. Shut-down models (model_lifecycle) are left out, and so are ids
most accounts cannot use with a chat agent (program-gated, previews, Codex-only), unless configured.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from typing import Any

from aiohttp import ClientError, ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    API_ANTHROPIC,
    API_AZURE,
    API_DEEPSEEK,
    API_GEMINI,
    API_OPENAI,
    API_OPENROUTER,
    API_QWEN,
    API_XAI,
    DOMAIN,
    MODE_CLAUDE,
    MODE_CODEX,
    MODE_CURSOR,
    api_model_choices,
    api_model_picks,
    default_api_base,
    default_api_model,
)
from .model_lifecycle import DEPRECATED, RETIRED, note_live_dates, status as lifecycle_status

_LOGGER = logging.getLogger(__name__)
_CACHE = f"{DOMAIN}_model_lists"
_TTL = 3600
# A provider that does not answer is not asked again for a minute, so forms do not wait each time.
_MISS_TTL = 60
_ANTHROPIC_VERSION = "2023-06-01"
# /models also lists embeddings, speech, images, video and dated snapshots. Those can still be typed in.
_NOT_CHAT = re.compile(
    r"embed|whisper|tts|transcribe|dall-e|image|audio|realtime|moderation|davinci|babbage"
    r"|search|computer-use|veo|imagen|lyria|aqa|rerank|guard|sora|nano-banana|robotics"
    r"|(^|-)live(-|$)|translate|turbo-instruct|^container$"
    r"|-\d{4}-\d{2}-\d{2}$|-\d{8}$|-\d{4}$",
    re.IGNORECASE,
)


# Only for programs (life sciences, cyber, healthcare, law, research previews): hidden unless configured.
_GATED = re.compile(r"rosalind|daybreak|cyber|healthcare|(^|-)law($|-)|mythos", re.IGNORECASE)
# Not for a chat agent on the API: aliases that move (chat-latest, grok-4.7-latest), Codex-only, previews and experiments, fine-tunes.
_NOT_FOR_CHAT_AGENT = re.compile(
    r"-latest$|codex|preview|(^|-)exp($|-)|experimental|^ft:|:ft-|deep-research|multi-agent",
    re.IGNORECASE,
)
# Kinds whose lists are filtered and grouped by family (Cursor and Codex keep their own order).
_FILTERED = {API_OPENAI, API_ANTHROPIC, API_GEMINI, API_XAI, API_DEEPSEEK, API_QWEN, API_OPENROUTER, MODE_CLAUDE}
_KEEP_ORDER = {MODE_CURSOR, MODE_CODEX}
_VENDORS = ("openai", "anthropic", "google", "x-ai", "deepseek", "qwen")
_CLAUDE_TIERS = ("opus", "sonnet", "haiku", "fable")


def hidden(kind: str, name: str) -> bool:
    """Not offered in lists for this kind of agent (a configured or typed id still works)."""
    if _GATED.search(name):
        return True
    return kind in _FILTERED and bool(_NOT_FOR_CHAT_AGENT.search(name))


def _version(*parts: str | None) -> tuple[float, ...]:
    return tuple(-float(part) for part in parts if part)


def family_key(name: str) -> tuple:
    """Sort key: vendor (OpenRouter), family (gpt-6 > gpt-5 > gpt-4 > o-series; claude by generation;
    gemini and grok by version), then the newest version first."""
    vendor, _, base = name.lower().rpartition("/")
    lead = (_VENDORS.index(vendor) if vendor in _VENDORS else len(_VENDORS), vendor)
    if m := re.match(r"gpt-(\d+)(?:\.(\d+))?", base):
        major = int(m.group(1))
        return (*lead, 0 if major >= 6 else 1 if major == 5 else 2, _version(m.group(1), m.group(2) or "0"), base)
    if m := re.match(r"o(\d+)(?:-|$)", base):
        return (*lead, 3, _version(m.group(1)), base)
    if m := re.match(r"claude-([a-z]+)-(\d+)(?:[-.](\d{1,2}))?(?:-|$)", base):
        tier = _CLAUDE_TIERS.index(m.group(1)) if m.group(1) in _CLAUDE_TIERS else len(_CLAUDE_TIERS)
        return (*lead, 10, _version(m.group(2), m.group(3) or "0"), (tier,), base)
    if m := re.match(r"claude-(\d+)(?:-(\d))?-([a-z]+)", base):
        return (*lead, 10, _version(m.group(1), m.group(2) or "0"), (len(_CLAUDE_TIERS),), base)
    if m := re.match(r"gemini-(\d+)(?:\.(\d+))?", base):
        return (*lead, 20, _version(m.group(1), m.group(2) or "0"), base)
    if m := re.match(r"grok-(\d+)(?:\.(\d+))?", base):
        # grok-4.20 came before grok-4.3: the minor part is a decimal fraction.
        return (*lead, 30, _version(m.group(1), f"0.{m.group(2)}" if m.group(2) else "0"), base)
    if m := re.search(r"(\d+)(?:\.(\d+))?", base):
        return (*lead, 90, _version(m.group(1), m.group(2) or "0"), base)
    return (*lead, 90, (), base)


def rank_models(kind: str, configured: str, live: list[str], today=None) -> list[str]:
    """Configured model first (even when hidden or shut down), favourites, the rest by family,
    deprecated at the end; shut-down models left out. Bundled catalog when the live list is empty."""
    configured = str(configured or "").strip()
    pool = list(live) if live else api_model_choices(kind)
    ok: list[str] = []
    late: list[str] = []
    for raw in pool:
        name = str(raw or "").strip()
        if not name or name == configured or name in ok or name in late or hidden(kind, name):
            continue
        state = lifecycle_status(name, today)
        if state == RETIRED:
            continue
        (late if state == DEPRECATED else ok).append(name)
    picks = [p for p in api_model_picks(kind) if p in ok]
    rest = [name for name in ok if name not in picks]
    if kind not in _KEEP_ORDER:
        rest.sort(key=family_key)
        late.sort(key=family_key)
    return [*([configured] if configured else []), *picks, *rest, *late]


_EFFORTS = f"{DOMAIN}_model_efforts"


def _note_efforts(hass: HomeAssistant, kind: str, rows: Any) -> None:
    """Effort levels a Runtime engine reported per model (Runtime 1.6.8b2+: "efforts" on each row).

    The Codex row marked "default" also counts for an empty model (Codex's own default).
    """
    if not isinstance(rows, list):
        return
    book: dict = hass.data.setdefault(_EFFORTS, {})
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("efforts"), list):
            continue
        ident = str(row.get("id") or "").strip()
        levels = [str(item or "").strip().lower() for item in row["efforts"] if str(item or "").strip()]
        if ident:
            book[(kind, ident)] = levels
        if row.get("default"):
            book[(kind, "")] = levels


def live_efforts(hass: HomeAssistant, kind: str, model: str) -> list[str] | None:
    """What the engine itself said about a model's effort levels; None when it said nothing."""
    found = (hass.data.get(_EFFORTS) or {}).get((kind, str(model or "").strip()))
    return list(found) if found is not None else None


def _natural(name: str) -> list:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


def _tag(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def _ids(rows: Any) -> list[str]:
    out: list[str] = []
    for row in rows if isinstance(rows, list) else []:
        ident = str((row.get("id") if isinstance(row, dict) else row) or "").strip()
        if ident.startswith("models/"):
            ident = ident[len("models/") :]
        if ident and not _NOT_CHAT.search(ident) and ident not in out:
            out.append(ident)
    return out


async def _get_json(hass: HomeAssistant, url: str, headers: dict[str, str]) -> Any:
    try:
        async with async_get_clientsession(hass).get(
            url, headers=headers, timeout=ClientTimeout(total=6)
        ) as resp:
            if resp.status != 200:
                return None
            return await resp.json(content_type=None)
    except (ClientError, TimeoutError, OSError, ValueError):
        _LOGGER.debug("model list from %s failed", url.split("?")[0], exc_info=True)
        return None


async def _cached(hass: HomeAssistant, tag: str, fetch) -> list[str]:
    cache: dict = hass.data.setdefault(_CACHE, {})
    hit = cache.get(tag)
    if hit and hit[0] > time.monotonic():
        return list(hit[1])
    found = await fetch()
    cache[tag] = (time.monotonic() + (_TTL if found else _MISS_TTL), found)
    return list(found)


async def async_provider_models(hass: HomeAssistant, provider: str, api_key: str = "", api_base: str = "") -> list[str]:
    """GET {base}/models. OpenRouter and Ollama answer without a key; Azure lists deployments elsewhere."""
    if provider in {MODE_CURSOR, API_AZURE}:
        return []
    base = (str(api_base or "").strip() or default_api_base(provider)).rstrip("/")
    key = str(api_key or "").strip()
    if not base:
        return []
    if provider == API_ANTHROPIC:
        if not key:
            return []
        url = f"{base}/models?limit=1000"
        headers = {"x-api-key": key, "anthropic-version": _ANTHROPIC_VERSION}
    else:
        url = f"{base}/models"
        headers = {"Authorization": f"Bearer {key}"} if key else {}

    async def fetch() -> list[str]:
        body = await _get_json(hass, url, headers)
        rows = body.get("data") if isinstance(body, dict) else body
        # OpenAI lists `shutdown_date` on models that are going away.
        note_live_dates(rows)
        return sorted(_ids(rows), key=_natural, reverse=True)

    return await _cached(hass, _tag(provider, base, key), fetch)


def forget_provider_models(hass: HomeAssistant, provider: str, api_key: str = "", api_base: str = "") -> None:
    """Drop the cached list, for example right after a model was pulled in Ollama."""
    base = (str(api_base or "").strip() or default_api_base(provider)).rstrip("/")
    (hass.data.get(_CACHE) or {}).pop(_tag(provider, base, str(api_key or "").strip()), None)


async def async_cursor_models(hass: HomeAssistant, api_key: str = "") -> list[str]:
    """The Cursor SDK's own list, through the Runtime (GET /api/models)."""
    data = hass.data.get(DOMAIN) or {}
    base = str(data.get("runtime_url") or "").rstrip("/")
    if not base:
        return []
    headers = {"Accept": "application/json"}
    token = str(data.get("runtime_token") or "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    key = str(api_key or "").strip()
    if key:
        headers["X-Cursor-Api-Key"] = key

    async def fetch() -> list[str]:
        rows = await _get_json(hass, f"{base}/api/models", headers)
        _note_efforts(hass, MODE_CURSOR, rows)
        return _ids(rows)

    return await _cached(hass, _tag(MODE_CURSOR, base, key), fetch)


async def async_codex_models(hass: HomeAssistant, api_key: str = "") -> list[str]:
    """What the Runtime's Codex account (or the agent's OpenAI key) may use (GET /api/models/codex)."""
    data = hass.data.get(DOMAIN) or {}
    base = str(data.get("runtime_url") or "").rstrip("/")
    if not base:
        return []
    headers = {"Accept": "application/json"}
    token = str(data.get("runtime_token") or "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    key = str(api_key or "").strip()
    if key:
        headers["X-OpenAI-Api-Key"] = key

    async def fetch() -> list[str]:
        rows = await _get_json(hass, f"{base}/api/models/codex", headers)
        _note_efforts(hass, MODE_CODEX, rows)
        return _ids(rows)

    return await _cached(hass, _tag(MODE_CODEX, base, key), fetch)


def merge_models(kind: str, configured: str, live: list[str]) -> list[str]:
    """Kept for callers: the ranked list (rank_models)."""
    return rank_models(kind, configured, live)


def own_models(configured: str, models) -> list[str]:
    """A typed or pasted list replaces the server's; the configured model stays first."""
    out: list[str] = []
    for name in (configured, *models):
        name = str(name or "").strip()
        if name and name not in out:
            out.append(name)
    return out


async def async_agent_models(hass: HomeAssistant, agent) -> list[str]:
    """Everything the chat model switcher offers for one agent."""
    if agent.models:
        return own_models(agent.model, agent.models)
    if agent.mode == MODE_CURSOR:
        live = await async_cursor_models(hass, agent.cursor_api_key)
        return merge_models(MODE_CURSOR, agent.model or default_api_model(MODE_CURSOR), live)
    if agent.mode == MODE_CLAUDE:
        return rank_models(MODE_CLAUDE, agent.model or default_api_model(MODE_CLAUDE), [])
    if agent.mode == MODE_CODEX:
        # Codex offers what the signed-in account may use; an empty model is Codex's own default.
        live = await async_codex_models(hass, agent.codex_api_key)
        if not live:
            return [agent.model] if agent.model else []
        return rank_models(MODE_CODEX, agent.model, live)
    if agent.provider == API_AZURE:
        return [agent.model] if agent.model else []
    live = await async_provider_models(hass, agent.provider, agent.api_key, agent.api_base)
    return merge_models(agent.provider, agent.model or default_api_model(agent.provider), live)

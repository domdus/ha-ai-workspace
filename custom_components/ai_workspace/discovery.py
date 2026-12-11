from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import time
from dataclasses import replace

from aiohttp import ClientError, ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    ADDON_PORT,
    ADDON_SLUG,
    COMPOSE_RUNTIME_URLS,
    CONF_RUNTIME_TOKEN,
    CONF_RUNTIME_URL,
    DOMAIN,
    HOST_RUNTIME_URL,
    VERSION,
)

MISSING_RUNTIME = "Start the AI Workspace Runtime and set its URL on the agent."
BAD_TOKEN = (
    "The AI Workspace Runtime refused the token. Set the same Runtime token on the Runtime "
    "and on AI Workspace (Configure)."
)
PAIRING = "Pairing with the AI Workspace Runtime app. Try again in a minute."
CLAUDE_RUNTIME_OLD = (
    "Update the AI Workspace Runtime to 1.6.0 or newer to use Claude SDK agents in the sidecar."
)
CODEX_RUNTIME_OLD = (
    "Update the AI Workspace Runtime to 1.6.0 or newer to use OpenAI Codex agents in the sidecar."
)
_RUNTIME_KINDS = frozenset({"cursor", "claude", "codex"})
OUTDATED_RUNTIME = (
    "The AI Workspace Runtime is {have}; AI Workspace {integration} needs Runtime {want} or newer. "
    "Update the Runtime (App or Docker image)."
)
OUTDATED_RUNTIME_KEY = "outdated_runtime"
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:b(\d+))?")


def _version_key(text: str) -> tuple[int, int, int, int] | None:
    found = _VERSION.search(str(text or ""))
    if not found:
        return None
    major, minor, patch, beta = found.groups()
    # A final release sorts after its betas.
    return int(major), int(minor), int(patch), int(beta) if beta else 1_000_000


# The Runtime has its own version (ai_workspace/config.yaml); it is bumped only when the Runtime
# image changes, so "integration 1.6.4b18 + Runtime 1.6.4b17" is normal. MIN_RUNTIME is the
# oldest Runtime this integration works with: raise it, in the same release, to the Runtime
# version that brings a feature the integration needs. Older Runtimes get the update notice;
# any Runtime at or above it is fine, whatever the integration version (see AGENTS.md).
MIN_RUNTIME = "1.6.3"


def runtime_ok(runtime_version: str, min_runtime: str = MIN_RUNTIME) -> bool:
    """True when the Runtime is known and at least min_runtime. Never compared to VERSION."""
    have = _version_key(runtime_version)
    if have is None:
        return False
    floor = _version_key(min_runtime)
    return floor is None or have >= floor


def runtime_notice(
    runtime_version: str, min_runtime: str = MIN_RUNTIME, integration_version: str = VERSION
) -> tuple[str, dict[str, str]] | None:
    """Update notice when the Runtime is older than min_runtime (or reports no version)."""
    if runtime_ok(runtime_version, min_runtime):
        return None
    have_label = str(runtime_version or "").strip()
    return (
        OUTDATED_RUNTIME_KEY,
        {"have": have_label, "want": str(min_runtime), "integration": str(integration_version)},
    )


def version_info(bucket: dict | None) -> dict[str, object]:
    """Both versions side by side, for the health endpoint and diagnostics."""
    runtime_version = str((bucket or {}).get("runtime_version") or "")
    return {
        "integration_version": VERSION,
        "runtime_version": runtime_version,
        "min_runtime": MIN_RUNTIME,
        "runtime_ok": runtime_ok(runtime_version),
    }


_LOGGER = logging.getLogger(__name__)
_HASS_URL_OPTION = "hass_url"
# Old App options. The integration sends both settings with every chat, so the App no longer
# has fields for them; leftovers are removed so the Supervisor accepts the options.
_RETIRED_OPTIONS = ("shorten_mcp_results", "change_history")
_PROBE_COOLDOWN = 30.0
_PAIR_WAIT = 90.0
_PAIRING = "ai_workspace_pairing"
_PAIRED_AT = "ai_workspace_paired_at"
# A pairing restarts the App; when it keeps failing, do not restart it every probe.
_PAIR_AGAIN_AFTER = 600.0


def _slug_matches(slug: str) -> bool:
    name = slug.replace("-", "_")
    return name == ADDON_SLUG or name.endswith(f"_{ADDON_SLUG}")


def _hassio_addon(hass: HomeAssistant) -> tuple[str, str] | None:
    """Slug and URL of the running Runtime app."""
    from .mcp_resolve import supervisor_apps

    addons = supervisor_apps(hass)
    for slug, info in addons.items():
        if not info or not _slug_matches(str(slug)):
            continue
        state = str(info.get("state") or "").lower()
        if state not in {"started", "running"}:
            _LOGGER.debug("AI Workspace add-on %s is %s", slug, state)
            continue
        hostname = info.get("hostname") or str(slug).replace("_", "-")
        return str(slug), f"http://{hostname}:{ADDON_PORT}"
    return None


def hassio_runtime_url(hass: HomeAssistant) -> str | None:
    found = _hassio_addon(hass)
    return found[1] if found else None


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


async def async_probe_runtime(hass: HomeAssistant, base: str) -> bool:
    return await async_runtime_health(hass, base) is not None


async def async_runtime_health(hass: HomeAssistant, base: str) -> dict | None:
    session = async_get_clientsession(hass)
    try:
        resp = await session.get(f"{base.rstrip('/')}/api/health", timeout=ClientTimeout(total=3))
    except (ClientError, TimeoutError, OSError):
        return None
    try:
        if resp.status != 200:
            return None
        body = await resp.json(content_type=None)
    except (ClientError, ValueError):
        return None
    finally:
        resp.release()
    return body if isinstance(body, dict) else {}


async def async_token_accepted(hass: HomeAssistant, base: str, token: str) -> bool:
    session = async_get_clientsession(hass)
    try:
        resp = await session.get(
            f"{base.rstrip('/')}/api/providers",
            headers=_auth(token),
            timeout=ClientTimeout(total=5),
        )
    except (ClientError, TimeoutError, OSError):
        return False
    status = resp.status
    resp.release()
    return status != 401


def _same_runtime_url(left: str, right: str) -> bool:
    return str(left or "").strip().rstrip("/") == str(right or "").strip().rstrip("/")


async def async_detect_runtime_url(hass: HomeAssistant) -> str:
    """Return a Runtime URL only when /api/health answered. No compose-name guesses."""
    found = hassio_runtime_url(hass)
    for candidate in (found, HOST_RUNTIME_URL, *COMPOSE_RUNTIME_URLS):
        if not candidate:
            continue
        if os.environ.get("SUPERVISOR_TOKEN") and candidate in COMPOSE_RUNTIME_URLS:
            continue
        if await async_probe_runtime(hass, candidate):
            _LOGGER.info("AI Workspace runtime using %s", candidate)
            return candidate.rstrip("/")
    return ""


async def async_resolve_runtime_url(hass: HomeAssistant, configured: str) -> str:
    configured = str(configured or "").strip().rstrip("/")
    if configured and await async_probe_runtime(hass, configured):
        return configured
    detected = await async_detect_runtime_url(hass)
    if detected:
        return detected
    if configured:
        _LOGGER.warning("AI Workspace runtime at %s did not answer", configured)
        return configured
    return hassio_runtime_url(hass) or ""


def runtime_form_placeholders(*, live: bool, auto: bool, language: str = "") -> dict[str, str]:
    from .local_text import RUNTIME_FORM, pick

    found, detected, hint, mark = pick(RUNTIME_FORM, language)
    note = found if live else detected if auto else hint
    return {
        "runtime_url_mark": mark if auto and live else "",
        "runtime_url_note": note,
    }


async def async_runtime_form_url(hass: HomeAssistant, saved: str) -> tuple[str, bool, bool]:
    """URL to show on the Cursor form: fill from detection only when health answers."""
    saved = str(saved or "").strip().rstrip("/")
    detected = await async_detect_runtime_url(hass)
    saved_live = bool(saved) and await async_probe_runtime(hass, saved)
    if saved_live:
        return saved, True, bool(detected) and _same_runtime_url(saved, detected)
    if detected:
        return detected, True, True
    return saved, False, False


def _entry_value(entry, key: str) -> str:
    if entry is None:
        return ""
    blob = {**getattr(entry, "data", {}), **getattr(entry, "options", {})}
    return str(blob.get(key) or "").strip()


async def _async_addon_token(hass: HomeAssistant, slug: str) -> str:
    from homeassistant.components.hassio import AddonError, AddonManager

    try:
        info = await AddonManager(hass, _LOGGER, "AI Workspace Runtime", slug).async_get_addon_info()
    except AddonError:
        return ""
    return str((info.options or {}).get(CONF_RUNTIME_TOKEN) or "").strip()


def _sync_runtime_options(hass: HomeAssistant, opts: dict) -> bool:
    wanted_url = _runtime_hass_url(hass)
    changed = False
    if str(opts.get(_HASS_URL_OPTION) or "").rstrip("/") != wanted_url:
        opts[_HASS_URL_OPTION] = wanted_url
        changed = True
    for key in _RETIRED_OPTIONS:
        if key in opts:
            del opts[key]
            changed = True
    return changed


def _on_supervisor(hass: HomeAssistant) -> bool:
    try:
        from homeassistant.components.hassio import is_hassio

        return bool(is_hassio(hass))
    except Exception:
        return hass.data.get("hassio") is not None


def _runtime_hass_url(hass: HomeAssistant) -> str:
    # The Runtime add-on is not on the host network. 127.0.0.1 inside that
    # container is the add-on, not Core, so Change History callbacks never land.
    if _on_supervisor(hass):
        api = getattr(hass.config, "api", None)
        port = int(getattr(api, "port", None) or 8123)
        return f"http://homeassistant:{port}"
    try:
        from homeassistant.helpers.network import NoURLAvailableError, get_url

        return str(
            get_url(hass, allow_internal=True, allow_external=False, allow_ip=True, prefer_external=False)
        ).rstrip("/")
    except (ImportError, NoURLAvailableError):
        pass
    api = getattr(hass.config, "api", None)
    port = int(getattr(api, "port", None) or 8123)
    tls = bool(getattr(api, "use_ssl", False))
    scheme = "https" if tls else "http"
    return f"{scheme}://127.0.0.1:{port}"


async def _async_pair_addon(hass: HomeAssistant, slug: str, base: str, wanted: str = "") -> str:
    """Give the Runtime app a token through the Supervisor, the way Z-Wave JS sets its keys.

    `wanted` is the token saved on AI Workspace. When the App lost its options (reinstalled,
    reset to defaults) it gets that token back, so the saved one keeps working.
    """
    from homeassistant.components.hassio import AddonError, AddonManager

    manager = AddonManager(hass, _LOGGER, "AI Workspace Runtime", slug)
    try:
        info = await manager.async_get_addon_info()
        token = str((info.options or {}).get(CONF_RUNTIME_TOKEN) or "").strip()
        if token and await async_token_accepted(hass, base, token):
            opts = dict(info.options or {})
            if _sync_runtime_options(hass, opts):
                try:
                    await manager.async_set_addon_options(opts)
                except AddonError:
                    pass
            return token
        if not token:
            token = wanted or secrets.token_urlsafe(32)
            opts = {
                **(info.options or {}),
                CONF_RUNTIME_TOKEN: token,
            }
            _sync_runtime_options(hass, opts)
            await manager.async_set_addon_options(opts)
        _LOGGER.info("Restarting the AI Workspace Runtime app so it picks up its token")
        await manager.async_restart_addon()
    except AddonError as exc:
        _LOGGER.warning("Could not pair with the AI Workspace Runtime app: %s", exc)
        return ""
    deadline = time.monotonic() + _PAIR_WAIT
    while time.monotonic() < deadline:
        await asyncio.sleep(3)
        if await async_token_accepted(hass, base, token):
            return token
    _LOGGER.warning("The AI Workspace Runtime app did not come back with its token")
    return token


def apply_runtime_to_providers(
    bucket: dict,
    runtime_url: str,
    reason: str | None = None,
    notice: tuple[str, dict[str, str]] | None = None,
    *,
    claude_reason: str | None = None,
    codex_reason: str | None = None,
) -> None:
    bucket["runtime_url"] = runtime_url
    if not runtime_url and reason is None:
        reason = MISSING_RUNTIME
    notice_key = notice[0] if notice else None
    notice_params = notice[1] if notice else None
    for item in (bucket.get("providers") or {}).values():
        kind = getattr(item, "kind", "")
        if kind not in _RUNTIME_KINDS:
            continue
        info = item.info
        if kind == "claude" and claude_reason:
            available = False
            item_reason = claude_reason
        elif kind == "codex" and codex_reason:
            available = False
            item_reason = codex_reason
        else:
            available = reason is None
            item_reason = reason
        if (
            bool(info.available) == available
            and info.reason == item_reason
            and info.notice_key == notice_key
            and info.notice_params == notice_params
        ):
            continue
        item.info = replace(
            info,
            available=available,
            reason=item_reason,
            notice=None,
            notice_key=notice_key,
            notice_params=notice_params,
        )


def _needs_runtime(bucket: dict) -> bool:
    return any(getattr(item, "kind", "") in _RUNTIME_KINDS for item in (bucket.get("providers") or {}).values())


async def async_bind_runtime(hass: HomeAssistant, bucket: dict | None = None, *, force: bool = False) -> str:
    """Find the Runtime, make sure it accepts our token, and mark Cursor agents."""
    data = bucket if bucket is not None else hass.data.get(DOMAIN)
    if not data:
        return ""
    now = time.monotonic()
    previous = str(data.get("runtime_url") or "")
    if not force and previous and now - float(data.get("runtime_checked") or 0) < _PROBE_COOLDOWN:
        return previous
    data["runtime_checked"] = now
    entry = data.get("entry")
    url = await async_resolve_runtime_url(hass, _entry_value(entry, CONF_RUNTIME_URL))
    if not url:
        apply_runtime_to_providers(data, "")
        return ""
    health = await async_runtime_health(hass, url)
    if health is None:
        apply_runtime_to_providers(data, url, MISSING_RUNTIME)
        return url
    token = _entry_value(entry, CONF_RUNTIME_TOKEN) or str(data.get("runtime_token") or "")
    reason: str | None = None
    if health.get("token_required") or token:
        accepted = bool(token) and await async_token_accepted(hass, url, token)
        addon = _hassio_addon(hass)
        # Our own App is healed even when a token is saved on AI Workspace: a reinstalled or
        # reset App comes back with no token and would otherwise refuse every chat for good.
        own_addon = bool(addon) and addon[1] == url
        saved = _entry_value(entry, CONF_RUNTIME_TOKEN)
        if not accepted and own_addon:
            stored = await _async_addon_token(hass, addon[0])
            if stored and await async_token_accepted(hass, url, stored):
                token, accepted = stored, True
                if saved and saved != stored:
                    _LOGGER.info("The token saved on AI Workspace is outdated; using the Runtime app's token")
        if not accepted:
            if own_addon:
                reason = PAIRING
                # The flag lives outside the entry's bucket: a reload during pairing (for
                # example the HA-MCP check saving a new address) must not pair again and
                # restart the App a second time.
                last = float(hass.data.get(_PAIRED_AT) or 0)
                recent = bool(last) and now - last < _PAIR_AGAIN_AFTER
                if recent and not hass.data.get(_PAIRING):
                    # The last pairing did not take; say what to fix instead of "try again".
                    reason = BAD_TOKEN
                elif not hass.data.get(_PAIRING) and _needs_runtime(data):
                    hass.data[_PAIRING] = True
                    hass.data[_PAIRED_AT] = now
                    _LOGGER.warning("The AI Workspace Runtime app refused our token; pairing it again")
                    hass.async_create_background_task(
                        _async_finish_pairing(hass, data, addon[0], url, saved), "ai_workspace_pair_runtime"
                    )
            else:
                reason = BAD_TOKEN
    data["runtime_token"] = token
    data["runtime_version"] = str(health.get("version") or "")
    claude_reason = (
        CLAUDE_RUNTIME_OLD
        if "claude" not in health
        and any(getattr(item, "kind", "") == "claude" for item in (data.get("providers") or {}).values())
        else None
    )
    codex_reason = (
        CODEX_RUNTIME_OLD
        if "codex" not in health
        and any(getattr(item, "kind", "") == "codex" for item in (data.get("providers") or {}).values())
        else None
    )
    plan_quota = health.get("plan_quota")
    if isinstance(plan_quota, dict) and plan_quota:
        from .plan_quota_store import async_merge_runtime_plan_quota

        try:
            await async_merge_runtime_plan_quota(hass, plan_quota)
        except Exception:  # noqa: BLE001 - plan quota is extra; binding the Runtime must not fail on it.
            _LOGGER.warning("Could not store the Runtime's plan quota", exc_info=True)
    notice = runtime_notice(data["runtime_version"])
    if notice and data.get("runtime_notice") != notice:
        _LOGGER.warning(
            OUTDATED_RUNTIME.format(
                have=notice[1].get("have") or "older than 1.4.3",
                want=notice[1]["want"],
                integration=notice[1]["integration"],
            )
        )
    data["runtime_notice"] = notice
    apply_runtime_to_providers(data, url, reason, notice, claude_reason=claude_reason, codex_reason=codex_reason)
    if reason is None and claude_reason is None:
        _start_claude_signin_check(hass, data, url, token)
    if url != previous:
        _LOGGER.info("AI Workspace Runtime at %s", url)
    return url


def _start_claude_signin_check(hass: HomeAssistant, data: dict, url: str, token: str) -> None:
    """Repair notice before the Runtime's Claude sign-in runs out (signin_reminder), in the background."""
    if not any(getattr(item, "kind", "") == "claude" for item in (data.get("providers") or {}).values()):
        return
    from .signin_reminder import async_check_claude_signin

    try:
        hass.async_create_background_task(
            async_check_claude_signin(hass, data, url, token), "ai_workspace_claude_signin_check"
        )
    except Exception:  # noqa: BLE001 - a reminder must never break binding the Runtime.
        _LOGGER.debug("Claude sign-in check not started", exc_info=True)


async def _async_finish_pairing(hass: HomeAssistant, data: dict, slug: str, url: str, wanted: str = "") -> None:
    try:
        token = await _async_pair_addon(hass, slug, url, wanted)
    finally:
        hass.data[_PAIRING] = False
    if token:
        data["runtime_token"] = token
    ok = bool(token) and await async_token_accepted(hass, url, token)
    apply_runtime_to_providers(data, url, None if ok else BAD_TOKEN, data.get("runtime_notice"))


async def async_retry_runtime(hass: HomeAssistant, bucket: dict) -> None:
    """Keep probing after startup so a late Docker runtime still clears the Cursor banner."""
    for delay in (2, 5, 10, 20):
        if not _needs_runtime(bucket):
            return
        if str(bucket.get("runtime_url") or "") and all(
            item.info.available
            for item in (bucket.get("providers") or {}).values()
            if getattr(item, "kind", "") in _RUNTIME_KINDS
        ):
            return
        await asyncio.sleep(delay)
        if hass.data.get(DOMAIN) is not bucket:
            return
        await async_bind_runtime(hass, bucket, force=True)

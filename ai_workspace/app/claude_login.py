"""Sign in with Claude: the unmodified Claude Code CLI owns the whole sign-in.

Anthropic's rules for Claude plans (https://code.claude.com/docs/en/legal-and-compliance, section
"Authentication and credential use") do not let third-party code collect, store or pass on Claude.ai
credentials. So this module only *drives* Anthropic's own flow and never touches a credential:

* Sign in: ``claude auth login --claudeai`` runs in a pseudo-terminal with ``CLAUDE_CONFIG_DIR`` set to
  the Runtime's persistent Claude config folder (``DATA_DIR/claude-config``, the same folder the Agent
  SDK's Claude Code uses for chats). The CLI cannot open a browser in the container, so it prints a
  link to Anthropic and waits for the code Anthropic's page shows after sign-in. We relay the link
  (the agent form shows it) and type the code the user pastes into the CLI's prompt. The CLI then
  stores and refreshes its own login in that folder. Nothing here reads, parses, copies or keeps a
  token: success is the CLI's exit code plus ``claude auth status``.
* Status: ``claude auth status --json``; only non-secret fields are kept (signed in, method, e-mail,
  organisation, plan, when the login ends).
* Sign out: ``claude auth logout``.

Two ways in: the agent form in Home Assistant (through /api/auth/claude/login, see app.auth), or
``docker exec -it ai-workspace-runtime python -m app.claude_login``, which simply runs the CLI's own
interactive sign-in in your terminal.

Old setups (up to 1.6.6b1) kept a Plan token from ``claude setup-token`` in ``DATA_DIR/auth``. It still
works until the first sign-in through the CLI (see ``legacy_token``), which then deletes it.
"""

from __future__ import annotations

import asyncio
import fcntl
import importlib.util
import json
import logging
import os
import pty
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

LINK_SECONDS = 45
# After the code: Anthropic's token exchange plus the CLI's profile lookup.
FINISH_SECONDS = 60
# Pause between the pasted code and Enter (see finish).
_ENTER_DELAY = 0.3
# A sign-in that nobody finishes is dropped after this long.
LOGIN_TTL_SECONDS = 15 * 60
# Codes that are not even shaped like one; after this many the sign-in is dropped.
MAX_BAD_CODES = 5
PENDING = frozenset({"starting", "awaiting_code", "verifying"})
_MAX_CODE = 512
STATUS_SECONDS = 20
# `claude auth status` is cheap (~0.3 s) but runs a process: reuse its answer for a while.
STATUS_TTL = 300.0

LOGIN_ARGS = ("auth", "login", "--claudeai")
STATUS_ARGS = ("auth", "status", "--json")
LOGOUT_ARGS = ("auth", "logout")

# Only links to Anthropic's own sign-in pages are relayed.
ANTHROPIC_HOSTS = ("claude.com", "claude.ai", "anthropic.com")

_ANSI = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b[=>]")
_LINK = re.compile(r"https://\S*/oauth/authorize\?\S+")
_PROMPT = re.compile(r"Paste\s*code", re.I)
_REJECTED = re.compile(
    r"OAuth\s*error|wasn't\s*accepted|was\s*not\s*accepted|invalid\s*code|Login\s*failed", re.I
)
_CODE = re.compile(r"^[A-Za-z0-9_\-#.~]+$")

# Fields of `claude auth status --json` that may leave the Runtime. Nothing else is kept.
_STATUS_FIELDS = {
    "loggedIn": "logged_in",
    "authMethod": "method",
    "email": "email",
    "orgName": "org",
    "subscriptionType": "plan",
    "loginExpiresAt": "expires_at",
}

# Written after the first CLI sign-in: an old token is never used again, even after a sign-out.
RETIRED_MARKER = "claude-legacy-token-retired"
# Written by Runtimes up to 1.6.6b1 once the old App option token was moved into the token file.
OPTION_MOVED_MARKER = "claude-options-token-moved"


class LoginError(Exception):
    """`key` is what the agent form shows: cli_missing, no_link, code_rejected, bad_code, too_many_attempts,
    busy, timeout, expired, login_failed."""

    def __init__(self, key: str, detail: str = "") -> None:
        super().__init__(detail or key)
        self.key = key


def cli_path() -> str:
    """The Claude Code CLI that ships inside claude-agent-sdk, or one on PATH."""
    spec = importlib.util.find_spec("claude_agent_sdk")
    if spec and spec.origin:
        bundled = Path(spec.origin).parent / "_bundled" / "claude"
        if bundled.is_file() and os.access(bundled, os.X_OK):
            return str(bundled)
    return shutil.which("claude") or ""


def plain_text(raw: bytes) -> str:
    """Terminal output without colours and cursor moves (a cursor move counts as a space)."""
    return _ANSI.sub(b" ", raw).decode("utf-8", "replace").replace("\r", "")


def is_anthropic_link(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host == item or host.endswith("." + item) for item in ANTHROPIC_HOSTS)


def find_link(text: str) -> str:
    """The sign-in link the CLI prints, only when it points to Anthropic."""
    for match in _LINK.finditer(text):
        if is_anthropic_link(match.group(0)):
            return match.group(0)
    return ""


def clean_code(code: str) -> str:
    """The code from Anthropic's page, or an error: never anything that types more into the terminal."""
    value = str(code or "").strip()
    if not value or len(value) > _MAX_CODE or not _CODE.match(value):
        raise LoginError("bad_code")
    return value


def config_dir(settings) -> Path:
    """CLAUDE_CONFIG_DIR of every Claude Code the Runtime starts: chats, sign-in, status, sign-out."""
    return settings.claude_config_dir


def cli_env(config: Path) -> dict[str, str]:
    """The CLI's environment: its config folder, never any credential from the Runtime's environment.

    ANTHROPIC_API_KEY, CLAUDE_CODE_OAUTH_TOKEN, ANTHROPIC_AUTH_TOKEN, CURSOR_API_KEY, RUNTIME_TOKEN,
    GIT_TOKEN and the like stay out, so status and sign-in see only the CLI's own stored login.
    """
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy"):
        if key in os.environ:
            env[key] = os.environ[key]
    env.setdefault("HOME", str(config))
    env.update(
        {
            "CLAUDE_CONFIG_DIR": str(config),
            "TERM": "xterm-256color",
            "BROWSER": "none",
            "DISABLE_AUTOUPDATER": "1",
        }
    )
    return env


# ---- status and sign-out: only the CLI's own, non-secret answers --------------------------------


def _iso(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        from datetime import datetime, timezone

        seconds = value / 1000 if value > 10_000_000_000 else value
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=0).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    return str(value)[:40]


def parse_status(raw: str) -> dict[str, Any]:
    """`claude auth status --json` → only the whitelisted, non-secret fields."""
    try:
        body = json.loads(raw or "{}")
    except ValueError:
        return {"logged_in": False, "method": "unknown"}
    if not isinstance(body, dict):
        return {"logged_in": False, "method": "unknown"}
    out: dict[str, Any] = {}
    for key, name in _STATUS_FIELDS.items():
        value = body.get(key)
        if name == "logged_in":
            out[name] = bool(value)
        elif name == "expires_at":
            out[name] = _iso(value)
        elif value not in (None, ""):
            out[name] = str(value)[:200]
    out.setdefault("method", "none")
    return out


def status_kind(status: dict[str, Any] | None) -> str | None:
    """plan (a Claude subscription) | api (a Console login) | None (not signed in)."""
    if not status or not status.get("logged_in"):
        return None
    return "plan" if status.get("method") == "claude.ai" else "api"


def _run_cli(cli: str, config: Path, args: tuple[str, ...], seconds: float) -> subprocess.CompletedProcess:
    config.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [cli, *args],
        env=cli_env(config),
        cwd=str(config),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=seconds,
        check=False,
    )


def read_status(cli: str, config: Path) -> dict[str, Any] | None:
    """The CLI's own sign-in state, or None when the CLI could not answer."""
    if not cli:
        return None
    try:
        done = _run_cli(cli, config, STATUS_ARGS, STATUS_SECONDS)
    except (OSError, subprocess.SubprocessError):
        logger.debug("claude auth status did not run", exc_info=True)
        return None
    return parse_status(done.stdout)


def cli_logout(cli: str, config: Path) -> bool:
    if not cli:
        return False
    try:
        done = _run_cli(cli, config, LOGOUT_ARGS, STATUS_SECONDS)
    except (OSError, subprocess.SubprocessError):
        logger.warning("claude auth logout did not run")
        return False
    return done.returncode == 0


class StatusCache:
    """`claude auth status` per config folder, reused for STATUS_TTL; refreshed in the background.

    Chats and /api/health ask often; only the first question ever waits for the CLI.
    """

    def __init__(self, cli_finder=None, reader=None) -> None:
        self._cli_finder = cli_finder or cli_path
        self._reader = reader or read_status
        self._lock = threading.Lock()
        self._value: dict[str, Any] | None = None
        self._at = 0.0
        self._key = ""
        self._refreshing = False

    def invalidate(self) -> None:
        with self._lock:
            self._at = 0.0
            self._value = None

    def _read(self, config: Path) -> dict[str, Any] | None:
        value = self._reader(self._cli_finder(), config)
        with self._lock:
            self._value, self._at, self._key = value, time.monotonic(), str(config)
            self._refreshing = False
        return value

    def get(self, config: Path, *, fresh: bool = False) -> dict[str, Any] | None:
        with self._lock:
            known = self._at and self._key == str(config)
            stale = not known or time.monotonic() - self._at > STATUS_TTL
            value = self._value
            start_bg = known and stale and not fresh and not self._refreshing
            if start_bg:
                self._refreshing = True
        if not known or fresh:
            return self._read(config)
        if start_bg:
            threading.Thread(target=self._read, args=(config,), name="claude-status", daemon=True).start()
        return value


STATUS = StatusCache()


def cli_status(settings, *, fresh: bool = False) -> dict[str, Any] | None:
    """Non-secret sign-in state of the Runtime's Claude Code (cached)."""
    return STATUS.get(config_dir(settings), fresh=fresh)


def cli_signed_in(settings) -> bool:
    return bool((cli_status(settings) or {}).get("logged_in"))


# ---- the old Plan token (up to 1.6.6b1): still used until the first CLI sign-in ---------------


_OLD_TOKEN = re.compile(r"sk-ant-oat\d*-[A-Za-z0-9_-]{20,}")


def legacy_retired(settings) -> bool:
    return (settings.data_dir / "auth" / RETIRED_MARKER).exists()


def legacy_token(settings) -> str:
    """The Plan token an older Runtime saved (or the old App option), until a CLI sign-in retires it.

    Read only so existing setups keep working before the user signs in again. Never written.
    """
    if legacy_retired(settings):
        return ""
    try:
        value = settings.claude_token_path.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if _OLD_TOKEN.fullmatch(value):
        return value
    if (settings.data_dir / "auth" / OPTION_MOVED_MARKER).exists():
        # Up to 1.6.6b1 the option token was moved into the file once; after a sign-out it stays gone.
        return ""
    option = (getattr(settings, "legacy_claude_token", "") or "").strip()
    return option if _OLD_TOKEN.fullmatch(option) else ""


def retire_legacy(settings) -> bool:
    """After a sign-in through the CLI: delete the old token file and never use an old token again."""
    removed = False
    try:
        settings.claude_token_path.unlink()
        removed = True
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("Old Claude token file could not be deleted")
    try:
        marker = settings.data_dir / "auth" / RETIRED_MARKER
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("retired\n", encoding="utf-8")
    except OSError:
        logger.debug("could not write %s", RETIRED_MARKER)
    if removed:
        logger.info("Old Claude Plan token deleted; Claude Code's own sign-in is used from now on")
    return removed


def after_login(settings) -> dict[str, Any] | None:
    """A CLI sign-in finished: read the fresh status; when signed in, retire the old token."""
    STATUS.invalidate()
    status = cli_status(settings, fresh=True)
    if status and status.get("logged_in"):
        retire_legacy(settings)
    return status


# ---- one sign-in through the CLI's prompt --------------------------------------------------------


class ClaudeLogin:
    """One run of `claude auth login --claudeai`.

    status: starting -> awaiting_code -> verifying -> succeeded | failed; or cancelled / expired.
    """

    def __init__(self, cli: str, config: Path) -> None:
        self.id = secrets.token_urlsafe(16)
        self.created = time.monotonic()
        self.link = ""
        self.status = "starting"
        self.error = ""
        self.bad_codes = 0
        self._cli = cli
        self._config = config
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._master: int | None = None
        self._reader: threading.Thread | None = None

    @property
    def expired(self) -> bool:
        return time.monotonic() - self.created > LOGIN_TTL_SECONDS

    @property
    def pending(self) -> bool:
        return self.status in PENDING

    def expires_in(self) -> int:
        return max(0, int(LOGIN_TTL_SECONDS - (time.monotonic() - self.created)))

    def as_dict(self) -> dict:
        """What a UI may see: the sign-in link to Anthropic and the state. Never the code."""
        out: dict = {"id": self.id, "status": self.status, "url": self.link}
        if self.pending:
            out["expires_in"] = self.expires_in()
        if self.error:
            out["error"] = self.error
        return out

    def _text(self, since: int = 0) -> str:
        with self._lock:
            return plain_text(bytes(self._buf[since:]))

    def _read(self) -> None:
        master = self._master
        while master is not None:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                return
            if not chunk:
                return
            with self._lock:
                self._buf.extend(chunk)

    def _spawn(self) -> None:
        self._config.mkdir(parents=True, exist_ok=True)
        master, slave = pty.openpty()
        # Wide enough that the sign-in link is printed on one line.
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 2000, 0, 0))
        self._proc = subprocess.Popen(
            [self._cli, *LOGIN_ARGS],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=cli_env(self._config),
            cwd=str(self._config),
            close_fds=True,
            start_new_session=True,
        )
        os.close(slave)
        self._master = master
        self._reader = threading.Thread(target=self._read, name="claude-login", daemon=True)
        self._reader.start()

    def _ended(self) -> bool:
        return self._proc is None or self._proc.poll() is not None

    async def _wait(self, check, seconds: float, since: int = 0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            found = check(self._text(since))
            if found:
                return found
            if self._ended():
                await asyncio.sleep(0.2)
                return check(self._text(since)) or None
            await asyncio.sleep(0.2)
        return None

    async def start(self) -> str:
        """Start the CLI and return its sign-in link (to Anthropic)."""
        await asyncio.to_thread(self._spawn)
        link = await self._wait(lambda text: find_link(text) if _PROMPT.search(text) else "", LINK_SECONDS)
        if not link:
            self.close()
            raise LoginError("no_link")
        return link

    async def finish(self, code: str) -> None:
        """Type the code into the CLI's prompt and wait for the CLI to end; raises unless it signed in."""
        value = clean_code(code)
        if self._master is None or self._ended():
            raise LoginError("expired")
        with self._lock:
            since = len(self._buf)
        # Code and Enter must arrive apart: in one write the CLI's input takes it as a paste and the
        # Enter stays part of the text, so nothing is submitted and the sign-in times out.
        os.write(self._master, value.encode())
        await asyncio.sleep(_ENTER_DELAY)
        os.write(self._master, b"\r")

        deadline = time.monotonic() + FINISH_SECONDS
        rejected = False
        while time.monotonic() < deadline and not self._ended():
            if _REJECTED.search(self._text(since)):
                rejected = True
                break
            await asyncio.sleep(0.2)
        proc = self._proc
        code_out = proc.poll() if proc is not None else None
        if not rejected and code_out is None:
            self.close()
            raise LoginError("timeout")
        if rejected or _REJECTED.search(self._text(since)):
            self.close()
            raise LoginError("code_rejected")
        self.close()
        if code_out != 0:
            raise LoginError("login_failed")

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning("claude auth login did not stop")
        master, self._master = self._master, None
        if master is not None:
            try:
                os.close(master)
            except OSError:
                pass
        with self._lock:
            # Nothing the CLI printed is kept once it ended.
            self._buf.clear()


class LoginManager:
    """At most one sign-in at a time; a new one replaces the old one.

    The last sign-in stays known after it ended (succeeded, failed, ...) so a UI can still read
    its outcome with get(); its CLI is stopped by then. A pending one is stopped after
    LOGIN_TTL_SECONDS even if nobody asks about it again.
    """

    def __init__(self, config: Path | None = None, cli_finder=None) -> None:
        # Looked up on each use, so a CLI that appears later (or a test) is picked up.
        self._cli_finder = cli_finder or (lambda: cli_path())
        self._config = config or Path(os.environ.get("DATA_DIR", "./data")).resolve() / "claude-config"
        self._current: ClaudeLogin | None = None
        self._timer: asyncio.TimerHandle | None = None

    @property
    def config(self) -> Path:
        return self._config

    def available(self) -> bool:
        return bool(self._cli_finder())

    def cli(self) -> str:
        return self._cli_finder()

    def _end(self, login: ClaudeLogin, status: str, error: str = "") -> None:
        if login.pending:
            login.status = status
            if error:
                login.error = error
        login.close()

    def _drop(self, status: str = "cancelled") -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        login, self._current = self._current, None
        if login is not None:
            self._end(login, status)

    def _expire_if_old(self, login: ClaudeLogin) -> None:
        if login.pending and login.expired:
            self._end(login, "expired")

    def _on_timer(self, login_id: str) -> None:
        self._timer = None
        login = self._current
        if login is not None and login.id == login_id and login.pending:
            logger.info("Claude sign-in expired without a code")
            self._end(login, "expired")

    def current(self) -> ClaudeLogin | None:
        """The sign-in that is still waiting for its code, if any."""
        login = self._current
        if login is None:
            return None
        self._expire_if_old(login)
        return login if login.pending else None

    def get(self, login_id: str) -> ClaudeLogin:
        login = self._current
        if login is None or login.id != str(login_id or ""):
            raise LoginError("expired")
        self._expire_if_old(login)
        return login

    async def start(self) -> ClaudeLogin:
        cli = self._cli_finder()
        if not cli:
            raise LoginError("cli_missing")
        self._drop()
        login = ClaudeLogin(cli, self._config)
        self._current = login
        try:
            login.link = await login.start()
        except BaseException:
            if self._current is login:
                self._current = None
            login.status = "failed"
            login.close()
            raise
        login.status = "awaiting_code"
        try:
            self._timer = asyncio.get_running_loop().call_later(LOGIN_TTL_SECONDS, self._on_timer, login.id)
        except RuntimeError:
            self._timer = None
        return login

    async def finish(self, login_id: str, code: str) -> ClaudeLogin:
        login = self._current
        if login is None or login.id != str(login_id or ""):
            raise LoginError("expired")
        self._expire_if_old(login)
        if login.status == "verifying":
            raise LoginError("busy")
        if login.status != "awaiting_code":
            raise LoginError("expired")
        # A mistyped code keeps the sign-in open for another try, a few times.
        try:
            clean_code(code)
        except LoginError:
            login.bad_codes += 1
            if login.bad_codes >= MAX_BAD_CODES:
                self._end(login, "failed", "too_many_attempts")
                raise LoginError("too_many_attempts") from None
            raise
        login.status = "verifying"
        try:
            await login.finish(code)
        except LoginError as exc:
            self._end(login, "failed", exc.key)
            raise
        except BaseException:
            self._end(login, "failed", "login_failed")
            raise
        login.status = "succeeded"
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        return login

    def cancel(self, login_id: str) -> bool:
        if self._current is not None and self._current.id == str(login_id or ""):
            self._drop()
            return True
        return False

    def close(self) -> None:
        self._drop()


# ---- docker exec -it ai-workspace-runtime python -m app.claude_login ----------------------------


def _interactive(settings) -> int:
    cli = cli_path()
    if not cli:
        print("The Claude Code CLI was not found. Is claude-agent-sdk installed in this image?", file=sys.stderr)
        return 1
    config = config_dir(settings)
    config.mkdir(parents=True, exist_ok=True)
    print("Starting Claude Code's own sign-in (claude auth login). Follow its instructions.\n", flush=True)
    try:
        done = subprocess.run([cli, *LOGIN_ARGS], env=cli_env(config), cwd=str(config), check=False)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 1
    if done.returncode != 0:
        print("\nThe sign-in did not finish. Run this command again for a new link.", file=sys.stderr)
        return 1
    status = after_login(settings) or {}
    if not status.get("logged_in"):
        print("\nClaude Code does not report a sign-in. Run this command again.", file=sys.stderr)
        return 1
    who = status.get("email") or "your Claude account"
    plan = f" ({status['plan']})" if status.get("plan") else ""
    print(f"\nSigned in as {who}{plan}. Claude SDK agents use this sign-in from now on; no restart needed.")
    return 0


def main() -> None:
    from app.settings import Settings

    settings = Settings.from_env()
    if settings.claude_oauth_token:
        print(
            "Note: CLAUDE_CODE_OAUTH_TOKEN is set in the environment. A sign-in here wins over it.",
            file=sys.stderr,
        )
    raise SystemExit(_interactive(settings))


if __name__ == "__main__":
    main()

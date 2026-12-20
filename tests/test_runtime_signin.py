"""Sign in with Claude (1.6.6b2): the Runtime drives the unmodified CLI's own `claude auth login`.

A fake `claude` program stands in for the real CLI. Like the real one it prints the sign-in link and
"Paste code here if prompted >", reads the code in raw mode, keeps its *own* credential file in
CLAUDE_CONFIG_DIR and answers `auth status --json` / `auth logout`. The fake's credential file holds a
secret; the tests check it never shows up in anything the Runtime returns, and that the Runtime never
keeps a token of its own.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Codex offers its sign-in only where the Runtime image has the openai-codex SDK and its CLI.
from app.codex_login import cli_path, sdk_installed

LOGIN_ENGINES = ["claude", "codex"] if sdk_installed() and cli_path() else ["claude"]

from app import claude_login
from app.auth import ClaudeAuth
from app.claude_login import (
    LoginError,
    LoginManager,
    StatusCache,
    clean_code,
    cli_env,
    find_link,
    is_anthropic_link,
    legacy_token,
    parse_status,
    plain_text,
    read_status,
)
from app.main import create_app
from app.providers.base import ProviderInfo
from app.providers.claude import (
    CLI_LOGIN,
    claude_subprocess_env,
    credential_source,
    resolve_credential,
    runtime_credential,
)
from app.settings import Settings

LINK = (
    "https://claude.com/cai/oauth/authorize?code=true&client_id=9d1c250a-e61b-44d9-88ed-5944d1962f5e"
    "&response_type=code&redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback"
    "&scope=user%3Ainference&code_challenge=abc&code_challenge_method=S256&state=xyz"
)
OLD_TOKEN = "sk-ant-oat01-" + "Ab3_-" * 20
# What the fake CLI keeps in its own credential file. The Runtime must never return or copy it.
CLI_SECRET = "sk-ant-oat01-" + "CliOwnSecret" * 4

_FAKE = f'''#!{sys.executable}
import json, os, sys, time
config = os.environ["CLAUDE_CONFIG_DIR"]
creds = os.path.join(config, ".credentials.json")
args = sys.argv[1:]
log = open(os.path.join(config, "calls.log"), "a")
log.write(" ".join(args) + "\\n")
leaked = [k for k in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN", "CURSOR_API_KEY", "RUNTIME_TOKEN", "GIT_TOKEN") if os.environ.get(k)]
if leaked:
    log.write("LEAKED " + ",".join(leaked) + "\\n")
log.close()
if args == ["auth", "status", "--json"]:
    signed = os.path.exists(creds)
    body = {{"loggedIn": signed, "authMethod": "claude.ai" if signed else "none", "apiProvider": "firstParty",
            "configDirectory": config, "loginExpiresAt": "2027-12-01T00:00:00Z" if signed else None}}
    if signed:
        body.update({{"email": "me@example.com", "orgId": "org-1", "orgName": "Me", "subscriptionType": "max"}})
    print(json.dumps(body, indent=2))
    sys.exit(0 if signed else 1)
if args == ["auth", "logout"]:
    if os.path.exists(creds):
        os.remove(creds)
    print("Successfully logged out from your Anthropic account.")
    sys.exit(0)
assert args == ["auth", "login", "--claudeai"], args
out = sys.stdout
out.write("\\x1b[33mOpening browser to sign in\\u2026\\x1b[0m\\r\\n")
out.write("If the browser didn't open, visit: {LINK}  \\r\\n")
out.write("Paste\\x1b[1Ccode\\x1b[1Chere\\x1b[1Cif\\x1b[1Cprompted\\x1b[1C>\\x1b[?25h")
out.flush()
# Like the real CLI (raw mode): a chunk with text is a paste, an Enter inside it is not a submit.
import tty
tty.setraw(0)
typed = b""
while True:
    chunk = os.read(0, 4096)
    if chunk in (b"\\r", b"\\n"):
        break
    typed += chunk.replace(b"\\r", b"").replace(b"\\n", b"")
code = typed.decode().strip()
if code == "good#state":
    with open(creds, "w") as fh:
        json.dump({{"claudeAiOauth": {{"accessToken": "{CLI_SECRET}"}}}}, fh)
    out.write("\\r\\nLogin successful.\\r\\n")
    out.flush()
    sys.exit(0)
if code == "slow#state":
    time.sleep(30)
out.write("\\r\\nLogin failed: That code wasn't accepted. It may be incomplete, expired, already used.\\r\\n")
out.flush()
sys.exit(1)
'''

LOCAL = "http://127.0.0.1"


class _Provider:
    def __init__(self, name: str) -> None:
        self.info = ProviderInfo(name, name, True, None)


def _settings(tmp_path: Path, **extra) -> Settings:
    base = Settings(
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        state_dir=tmp_path / "state",
        mcp_config_path=tmp_path / "mcp.json",
        cursor_api_key="",
        model="composer-2.5",
        auth_mode="dev",
        host="127.0.0.1",
        port=8090,
    )
    return replace(base, **extra)


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch) -> str:
    path = tmp_path / "bin" / "claude"
    path.parent.mkdir()
    path.write_text(_FAKE, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    # Status through this fake CLI for real (instead of the conftest stand-in).
    monkeypatch.setattr(claude_login, "cli_path", lambda: str(path))
    monkeypatch.setattr(claude_login, "STATUS", StatusCache(cli_finder=lambda: str(path)))
    # Credentials in the Runtime's own environment must never reach the CLI.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-runtime-env")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-runtime-env-token")
    monkeypatch.setenv("RUNTIME_TOKEN", "rt-secret")
    return str(path)


def _client(settings: Settings) -> TestClient:
    app = create_app(settings, {"cursor": _Provider("cursor"), "claude": _Provider("claude")})
    return TestClient(app, base_url=LOCAL)


def _calls(settings: Settings) -> str:
    try:
        return (settings.claude_config_dir / "calls.log").read_text(encoding="utf-8")
    except OSError:
        return ""


def _old_token(settings: Settings, token: str = OLD_TOKEN) -> None:
    path = settings.claude_token_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n", encoding="utf-8")


def test_terminal_text_link_and_code_shape() -> None:
    raw = b"Paste\x1b[1Ccode\x1b[1Chere\n" + LINK.encode() + b"\x1b[0m\n"
    text = plain_text(raw)
    assert "Paste code here" in text and find_link(text) == LINK
    # Only links to Anthropic's own pages are relayed.
    assert is_anthropic_link(LINK) and is_anthropic_link("https://claude.ai/oauth/authorize?x=1")
    assert not is_anthropic_link("https://evil.example/oauth/authorize?x=1")
    assert not is_anthropic_link("https://claude.com.evil.example/oauth/authorize?x=1")
    assert find_link("visit https://evil.example/oauth/authorize?code=true") == ""
    assert clean_code(" abc#DEF-1_2.3~ ") == "abc#DEF-1_2.3~"
    for bad in ("", "has space", "line\nbreak", "a\x1b[2J", "x" * 600):
        with pytest.raises(LoginError):
            clean_code(bad)


def test_status_keeps_only_non_secret_fields() -> None:
    raw = json.dumps(
        {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "email": "me@example.com",
            "orgId": "org-uuid",
            "orgName": "Me",
            "subscriptionType": "max",
            "configDirectory": "/data/claude-config",
            "loginExpiresAt": 1798761600000,
            "accessToken": "sk-ant-oat01-should-never-pass",
        }
    )
    status = parse_status(raw)
    assert status == {
        "logged_in": True,
        "method": "claude.ai",
        "email": "me@example.com",
        "org": "Me",
        "plan": "max",
        "expires_at": "2027-01-01T00:00:00+00:00",
    }
    assert parse_status("not json") == {"logged_in": False, "method": "unknown"}
    assert parse_status('{"loggedIn": false, "authMethod": "none", "loginExpiresAt": null}') == {
        "logged_in": False,
        "method": "none",
        "expires_at": None,
    }


def test_cli_env_has_the_config_dir_and_no_credentials(tmp_path, monkeypatch) -> None:
    for key in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN", "GIT_TOKEN", "RUNTIME_TOKEN"):
        monkeypatch.setenv(key, "secret")
    env = cli_env(tmp_path / "claude-config")
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "claude-config")
    assert not {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN", "GIT_TOKEN", "RUNTIME_TOKEN"} & set(env)


def test_sign_in_over_http_runs_the_cli_and_keeps_no_token(tmp_path, fake_cli) -> None:
    settings = _settings(tmp_path, runtime_token="rt")
    auth = {"Authorization": "Bearer rt"}
    with _client(settings) as client:
        health = client.get("/api/health").json()
        assert health["login"] == LOGIN_ENGINES and health["claude_login"] is False
        assert client.post("/api/auth/claude/login").status_code == 401
        before = client.get("/api/auth/claude", headers=auth).json()
        assert before["credential"] == "none" and before["ready"] is False and before["signed_in"] is None
        assert before["login"]["supported"] and before["login"]["flow"] == "paste_code"
        assert before["login"]["method"] == "claude-code" and before["legacy"] is False

        started = client.post("/api/auth/claude/login", headers=auth).json()
        assert started["url"] == LINK and started["status"] == "awaiting_code"
        assert started["engine"] == "claude" and started["expires_in"] > 0
        assert client.get("/api/auth/claude", headers=auth).json()["login"]["pending"]["id"] == started["id"]

        mistyped = client.post(f"/api/auth/claude/login/{started['id']}", json={"code": "has space"}, headers=auth)
        assert mistyped.status_code == 400 and mistyped.json()["detail"] == "bad_code"
        done = client.post(f"/api/auth/claude/login/{started['id']}", json={"code": "good#state"}, headers=auth)
        assert done.status_code == 200, done.text
        assert CLI_SECRET not in done.text and "sk-ant" not in done.text
        body = done.json()
        assert body["status"] == "succeeded"
        assert body["auth"]["credential"] == "signed-in" and body["auth"]["kind"] == "plan"
        assert body["auth"]["signed_in"] == {
            "method": "claude.ai",
            "email": "me@example.com",
            "org": "Me",
            "plan": "max",
            "expires_at": "2027-12-01T00:00:00Z",
            "by": "claude-code",
        }
        assert body["auth"]["runtime_credential"]["kind"] == "subscription"
        assert body["auth"]["runtime_credential"]["source"] == "signed-in"

        # The CLI keeps its own login in the Runtime's Claude config folder; the Runtime keeps nothing.
        assert (settings.claude_config_dir / ".credentials.json").is_file()
        assert not settings.claude_token_path.exists()
        everything = client.get("/api/auth", headers=auth).text + client.get("/api/health").text
        assert CLI_SECRET not in everything
        calls = _calls(settings)
        assert "auth login --claudeai" in calls and "auth status --json" in calls and "LEAKED" not in calls

        out = client.delete("/api/auth/claude", headers=auth).json()
        assert out["removed"] is True and out["auth"]["credential"] == "none"
        assert "auth logout" in _calls(settings)
        assert not (settings.claude_config_dir / ".credentials.json").exists()


def test_a_rejected_code_ends_the_sign_in_and_cancel_stops_it(tmp_path, fake_cli) -> None:
    with _client(_settings(tmp_path)) as client:
        started = client.post("/api/auth/claude/login").json()
        wrong = client.post(f"/api/auth/claude/login/{started['id']}", json={"code": "nope"})
        assert wrong.status_code == 400 and wrong.json()["detail"] == "code_rejected"
        state = client.get(f"/api/auth/claude/login/{started['id']}").json()
        assert state["status"] == "failed" and state["error"] == "code_rejected"
        assert client.get("/api/auth/claude").json()["credential"] == "none"

        again = client.post("/api/auth/claude/login").json()
        assert client.delete(f"/api/auth/claude/login/{again['id']}").status_code == 204
        gone = client.post(f"/api/auth/claude/login/{again['id']}", json={"code": "good#state"})
        assert gone.status_code == 410 and gone.json()["detail"] == "expired"
        assert client.get("/api/auth/claude/login/unknown").status_code == 410


def test_the_old_endpoints_that_returned_the_token_are_gone(tmp_path, fake_cli) -> None:
    with _client(_settings(tmp_path)) as client:
        assert client.post("/api/claude/login").status_code in (404, 405)
        assert client.post("/api/claude/login/x", json={"code": "good#state"}).status_code in (404, 405)


def test_missing_cli_unknown_engine_and_cursor_has_no_plan_login(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(claude_login, "cli_path", lambda: "")
    with _client(_settings(tmp_path, cursor_api_key="crsr_x")) as client:
        missing = client.post("/api/auth/claude/login")
        assert missing.status_code == 501 and missing.json()["detail"] == "cli_missing"
        assert client.get("/api/auth/claude").json()["login"]["available"] is False
        assert client.get("/api/auth/gemini").status_code == 404
        cursor = client.get("/api/auth/cursor").json()
        assert cursor["credential"] == "settings" and cursor["login"] == {"supported": False, "reason": "api_key_only"}
        refused = client.post("/api/auth/cursor/login")
        assert refused.status_code == 501 and refused.json()["detail"] == "not_supported"


def test_credential_order(tmp_path, claude_cli) -> None:
    plain = _settings(tmp_path)
    env = replace(plain, claude_oauth_token="sk-ant-oat01-environment", anthropic_api_key="sk-ant-api03-x")
    # Nothing at all.
    assert credential_source(plain) == "none" and runtime_credential(plain) == ""
    # User-managed Docker variables keep working.
    assert runtime_credential(env) == "sk-ant-oat01-environment" and credential_source(env) == "settings"
    # Claude Code's own sign-in wins over them, and no token reaches Claude Code.
    claude_cli.sign_in()
    assert runtime_credential(env) == CLI_LOGIN and credential_source(env) == "signed-in"
    sub = claude_subprocess_env(env, resolve_credential(env, ""))
    assert sub["CLAUDE_CODE_OAUTH_TOKEN"] == "" and sub["ANTHROPIC_API_KEY"] == "" and sub["ANTHROPIC_AUTH_TOKEN"] == ""
    assert sub["CLAUDE_CONFIG_DIR"] == str(plain.data_dir / "claude-config")
    # An agent's own API key still wins; an agent's old plan token does not.
    assert resolve_credential(env, "sk-ant-api03-agent") == "sk-ant-api03-agent"
    assert resolve_credential(env, OLD_TOKEN) == CLI_LOGIN
    status = ClaudeAuth(env, LoginManager(plain.claude_config_dir, cli_finder=lambda: "")).status()
    assert status["credential"] == "signed-in" and status["kind"] == "plan" and status["legacy"] is False
    assert "sk-ant" not in json.dumps(status)
    # A Console login through the CLI bills as API.
    claude_cli.sign_in(method="api_key")
    assert ClaudeAuth(env, LoginManager(plain.claude_config_dir, cli_finder=lambda: "")).status()["kind"] == "api"


def test_an_old_token_keeps_working_until_the_new_sign_in(tmp_path, fake_cli) -> None:
    # Migration: a token file from up to 1.6.6b1 still works and is flagged; a CLI sign-in deletes it.
    settings = _settings(tmp_path)
    _old_token(settings)
    assert legacy_token(settings) == OLD_TOKEN
    with _client(settings) as client:
        before = client.get("/api/auth/claude").json()
        assert before["credential"] == "legacy" and before["legacy"] is True and before["ready"] is True
        assert before["kind"] == "plan" and OLD_TOKEN not in json.dumps(before)
        assert runtime_credential(settings) == OLD_TOKEN
        assert claude_subprocess_env(settings, runtime_credential(settings))["CLAUDE_CODE_OAUTH_TOKEN"] == OLD_TOKEN

        started = client.post("/api/auth/claude/login").json()
        done = client.post(f"/api/auth/claude/login/{started['id']}", json={"code": "good#state"}).json()
        assert done["auth"]["credential"] == "signed-in" and done["auth"]["legacy"] is False
        assert not settings.claude_token_path.exists()
        assert legacy_token(settings) == ""
        assert runtime_credential(settings) == CLI_LOGIN

        # After a sign-out the old token does not come back.
        client.delete("/api/auth/claude")
        assert legacy_token(settings) == "" and runtime_credential(settings) == ""
        assert client.get("/api/auth/claude").json()["credential"] == "none"


def test_an_old_app_option_token_works_until_the_new_sign_in(tmp_path, fake_cli) -> None:
    settings = _settings(tmp_path, legacy_claude_token=OLD_TOKEN, legacy_claude_options=("claude_oauth_token",))
    assert legacy_token(settings) == OLD_TOKEN and credential_source(settings) == "legacy"
    with _client(settings) as client:
        started = client.post("/api/auth/claude/login").json()
        client.post(f"/api/auth/claude/login/{started['id']}", json={"code": "good#state"})
    assert legacy_token(settings) == "" and credential_source(settings) == "signed-in"
    # Nothing of the option token was written anywhere by the Runtime.
    assert not settings.claude_token_path.exists()


def test_signing_out_also_retires_an_old_token(tmp_path, fake_cli) -> None:
    settings = _settings(tmp_path)
    _old_token(settings)
    with _client(settings) as client:
        out = client.delete("/api/auth/claude").json()
    assert out["removed"] is True and out["auth"]["credential"] == "none"
    assert not settings.claude_token_path.exists()


def test_read_status_through_the_real_process_shape(tmp_path, fake_cli) -> None:
    config = tmp_path / "cfg"
    assert read_status(fake_cli, config) == {"logged_in": False, "method": "none", "expires_at": None}
    assert read_status("", config) is None


def test_status_cache_refreshes_in_the_background(tmp_path, monkeypatch) -> None:
    answers = [{"logged_in": False}, {"logged_in": True, "method": "claude.ai"}]
    calls: list = []

    def reader(cli, config):
        calls.append(cli)
        return answers[min(len(calls) - 1, 1)]

    cache = StatusCache(cli_finder=lambda: "c", reader=reader)
    assert cache.get(tmp_path) == {"logged_in": False}
    assert cache.get(tmp_path) == {"logged_in": False} and len(calls) == 1
    real = time.monotonic
    monkeypatch.setattr(claude_login.time, "monotonic", lambda: real() + 10_000)
    cache.get(tmp_path)  # stale: answers the old value, asks the CLI in the background
    for _ in range(50):
        if len(calls) == 2:
            break
        time.sleep(0.02)
    assert cache.get(tmp_path)["logged_in"] is True
    cache.invalidate()
    assert cache.get(tmp_path, fresh=True)["logged_in"] is True


def test_an_unfinished_sign_in_expires(tmp_path, fake_cli, monkeypatch) -> None:
    async def run():
        manager = LoginManager(tmp_path / "cfg", cli_finder=lambda: fake_cli)
        login = await manager.start()
        real = time.monotonic
        monkeypatch.setattr(claude_login.time, "monotonic", lambda: real() + 10_000)
        with pytest.raises(LoginError) as err:
            await manager.finish(login.id, "good#state")
        assert err.value.key == "expired"
        assert login._proc is None and login.status == "expired"

    asyncio.run(run())


def test_too_many_mistyped_codes_and_one_sign_in_at_a_time(tmp_path, fake_cli) -> None:
    async def run():
        manager = LoginManager(tmp_path / "cfg", cli_finder=lambda: fake_cli)
        first = await manager.start()
        second = await manager.start()
        assert first.status == "cancelled" and second.status == "awaiting_code"
        for _ in range(claude_login.MAX_BAD_CODES - 1):
            with pytest.raises(LoginError):
                await manager.finish(second.id, "bad code")
        with pytest.raises(LoginError) as err:
            await manager.finish(second.id, "bad code")
        assert err.value.key == "too_many_attempts" and second.status == "failed"
        missing = LoginManager(tmp_path / "cfg", cli_finder=lambda: "")
        with pytest.raises(LoginError) as err:
            await missing.start()
        assert err.value.key == "cli_missing"

    asyncio.run(run())


def test_terminal_sign_in_runs_the_cli_interactively(tmp_path, fake_cli, monkeypatch) -> None:
    # docker exec -it … python -m app.claude_login: the CLI's own prompt in the user's terminal.
    settings = _settings(tmp_path)
    _old_token(settings)
    seen: list = []

    def fake_run(args, env, cwd, check):
        seen.append((args, env["CLAUDE_CONFIG_DIR"]))
        (settings.claude_config_dir / ".credentials.json").write_text("{}", encoding="utf-8")

        class Done:
            returncode = 0

        return Done()

    monkeypatch.setattr(claude_login.subprocess, "run", fake_run)
    monkeypatch.setattr(claude_login, "read_status", lambda cli, config: {"logged_in": True, "method": "claude.ai", "email": "me@example.com"})
    monkeypatch.setattr(claude_login, "STATUS", StatusCache(cli_finder=lambda: fake_cli, reader=lambda c, d: claude_login.read_status(c, d)))
    assert claude_login._interactive(settings) == 0
    assert seen == [([fake_cli, "auth", "login", "--claudeai"], str(settings.claude_config_dir))]
    assert not settings.claude_token_path.exists()


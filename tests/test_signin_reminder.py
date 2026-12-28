"""Repair notice before the Runtime's Claude plan sign-in (setup-token, one year) runs out."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

reminder = pytest.importorskip("custom_components.ai_workspace.signin_reminder")

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def _status(expires: str, credential: str = "signed-in") -> dict:
    return {"credential": credential, "signed_in": {"saved_at": "2025-12-10T09:00:00+00:00", "expires_at": expires}}


def test_days_left_only_for_a_sign_in_on_the_runtime() -> None:
    assert reminder.days_left(_status("2026-12-10T09:00:00+00:00"), NOW) == (12, "2026-12-10")
    assert reminder.days_left(_status("2026-11-20T09:00:00+00:00"), NOW)[0] < 0
    assert reminder.days_left(_status("2027-06-01T00:00:00"), NOW)[0] > reminder.WARN_DAYS
    # A token from the environment or an API key has no date we know.
    assert reminder.days_left(_status("2026-12-10T09:00:00+00:00", "settings"), NOW) is None
    assert reminder.days_left({"credential": "signed-in", "signed_in": None}, NOW) is None
    assert reminder.days_left(None, NOW) is None


class FakeIssues:
    def __init__(self, monkeypatch) -> None:
        self.open: dict[str, dict] = {}
        monkeypatch.setattr(reminder.ir, "async_create_issue", self.create)
        monkeypatch.setattr(reminder.ir, "async_delete_issue", self.delete)

    def create(self, hass, domain, issue_id, **kwargs) -> None:
        self.open[issue_id] = kwargs

    def delete(self, hass, domain, issue_id) -> None:
        self.open.pop(issue_id, None)


def test_notice_from_thirty_days_before_and_gone_after_a_new_sign_in(monkeypatch) -> None:
    issues = FakeIssues(monkeypatch)
    hass = SimpleNamespace(data={})
    reminder.update_issue(hass, (40, "2027-01-06"))
    assert issues.open == {}
    reminder.update_issue(hass, (12, "2026-12-10"))
    shown = issues.open[reminder.ISSUE_ID]
    assert shown["translation_placeholders"] == {"date": "2026-12-10", "days": "12"}
    assert shown["severity"] == reminder.ir.IssueSeverity.WARNING and not shown["is_fixable"]
    reminder.update_issue(hass, (-3, "2026-11-24"))
    assert issues.open[reminder.ISSUE_ID]["severity"] == reminder.ir.IssueSeverity.ERROR
    assert issues.open[reminder.ISSUE_ID]["translation_placeholders"]["days"] == "0"
    reminder.signed_in_again(hass)
    assert issues.open == {}


def test_check_reads_the_runtime_at_most_every_few_hours(monkeypatch) -> None:
    issues = FakeIssues(monkeypatch)
    calls: list[str] = []

    async def status(hass, base, token, engine):
        calls.append(engine)
        return _status("2026-12-01T00:00:00+00:00")

    from custom_components.ai_workspace import runtime_auth

    monkeypatch.setattr(runtime_auth, "async_auth_status", status)
    hass = SimpleNamespace(data={})
    data = {"providers": {"a1": SimpleNamespace(kind="claude")}}

    async def run():
        await reminder.async_check_claude_signin(hass, data, "http://rt:8090", "tok")
        await reminder.async_check_claude_signin(hass, data, "http://rt:8090", "tok")

    asyncio.run(run())
    assert calls == ["claude"] and reminder.ISSUE_ID in issues.open
    # No Claude (runtime) agent left: the notice goes, nothing is asked.
    asyncio.run(reminder.async_check_claude_signin(hass, {"providers": {}}, "http://rt:8090", "tok"))
    assert issues.open == {} and calls == ["claude"]


def test_a_runtime_that_cannot_answer_changes_nothing(monkeypatch) -> None:
    issues = FakeIssues(monkeypatch)
    issues.open[reminder.ISSUE_ID] = {"kept": True}

    async def broken(hass, base, token, engine):
        raise OSError("down")

    from custom_components.ai_workspace import runtime_auth

    monkeypatch.setattr(runtime_auth, "async_auth_status", broken)
    hass = SimpleNamespace(data={})
    asyncio.run(
        reminder.async_check_claude_signin(hass, {"providers": {"a": SimpleNamespace(kind="claude")}}, "u", "t")
    )
    assert issues.open == {reminder.ISSUE_ID: {"kept": True}}


# --- 1.6.6b2: "sign in to Claude again" (old Plan tokens) ----------------------------------------


class FakeSub:
    def __init__(self, subentry_id: str, data: dict) -> None:
        self.subentry_id = subentry_id
        self.data = data


class FakeEntries:
    def __init__(self, subs: list[FakeSub]) -> None:
        self.entry = SimpleNamespace(subentries={sub.subentry_id: sub for sub in subs})
        self.updates: list[tuple[str, dict]] = []

    def async_entries(self, domain):
        return [self.entry]

    def async_update_subentry(self, entry, sub, data):
        self.updates.append((sub.subentry_id, data))
        sub.data = data


CLI_SIGNED_IN = {
    "credential": "signed-in",
    "legacy": False,
    "signed_in": {"by": "claude-code", "email": "me@example.com", "expires_at": "2027-12-01T00:00:00Z"},
}


def _hass(subs):
    return SimpleNamespace(data={}, config_entries=FakeEntries(subs))


def test_relogin_notice_for_an_old_token_on_the_runtime(monkeypatch) -> None:
    issues = FakeIssues(monkeypatch)
    hass = _hass([])
    reminder.update_relogin(hass, {"credential": "legacy", "legacy": True, "signed_in": None})
    assert issues.open[reminder.RELOGIN_ID]["is_fixable"] is True
    assert issues.open[reminder.RELOGIN_ID]["translation_key"] == "claude_relogin"
    # No old token anywhere: no notice.
    reminder.update_relogin(hass, {"credential": "settings", "legacy": False})
    assert reminder.RELOGIN_ID not in issues.open


def test_relogin_notice_for_an_old_token_on_an_agent_and_cleanup_after_the_new_sign_in(monkeypatch) -> None:
    issues = FakeIssues(monkeypatch)
    plan = FakeSub("a1", {"claude_api_key": "sk-ant-oat01-old", "model": "m"})
    api = FakeSub("a2", {"claude_api_key": "sk-ant-api03-keep"})
    hass = _hass([plan, api])
    # The Runtime runs on its environment; an agent still has a Plan token: the notice shows, nothing breaks.
    reminder.update_relogin(hass, {"credential": "settings", "legacy": False})
    assert reminder.RELOGIN_ID in issues.open
    assert plan.data["claude_api_key"] == "sk-ant-oat01-old"
    # A Runtime from before 1.6.6b2 that reports "signed-in" for its token file is not the new sign-in.
    old_runtime = {"credential": "signed-in", "signed_in": {"saved_at": "x", "expires_at": "y"}}
    reminder.update_relogin(hass, old_runtime)
    assert reminder.RELOGIN_ID in issues.open
    # Claude Code's own sign-in: Plan tokens leave the agents, API keys stay, the notice goes.
    reminder.update_relogin(hass, CLI_SIGNED_IN)
    assert reminder.RELOGIN_ID not in issues.open
    assert plan.data == {"claude_api_key": "", "model": "m"}
    assert api.data["claude_api_key"] == "sk-ant-api03-keep"
    assert hass.config_entries.updates == [("a1", {"claude_api_key": "", "model": "m"})]


def test_signed_in_again_cleans_up_only_after_the_new_sign_in(monkeypatch) -> None:
    issues = FakeIssues(monkeypatch)
    plan = FakeSub("a1", {"claude_api_key": "sk-ant-oat01-old"})
    hass = _hass([plan])
    issues.open[reminder.RELOGIN_ID] = {}
    reminder.signed_in_again(hass, {"credential": "legacy", "legacy": True})
    assert plan.data["claude_api_key"] == "sk-ant-oat01-old" and reminder.RELOGIN_ID in issues.open
    reminder.signed_in_again(hass, CLI_SIGNED_IN)
    assert plan.data["claude_api_key"] == "" and reminder.RELOGIN_ID not in issues.open


def test_the_check_raises_the_relogin_notice(monkeypatch) -> None:
    issues = FakeIssues(monkeypatch)
    from custom_components.ai_workspace import runtime_auth

    async def status(hass, url, token, engine):
        return {"credential": "legacy", "legacy": True, "signed_in": None}

    monkeypatch.setattr(runtime_auth, "async_auth_status", status)
    hass = _hass([])
    data = {"providers": {"c": SimpleNamespace(kind="claude")}}
    asyncio.run(reminder.async_check_claude_signin(hass, data, "http://rt", "tok"))
    assert reminder.RELOGIN_ID in issues.open

"""Repairs → "Sign in to Claude again": the fix flow explains, then checks the Runtime on Submit."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

repairs = pytest.importorskip("custom_components.ai_workspace.repairs")
from custom_components.ai_workspace import runtime_auth, signin_reminder  # noqa: E402


def _flow(monkeypatch, status):
    deleted: list[str] = []
    cleaned: list = []
    monkeypatch.setattr(repairs.ir, "async_delete_issue", lambda hass, domain, issue_id: deleted.append(issue_id))
    monkeypatch.setattr(signin_reminder, "signed_in_again", lambda hass, st=None: cleaned.append(st))

    async def auth_status(hass, url, token, engine):
        assert (url, token, engine) == ("http://rt:8090", "tok", "claude")
        return status

    monkeypatch.setattr(runtime_auth, "async_auth_status", auth_status)
    flow = asyncio.run(repairs.async_create_fix_flow(None, "claude_relogin", None))
    flow.hass = SimpleNamespace(data={"ai_workspace": {"runtime_url": "http://rt:8090", "runtime_token": "tok"}})
    flow.flow_id, flow.handler = "f", "ai_workspace"
    return flow, deleted, cleaned


def test_fix_flow_shows_the_steps_first(monkeypatch) -> None:
    flow, deleted, _ = _flow(monkeypatch, {"credential": "legacy", "legacy": True})
    form = asyncio.run(flow.async_step_init())
    assert form["type"] == "form" and form["step_id"] == "confirm" and deleted == []


def test_fix_flow_refuses_while_the_old_token_is_still_used(monkeypatch) -> None:
    flow, deleted, cleaned = _flow(monkeypatch, {"credential": "legacy", "legacy": True})
    result = asyncio.run(flow.async_step_confirm({}))
    assert result["type"] == "abort" and result["reason"] == "not_signed_in"
    assert deleted == [] and cleaned == []


def test_fix_flow_finishes_after_the_new_sign_in(monkeypatch) -> None:
    status = {"credential": "signed-in", "legacy": False, "signed_in": {"by": "claude-code", "email": "me@example.com"}}
    flow, deleted, cleaned = _flow(monkeypatch, status)
    result = asyncio.run(flow.async_step_confirm({}))
    assert result["type"] == "create_entry"
    assert deleted == ["claude_relogin"] and cleaned == [status]

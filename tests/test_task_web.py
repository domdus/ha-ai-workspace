"""Agent tasks and the web: web search is read-only, independent of Allow changes, and has its own switch.

Bug: a read-only news task ("Welt-Nachrichten über Nacht") had no web search on the Claude Runtime
(task runs sent full_tools=False, allow_internet=False, so Claude Code got no WebSearch/WebFetch), the
agent then tried a worker job, was refused, and recommended turning on Allow changes.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from custom_components.ai_workspace.task_guard import (
    LOOP_MESSAGE,
    NO_WEB_MESSAGE,
    READ_ONLY_MESSAGE,
    WORKER_JOB_MESSAGE,
    is_read_tool,
    task_refusal,
    task_tool_offered,
)
from custom_components.ai_workspace.tasks import RUN_TASK_SCHEMA, build_automation, parse_automation, task_preamble, tool_policy

READ_ONLY = tool_policy(False)
CHANGES = tool_policy(True)
READ_ONLY_NO_WEB = tool_policy(False, allow_web=False)
CHANGES_NO_WEB = tool_policy(True, allow_web=False)
WEB_TOOLS = ["web_search", "web_fetch", "WebSearch", "WebFetch", "web__web_search", "mcp__web__web_fetch"]


# --- Guard ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("tool", WEB_TOOLS)
def test_read_only_task_can_search_the_web(tool) -> None:
    assert READ_ONLY == {"task": True, "read_only": True, "web": True}
    assert is_read_tool(tool)
    assert task_refusal(tool, {"query": "Weltnachrichten heute"}, READ_ONLY) == ""
    assert task_tool_offered(tool, READ_ONLY)


@pytest.mark.parametrize("tool", WEB_TOOLS)
@pytest.mark.parametrize("policy", [READ_ONLY_NO_WEB, CHANGES_NO_WEB])
def test_allow_web_false_removes_web_tools(tool, policy) -> None:
    refused = task_refusal(tool, {"url": "https://example.org"}, policy)
    assert refused == NO_WEB_MESSAGE.format(tool=tool.rsplit("__", 1)[-1])
    assert not task_tool_offered(tool, policy)
    # Hints of a web server do not bring it back either.
    assert not task_tool_offered(tool, policy, {"readOnlyHint": True})


def test_allow_web_false_keeps_house_reads() -> None:
    assert task_refusal("ha_get_state", {}, READ_ONLY_NO_WEB) == ""
    assert task_tool_offered("GetLiveContext", READ_ONLY_NO_WEB)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("ha_call_service", {"domain": "light", "service": "turn_on"}),
        ("ha_call_service", {"domain": "climate", "service": "set_temperature"}),
        ("HassTurnOn", {"name": "Kitchen"}),
        ("ha_config_set_helper", {}),
        ("write_file", {"path": "x"}),
        ("Bash", {"command": "ls"}),
        ("ssh_run", {"host": "x"}),
    ],
)
def test_read_only_task_cannot_change_home_assistant(tool, args) -> None:
    assert task_refusal(tool, args, READ_ONLY) == READ_ONLY_MESSAGE.format(tool=tool)
    assert not task_tool_offered(tool, READ_ONLY)


@pytest.mark.parametrize("tool", ["agent_run", "agent-worker__agent_run", "mcp__agent-worker__agent_run"])
def test_read_only_task_cannot_start_worker_jobs(tool) -> None:
    refused = task_refusal(tool, {"prompt": "Research world news", "tools": "full"}, READ_ONLY)
    assert refused == WORKER_JOB_MESSAGE.format(tool="agent_run")
    # Even when a server calls it read-only: every worker tool profile can change things.
    assert task_refusal(tool, {"tools": "none"}, READ_ONLY, {"readOnlyHint": True}) == refused
    assert not task_tool_offered(tool, READ_ONLY, {"readOnlyHint": True})
    # With Allow changes a task may start one.
    assert task_refusal(tool, {"tools": "full"}, CHANGES) == ""


def test_refusals_never_send_the_agent_to_allow_changes() -> None:
    for message in (READ_ONLY_MESSAGE, WORKER_JOB_MESSAGE, NO_WEB_MESSAGE, LOOP_MESSAGE):
        text = message.lower()
        assert "turn on allow changes" not in text.replace("do not suggest turning on allow changes", "")
        assert "enable allow changes" not in text
        assert "allow changes is off" not in text


# --- Service and preamble -------------------------------------------------------------------------


def test_schema_allow_web_defaults_on_and_is_independent() -> None:
    assert RUN_TASK_SCHEMA({"prompt": "News"})["allow_web"] is True
    data = RUN_TASK_SCHEMA({"prompt": "News", "allow_web": False, "allow_changes": True})
    assert data["allow_web"] is False and data["allow_changes"] is True
    assert tool_policy(False, False) == {"task": True, "read_only": True, "web": False}


def test_preamble_web_guidance() -> None:
    text = task_preamble("Welt-Nachrichten über Nacht", False, False, True)
    assert "web search" in text and "If you have no web tool, say so" in text
    assert "Never suggest turning on “Allow changes”" in text and "Do not start worker jobs for research" in text
    off = task_preamble("News", False, False, False)
    assert "Web search is off for this task" in off and "Never suggest turning on “Allow changes”" in off


def test_tasks_page_round_trip_keeps_allow_web() -> None:
    form = {"name": "News", "prompt": "Weltnachrichten", "schedule": {"kind": "daily", "time": "06:00"}, "target": "chat"}
    data = build_automation(form)["actions"][0]["data"]
    assert data["allow_web"] is True and data["allow_changes"] is False
    off = build_automation({**form, "allow_web": False})
    assert off["actions"][0]["data"]["allow_web"] is False
    assert parse_automation(off)["allow_web"] is False
    # A task saved before the option: on.
    old = {"alias": "News", "triggers": [], "actions": [{"action": "ai_workspace.run_task", "data": {"prompt": "x"}}]}
    assert parse_automation(old)["allow_web"] is True


def test_tasks_page_agents_carry_the_kill_switch() -> None:
    from custom_components.ai_workspace import tasks_http
    from custom_components.ai_workspace.const import DOMAIN

    def agent(agent_id, internet):
        return SimpleNamespace(allow_internet=internet, info=SimpleNamespace(id=agent_id, title=agent_id, label=agent_id))

    hass = SimpleNamespace(data={DOMAIN: {"providers": {"a": agent("claude", True), "b": agent("local", False)}}})
    assert tasks_http._agents(hass) == [
        {"id": "claude", "label": "claude", "web": True},
        {"id": "local", "label": "local", "web": False},
    ]


# --- What the Runtime gets -------------------------------------------------------------------------


http = pytest.importorskip("custom_components.ai_workspace.http")


def _runtime_payload(monkeypatch, policy, allow_internet: bool, kind: str = "claude") -> dict:
    from test_claude_auth_error import _Stream

    sent: dict = {}

    class Session:
        async def post(self, url, json=None, headers=None, timeout=None):
            sent.update(json or {})
            return _Stream([{"type": "done", "answer": "ok"}])

    async def ensure(*args, **kwargs):
        return True

    settings = SimpleNamespace(mcp_servers={}, mcp_kind="", model="", shorten_mcp_results=True, change_history=True)
    hass = SimpleNamespace(
        data={http.DOMAIN: {"runtime_url": "http://rt:8090", "settings": settings, "providers": {}}},
        config=SimpleNamespace(components=set(), internal_url="http://ha:8123", external_url=None, api=None),
    )
    monkeypatch.setattr(http, "async_get_clientsession", lambda hass_: Session())
    monkeypatch.setattr(http, "_ensure_runtime_session", ensure)
    monkeypatch.setattr(http, "_runtime_headers_for", lambda *a, **k: {})
    monkeypatch.setattr(http, "standing_chat_prompt", lambda *a, **k: "")
    monkeypatch.setattr(http, "house_zone", lambda hass_: None)
    monkeypatch.setattr(http, "issue_callback_key", lambda *a, **k: "key")
    monkeypatch.setattr(http, "for_runtime", lambda servers, *a, **k: servers)
    monkeypatch.setattr(http, "ha_hosts", lambda hass_: frozenset({"ha"}))
    import custom_components.ai_workspace.discovery as discovery
    import custom_components.ai_workspace.notes as notes

    monkeypatch.setattr(discovery, "_runtime_hass_url", lambda hass_: "http://ha:8123")
    monkeypatch.setattr(notes, "notes_update", lambda *a, **k: "")
    monkeypatch.setattr(notes, "notes_mcp_url", lambda hass_: "http://ha:8123/api/ai_workspace/notes/mcp")
    chat = SimpleNamespace(id="s1", agent_id="", provider=kind)

    async def collect():
        return [
            e
            async for e in http._runtime_chat(
                hass, "u1", chat, "Welt-Nachrichten", access_token="tok", runtime_provider=kind,
                allow_internet=allow_internet, tool_policy=policy,
            )
        ]

    asyncio.run(collect())
    return sent


@pytest.mark.parametrize(
    ("policy", "internet", "web"),
    [(READ_ONLY, True, True), (READ_ONLY_NO_WEB, True, False), (READ_ONLY, False, False), (CHANGES, True, True)],
)
def test_task_runs_send_web_tools_without_shell(monkeypatch, policy, internet, web) -> None:
    sent = _runtime_payload(monkeypatch, policy, internet)
    assert sent["web_tools"] is web
    # Never the shell or file tools in a task run.
    assert sent["full_tools"] is False and sent["allow_internet"] is False
    assert sent["tool_policy"] == policy


def test_runtime_request_takes_web_tools() -> None:
    from app.main import ChatRequest

    assert ChatRequest(message="hi").web_tools is False
    assert ChatRequest(message="hi", web_tools=True).web_tools is True


def test_claude_task_tools_are_web_only() -> None:
    from app.providers.claude import tool_policy as claude_policy

    servers = {"home": {"type": "http", "url": "http://x"}}
    policy = claude_policy(no_tools=False, full_tools=False, allow_internet=False, mcp_servers=servers, web_tools=True)
    assert policy["tools"] == ["WebSearch", "WebFetch"]
    assert set(policy["allowed_tools"]) == {"mcp__home__*", "WebSearch", "WebFetch"}
    for name in ("Bash", "BashOutput", "Task", "Agent"):
        assert name in policy["disallowed_tools"]
    for name in ("Read", "Write", "Edit", "Bash"):
        assert name not in policy["tools"]
    off = claude_policy(no_tools=False, full_tools=False, allow_internet=False, mcp_servers=servers, web_tools=False)
    assert off["tools"] == [] and "WebSearch" in off["disallowed_tools"]
    none = claude_policy(no_tools=True, full_tools=False, allow_internet=False, mcp_servers=servers, web_tools=True)
    assert none["tools"] == []


def test_codex_task_tools_are_web_only() -> None:
    from app.providers.codex import tool_policy as codex_policy

    sandbox, config = codex_policy(no_tools=False, full_tools=False, allow_internet=False, servers={}, web_tools=True)
    assert sandbox == "read_only" and config["web_search"] == "live" and config["features"]["shell_tool"] is False
    _sandbox, config = codex_policy(no_tools=False, full_tools=False, allow_internet=False, servers={})
    assert config["web_search"] == "disabled"


def test_cursor_task_tools_are_web_only(tmp_path, monkeypatch) -> None:
    from app.providers.cursor import CursorProvider, CursorRuntime
    from app.store import Session as ChatSession
    from test_cursor_mcp import _settings

    runtime = CursorRuntime(_settings(tmp_path))
    provider = CursorProvider(_settings(tmp_path), runtime)
    seen: list = []

    async def fake_open(session, servers, **kwargs):
        seen.append((kwargs.get("tools"), kwargs.get("blocked")))
        raise RuntimeError("stop")

    monkeypatch.setattr(runtime, "open_agent", fake_open)
    monkeypatch.setattr(runtime, "wrap_mcp", lambda servers, actor="": servers)
    session = ChatSession("s1", "u1", "cursor", "Chat", "", "t", "t")

    async def run(**kwargs):
        return [event async for event in provider.send(session, "News", lambda _id: None, **kwargs)]

    asyncio.run(run(web_tools=True))
    asyncio.run(run())
    assert seen[0] == (["mcp", "webSearch", "webFetch"], None)
    assert seen[-1] == (["mcp"], None)

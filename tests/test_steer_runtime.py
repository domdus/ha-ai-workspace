"""Steering on the Runtime: the running turn takes the message through the engine's own steering."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.providers.claude import SteerInput, add_usage
from app.providers.cursor import CursorRuntime, steer_run
from app.steer import INJECTED, QUEUE, SteerHub, steer_hub
from test_api import LOCAL, FakeCursor
from test_api import settings as _settings

needs_claude = pytest.mark.skipif(importlib.util.find_spec("claude_agent_sdk") is None, reason="no claude-agent-sdk")
needs_codex = pytest.mark.skipif(importlib.util.find_spec("openai_codex") is None, reason="no openai-codex")


# --- the hub ---------------------------------------------------------------------------------------


def test_hub_answers_queue_without_a_running_turn_and_once_per_id() -> None:
    async def run():
        hub = SteerHub()
        assert await hub.steer("c1", "a", "hi") == QUEUE
        got: list[str] = []

        async def take(text):
            got.append(text)
            return True

        hub.open("c1", take)
        assert await hub.steer("c1", "b", "Also the hall") == INJECTED
        # Asked again after a dropped connection: same answer, the engine does not get it twice.
        assert await hub.steer("c1", "b", "Also the hall") == INJECTED
        assert got == ["Also the hall"]

        async def other(text):
            return True

        # Only the turn that registered can unregister.
        hub.close("c1", other)
        assert hub.running("c1")
        hub.close("c1", take)
        assert await hub.steer("c1", "c", "late") == QUEUE

        async def broken(text):
            raise RuntimeError("not steerable")

        hub.open("c1", broken)
        assert await hub.steer("c1", "d", "x") == QUEUE

    asyncio.run(run())


def test_steer_endpoint_and_health(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path), {"cursor": FakeCursor()})
    with TestClient(app, base_url=LOCAL) as client:
        assert client.get("/api/health").json()["steer"] is True
        session = client.post("/api/sessions", json={"provider": "cursor"}).json()
        url = f"/api/sessions/{session['id']}/steer"
        assert client.post("/api/sessions/nope/steer", json={"id": "x", "text": "hi"}).status_code == 404
        app.state.runtime = SimpleNamespace()
        assert client.post(url, json={"id": "s1", "text": "hi"}).json() == {"state": "queue"}
        got: list[str] = []

        async def take(text):
            got.append(text)
            return True

        steer_hub(app.state.runtime).open(session["id"], take)
        assert client.post(url, json={"id": "s2", "text": "Use Celsius"}).json() == {"state": "injected"}
        assert got == ["Use Celsius"]


# --- Claude SDK: streaming input that stays open while the turn runs --------------------------------


def test_claude_input_takes_messages_until_the_first_result() -> None:
    async def run():
        steering = SteerInput("Turn on the kitchen light")
        frames = steering.messages()
        first = await frames.__anext__()
        assert first["message"]["content"] == "Turn on the kitchen light"
        assert await steering.steer("Also the hall") is True
        second = await frames.__anext__()
        assert second == {"type": "user", "message": {"role": "user", "content": "Also the hall"}, "parent_tool_use_id": None}
        steering.close()
        assert await steering.steer("too late") is False
        with pytest.raises(StopAsyncIteration):
            await frames.__anext__()

    asyncio.run(run())


def test_usage_of_more_than_one_result_is_one_event() -> None:
    one = {"type": "usage", "prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5, "cost_usd": 0.1, "run_id": "r"}
    two = {"type": "usage", "prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5, "cost_usd": None, "run_id": "r"}
    total = add_usage(add_usage(None, one), two)
    assert (total["prompt_tokens"], total["completion_tokens"], total["total_tokens"]) == (7, 3, 10)
    assert total["cost_usd"] == pytest.approx(0.1)


def _claude_result(**kw):
    from claude_agent_sdk import ResultMessage

    base = dict(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="sess",
        result="ok",
        usage={"input_tokens": 3, "output_tokens": 2},
    )
    base.update(kw)
    return ResultMessage(**base)


@needs_claude
def test_claude_turn_gets_the_steered_message_on_stdin(tmp_path, monkeypatch) -> None:
    from app.providers.claude import ClaudeProvider
    from claude_agent_sdk import AssistantMessage, TextBlock

    settings = _settings(tmp_path)
    runtime = CursorRuntime(settings)
    monkeypatch.setattr("app.providers.claude.resolve_credential", lambda s, k="": "sk-ant-api03-x")
    gate: dict = {}
    frames: list[dict] = []
    follow_up = {"on": False}

    async def fake_query(*, prompt, options):
        incoming = prompt.__aiter__()
        frames.append(await incoming.__anext__())
        gate["in_tool"].set()
        await gate["go_on"].wait()
        # Claude Code reads the steered message at its next step (the running tool call finished).
        frames.append(await incoming.__anext__())
        yield AssistantMessage(content=[TextBlock(text="Kitchen and hall are on.")], model="m")
        yield _claude_result(result="Kitchen and hall are on.")
        if follow_up["on"]:
            yield AssistantMessage(content=[TextBlock(text=" Hall too.")], model="m")
            yield _claude_result(result="Hall too.", usage={"input_tokens": 1, "output_tokens": 1})
        try:
            await asyncio.wait_for(incoming.__anext__(), 1)
        except StopAsyncIteration:
            frames.append({"closed": True})

    monkeypatch.setattr("claude_agent_sdk.query", fake_query)
    provider = ClaudeProvider(settings, runtime)
    session = SimpleNamespace(id="c1", agent_id=None)

    async def run():
        events: list[dict] = []
        gate["in_tool"], gate["go_on"] = asyncio.Event(), asyncio.Event()

        async def collect():
            async for event in provider.send(session, "Turn on the kitchen light", lambda _id: None, no_tools=True, steer=True):
                events.append(event)

        task = asyncio.create_task(collect())
        await asyncio.wait_for(gate["in_tool"].wait(), 5)
        hub = steer_hub(runtime)
        assert await hub.steer("c1", f"s1-{len(frames)}-{follow_up['on']}", "Also the hall") == INJECTED
        gate["go_on"].set()
        await asyncio.wait_for(task, 5)
        # The turn ended: a later message is queued in Home Assistant, not written to a closed input.
        assert await hub.steer("c1", f"s2-{follow_up['on']}", "later") == QUEUE
        return events

    events = asyncio.run(run())
    assert {"type": "steer_ready"} in events
    assert frames[1]["message"]["content"] == "Also the hall"
    assert frames[-1] == {"closed": True}
    assert [e["text"] for e in events if e["type"] == "result"] == ["Kitchen and hall are on."]
    assert len([e for e in events if e["type"] == "usage"]) == 1

    # A steered message Claude Code runs as a turn of its own after the result: its reply is kept.
    frames.clear()
    follow_up["on"] = True
    events = asyncio.run(run())
    texts = "".join(e["delta"] for e in events if e["type"] == "text")
    assert "Hall too." in texts
    usage = [e for e in events if e["type"] == "usage"]
    assert len(usage) == 1 and usage[0]["prompt_tokens"] == 4


@needs_claude
def test_claude_without_steering_keeps_the_plain_prompt(tmp_path, monkeypatch) -> None:
    from app.providers.claude import ClaudeProvider

    settings = _settings(tmp_path)
    monkeypatch.setattr("app.providers.claude.resolve_credential", lambda s, k="": "sk-ant-api03-x")
    seen: dict = {}

    async def fake_query(*, prompt, options):
        seen["prompt"] = prompt
        yield _claude_result()

    monkeypatch.setattr("claude_agent_sdk.query", fake_query)
    provider = ClaudeProvider(settings, CursorRuntime(settings))

    async def run():
        return [e async for e in provider.send(SimpleNamespace(id="c1", agent_id=None), "hi", lambda _id: None, no_tools=True)]

    events = asyncio.run(run())
    assert isinstance(seen["prompt"], str)
    assert {"type": "steer_ready"} not in events


# --- Codex: turn/steer --------------------------------------------------------------------------------


@needs_codex
def test_codex_steers_the_active_turn(tmp_path, monkeypatch) -> None:
    from app.providers.codex import CodexProvider
    import app.providers.codex as codex_mod

    settings = _settings(tmp_path)
    runtime = CursorRuntime(settings)
    in_tool, go_on = asyncio.Event(), asyncio.Event()
    log: dict = {"steered": []}

    def note(method, payload):
        return SimpleNamespace(method=method, payload=payload)

    class Handle:
        async def steer(self, text):
            log["steered"].append(text)

        async def interrupt(self):
            log["interrupted"] = True

        def stream(self):
            async def gen():
                yield note("item/started", {"item": {"type": "mcpToolCall", "id": "t1", "server": "home", "tool": "X"}})
                in_tool.set()
                await go_on.wait()
                yield note("item/completed", {"item": {"type": "mcpToolCall", "id": "t1", "server": "home", "tool": "X"}})
                yield note("item/completed", {"item": {"type": "agentMessage", "id": "m1", "text": "Both on.", "phase": "final_answer"}})
                yield note("turn/completed", {"turn": {"status": "completed"}})

            return gen()

    class Thread:
        id = "thread-1"

        async def turn(self, content, effort=None):
            return Handle()

    class Codex:
        _client = None

        async def __aenter__(self):
            return self

        async def thread_start(self, **kw):
            return Thread()

        async def close(self):
            pass

    monkeypatch.setattr(codex_mod, "credential_source", lambda _s: "env-api")
    monkeypatch.setattr(codex_mod, "resolve_credential", lambda _s, _k="": ("env-api", "sk-x"))
    monkeypatch.setattr(codex_mod, "cli_path", lambda: "/bin/codex")

    class Login(Codex):
        async def login_api_key(self, key):
            pass

    provider = CodexProvider(settings, runtime, factory=lambda config: Login())
    session = SimpleNamespace(id="c1", agent_id=None)

    async def run():
        events: list[dict] = []

        async def collect():
            async for event in provider.send(session, "lights", lambda _id: None, no_tools=True, steer=True):
                events.append(event)

        task = asyncio.create_task(collect())
        await asyncio.wait_for(in_tool.wait(), 5)
        assert await steer_hub(runtime).steer("c1", "s1", "Also the hall") == INJECTED
        go_on.set()
        await asyncio.wait_for(task, 5)
        assert await steer_hub(runtime).steer("c1", "s2", "late") == QUEUE
        return events

    events = asyncio.run(run())
    assert log["steered"] == ["Also the hall"]
    # The turn was not interrupted and finished with its answer.
    assert "interrupted" not in log
    assert [e["text"] for e in events if e["type"] == "result"] == ["Both on."]


# --- Cursor: run.steer --------------------------------------------------------------------------------


def test_cursor_steer_outcomes() -> None:
    class Run:
        def __init__(self, outcome, status="running"):
            self.outcome = outcome
            self.status = status
            self.asked: list[str] = []
            self.id = "r1"

        async def steer(self, text):
            self.asked.append(text)
            return self.outcome

    async def run():
        delivered = Run("complete_delivered")
        assert await steer_run(delivered, "hi") is True
        # The run cannot take it: Home Assistant queues it.
        assert await steer_run(Run("revert_to_followup"), "hi") is False
        # Cursor queued it as its own follow-up already: sending it again would deliver it twice.
        from cursor_sdk import SteerQueued

        assert await steer_run(Run(SteerQueued(run=None)), "hi") is True
        done = Run("complete_delivered", status="finished")
        assert await steer_run(done, "hi") is False and done.asked == []

    pytest.importorskip("cursor_sdk")
    asyncio.run(run())

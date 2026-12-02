"""Steering: a message sent while a reply runs goes into that reply, never aborts it, never gets lost."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

aiw = pytest.importorskip("custom_components.ai_workspace")
from custom_components.ai_workspace import http  # noqa: E402
from custom_components.ai_workspace.api_provider import ApiProvider  # noqa: E402
from custom_components.ai_workspace.const import DOMAIN  # noqa: E402
from custom_components.ai_workspace.live_turn import LiveTurn, live_turn  # noqa: E402
from custom_components.ai_workspace.models import Settings  # noqa: E402
from custom_components.ai_workspace.steer import (  # noqa: E402
    FORWARDING,
    PENDING,
    QUEUED,
    SteerBox,
    SteerTap,
    busy_mode_of,
    reset_tap,
    set_tap,
    steer_box,
    steer_off,
    steer_ready,
    take_steers,
)
from custom_components.ai_workspace.store import Store  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
_TOOL = {"name": "GetLiveContext", "description": "Live states", "inputSchema": {"type": "object", "properties": {}}}


# --- the box: every move happens once -------------------------------------------------------------


def test_box_delivers_each_message_once() -> None:
    box = SteerBox()
    first = box.add("Use the kitchen too")
    second = box.add("and the hall")
    assert [item.state for item in box.items] == [PENDING, PENDING]
    taken = box.take_pending()
    assert [item.id for item in taken] == [first.id, second.id]
    # Taken is delivered: a second look finds nothing, the turn end has nothing to queue.
    assert box.take_pending() == []
    assert box.release() == []
    assert len(box) == 0


def test_turn_end_queues_what_was_not_taken_and_one_page_claims_it() -> None:
    box = SteerBox()
    item = box.add("Also the garage")
    assert [moved.id for moved in box.release()] == [item.id]
    assert item.state == QUEUED
    # The ended turn can no longer take it.
    assert box.take_pending() == []
    assert box.claim(item.id) is item
    # A second page (or a repeated send) gets nothing: no message is sent twice.
    assert box.claim(item.id) is None
    box.put_back(item)
    assert box.claim(item.id) is item


def test_forwarded_message_is_settled_once_and_not_queued_meanwhile() -> None:
    box = SteerBox()
    item = box.add("Stop after the lights", FORWARDING)
    # The turn ends while the Runtime is asked: the forwarded message is not queued twice.
    assert box.release() == []
    assert box.drop(item.id) is None
    assert box.settle(item.id, injected=True) is item
    assert len(box) == 0
    other = box.add("x", FORWARDING)
    box.settle(other.id, injected=False)
    assert other.state == QUEUED
    assert box.settle(other.id, injected=True) is None


def test_steered_message_keeps_its_place_in_the_reply() -> None:
    from custom_components.ai_workspace.steer import SteerItem, stored_events

    item = SteerItem(text="Also the hall", state="pending", id="s1")
    # Older stored messages had no position: they stay above the reply.
    assert stored_events(item) == [{"type": "steer", "id": "s1"}]
    at = http.reply_position(["  Checking the kitchen.", "\n\n"], [{"name": "a"}])
    assert at == {"chars": 21, "tools": 1, "before": "Checking the kitchen."}
    assert stored_events(item, at) == [
        {"type": "steer", "id": "s1", "at": {"chars": 21, "tools": 1, "before": "Checking the kitchen."}}
    ]
    long = http.reply_position(["x" * 500], [])
    assert len(long["before"]) == 60 and long["chars"] == 500
    assert stored_events(item, {"chars": -3, "tools": None})[0]["at"] == {"chars": 0, "tools": 0}


def test_busy_mode_defaults_to_queue() -> None:
    assert busy_mode_of(None) == "queue"
    assert busy_mode_of("STEER") == "steer"
    assert busy_mode_of("interrupt") == "queue"


def test_take_steers_outside_a_chat_turn_is_empty() -> None:
    steer_ready()
    steer_off()
    assert take_steers() == []


# --- cloud agents: injected after the tool step, before the next model call -------------------------


def _settings(provider: str) -> Settings:
    return Settings(
        data_dir=Path("/tmp"),
        workspace_dir=Path("/tmp/workspace"),
        state_dir=Path("/tmp/state"),
        cursor_api_key="",
        model="m",
        mcp_servers={},
        api_provider=provider,
        api_key="k",
    )


class _Bundle:
    tools = [_TOOL]

    def __init__(self, during_tool=None):
        self.during_tool = during_tool
        self.calls = 0

    def original_name(self, name):
        return name

    async def call_tool(self, name, args, **_extra):
        self.calls += 1
        if self.during_tool is not None:
            # The user sends a message while the tool runs; the call itself finishes normally.
            self.during_tool()
            await asyncio.sleep(0)
        return {"content": [{"type": "text", "text": "Kitchen light on"}]}


def _loop_run(provider_name: str, during_tool=None, rounds_with_tools: int = 1):
    """One cloud turn with a tool round; returns (events, request message snapshots, box)."""
    hass = SimpleNamespace(data={})
    live = LiveTurn()
    tap = SteerTap(hass, "chat1", live)
    anthropic = provider_name == "anthropic"
    provider = ApiProvider(None, _settings(provider_name), None)
    snapshots: list[list[dict]] = []

    async def fake_round(_http, _url, _headers, payload):
        snapshots.append(copy.deepcopy(payload["messages"]))
        if len(snapshots) <= rounds_with_tools:
            if anthropic:
                yield "message", [{"type": "tool_use", "id": f"t{len(snapshots)}", "name": "GetLiveContext", "input": {}}]
            else:
                call = {"id": f"c{len(snapshots)}", "type": "function", "function": {"name": "GetLiveContext", "arguments": "{}"}}
                yield "message", {"role": "assistant", "content": None, "tool_calls": [call]}
            return
        yield "text", "Done, kitchen and hall."
        yield "message", [] if anthropic else {"role": "assistant", "content": "Done, kitchen and hall."}

    def add(text):
        steer_box(hass, "chat1", create=True).add(text)

    bundle = _Bundle(during_tool=(lambda: add(during_tool)) if during_tool else None)

    async def collect():
        token = set_tap(tap)
        try:
            if anthropic:
                provider._anthropic_round = fake_round
                gen = provider._anthropic(None, [], "Turn on the kitchen light", bundle, "", [], "en", True)
            else:
                provider._openai_round = fake_round
                gen = provider._openai(None, [], "Turn on the kitchen light", bundle, "", [], "en", True)
            return [event async for event in gen]
        finally:
            reset_tap(token)

    events = asyncio.run(collect())
    return events, snapshots, steer_box(hass, "chat1"), bundle, live


def test_openai_injects_after_the_tool_results() -> None:
    events, snapshots, box, bundle, live = _loop_run("openai", during_tool="Also the hall")
    assert live.steer_kind == "boundary"
    assert bundle.calls == 1
    second = snapshots[1]
    # assistant(tool_calls) -> tool result -> the steered user message, appended at the end.
    assert [m["role"] for m in second[-3:]] == ["assistant", "tool", "user"]
    assert "Kitchen light on" in second[-2]["content"]
    assert second[-1]["content"].endswith("Also the hall")
    # Append only: the first request is an unchanged prefix of the second (prompt cache stays valid).
    assert second[: len(snapshots[0])] == snapshots[0]
    steers = [event for event in events if event["type"] == "steer"]
    assert [(e["state"], e["text"]) for e in steers] == [("injected", "Also the hall")]
    # Nothing aborted: the tool ran, the reply finished.
    assert events[-1] == {"type": "result", "text": "Done, kitchen and hall.", "status": "finished"}
    assert len(box) == 0


def test_anthropic_puts_the_message_after_tool_result_in_the_same_turn() -> None:
    events, snapshots, box, _bundle, _live = _loop_run("anthropic", during_tool="Also the hall")
    second = snapshots[1]
    assert [m["role"] for m in second[-2:]] == ["assistant", "user"]
    blocks = second[-1]["content"]
    # tool_result must directly follow tool_use: it comes first, the text after it, same user turn.
    assert blocks[0]["type"] == "tool_result" and blocks[0]["tool_use_id"] == "t1"
    assert blocks[-1]["type"] == "text" and blocks[-1]["text"].endswith("Also the hall")
    assert second[: len(snapshots[0])] == snapshots[0]
    assert [e["state"] for e in events if e["type"] == "steer"] == ["injected"]
    assert events[-1]["type"] == "result"
    assert len(box) == 0


def test_gemini_keeps_function_responses_one_turn() -> None:
    events, snapshots, _box, _bundle, _live = _loop_run("gemini", during_tool="Also the hall")
    second = snapshots[1]
    assert second[-1]["role"] == "tool"
    assert "Kitchen light on" in second[-1]["content"].split("[Message from the user")[0]
    assert second[-1]["content"].endswith("Also the hall")
    assert [e["state"] for e in events if e["type"] == "steer"] == ["injected"]


def test_message_after_the_last_tool_step_is_left_for_the_queue() -> None:
    # No tool step after the message: the loop never takes it, the turn end queues it.
    events, _snapshots, box, _bundle, live = _loop_run("openai", during_tool=None, rounds_with_tools=0)
    assert live.steer_kind == "boundary"
    assert not [e for e in events if e["type"] == "steer"]
    assert box is None


def test_no_tools_no_steering() -> None:
    provider = ApiProvider(None, _settings("openai"), None)
    hass = SimpleNamespace(data={})
    live = LiveTurn()

    async def fake_round(_http, _url, _headers, payload):
        yield "text", "Hi."
        yield "message", {"role": "assistant", "content": "Hi."}

    class _Empty:
        tools: list = []

        def original_name(self, name):
            return name

    async def collect():
        token = set_tap(SteerTap(hass, "chat1", live))
        try:
            provider._openai_round = fake_round
            return [e async for e in provider._openai(None, [], "Hi", _Empty(), "", [], "en", True)]
        finally:
            reset_tap(token)

    asyncio.run(collect())
    # A reply without tools has no step in between: the page queues the message as before.
    assert live.steer_kind == ""


# --- the whole chat turn: steer view, turn end, claim, reload ---------------------------------------


class _Transport:
    def is_closing(self):
        return False


class _Request(dict):
    headers: dict = {}
    host = "ha:8123"
    scheme = "http"
    transport = _Transport()

    def __init__(self, hass, body=None, **kw):
        super().__init__(**kw)
        self.app = {"hass": hass}
        self._body = body or {}

    async def json(self):
        return self._body


async def _executor(func, *args):
    return func(*args)


class _SteerProvider:
    """A cloud agent: one tool step that waits, then the answer. Takes steers at its boundary."""

    kind = "api"
    allow_internet = False
    check_house = True
    model = "m"
    info = SimpleNamespace(available=True, label="Test", id="agent1")

    def __init__(self, in_tool: asyncio.Event, go_on: asyncio.Event, after_answer: asyncio.Event | None = None):
        self.in_tool = in_tool
        self.go_on = go_on
        self.after_answer = after_answer
        self.seen: list[str] = []

    async def send(self, session, message, on_agent_id, **_kw):
        steer_ready()
        try:
            yield {"type": "tool", "name": "GetLiveContext", "phase": "start", "text": "Calling"}
            self.in_tool.set()
            await self.go_on.wait()
            yield {"type": "tool", "name": "GetLiveContext", "phase": "end", "text": "Done"}
            from custom_components.ai_workspace.steer import steer_event

            for item in take_steers():
                self.seen.append(item.text)
                yield steer_event(item, "injected")
            yield {"type": "text", "delta": "Kitchen and hall are on."}
            if self.after_answer is not None:
                # The final answer is out; no tool step follows.
                self.after_answer.set()
                await asyncio.sleep(0.05)
            yield {"type": "result", "text": "Kitchen and hall are on.", "status": "finished"}
        finally:
            steer_off()


def _env(tmp_path: Path, monkeypatch, provider):
    store = Store(tmp_path / "db.sqlite")
    session = store.create_session("u1", "agent1")
    data = {"providers": {"agent1": provider}, "chat_jobs": set(), "locks": {}, "store": store}
    hass = SimpleNamespace(
        data={DOMAIN: data},
        async_add_executor_job=_executor,
        auth=SimpleNamespace(async_get_user=lambda uid: asyncio.sleep(0, None)),
    )
    data["settings"] = SimpleNamespace(
        change_history=False, model_switcher=False, cross_chat=False, context_window=0, busy_input="steer",
        allow_users=False,
    )
    monkeypatch.setattr(http, "assist_agent_ids", lambda hass_: set())

    async def no_activity(*_a, **_k):
        return {}

    monkeypatch.setattr(http, "_activity_kwargs", no_activity)
    monkeypatch.setattr(http, "_runtime_headers", lambda request_: {})
    written: list[dict] = []

    class _Response:
        async def prepare(self, request):
            return None

        async def write(self, chunk):
            text = chunk.decode() if isinstance(chunk, bytes) else str(chunk)
            for line in text.splitlines():
                if line.startswith("data:"):
                    written.append(json.loads(line[5:]))

    monkeypatch.setattr(http.web, "StreamResponse", lambda **_kw: _Response())
    return store, session, data, hass, written


def _user():
    return SimpleNamespace(id="u1", is_admin=True)


async def _steer(hass, session_id, text):
    view = object.__new__(http.ChatSteerView)
    response = await view.post(_Request(hass, {"message": text}, hass_user=_user()), session_id)
    return json.loads(response.body)


async def _list(hass, session_id):
    view = object.__new__(http.ChatSteerView)
    response = await view.get(_Request(hass, hass_user=_user()), session_id)
    return json.loads(response.body)


async def _start(hass, data, store, session, message="Turn on the kitchen light"):
    lock = data["locks"].setdefault(session.id, asyncio.Lock())
    await lock.acquire()
    view = object.__new__(http.ChatView)
    request = _Request(hass, hass_user=_user())
    return await view._start(request, hass, data, data["settings"], store, "u1", True, session, {}, [], [], message, lock)


def test_chat_turn_takes_the_steer_at_the_tool_boundary(tmp_path: Path, monkeypatch) -> None:
    async def run():
        in_tool, go_on = asyncio.Event(), asyncio.Event()
        provider = _SteerProvider(in_tool, go_on)
        store, session, data, hass, written = _env(tmp_path, monkeypatch, provider)
        task = await _start(hass, data, store, session)
        await asyncio.wait_for(in_tool.wait(), 5)
        answer = await _steer(hass, session.id, "Also the hall")
        assert answer["state"] == "pending"
        # A page reloaded now still sees it waiting.
        listed = await _list(hass, session.id)
        assert listed["steerable"] is True
        assert [(i["text"], i["state"]) for i in listed["items"]] == [("Also the hall", "pending")]
        go_on.set()
        await asyncio.wait_for(task, 5)
        assert provider.seen == ["Also the hall"]
        rows = store.list_messages(session.id)
        # Original question, the steered message (marked), then the one reply: nothing aborted or lost.
        assert [row.role for row in rows] == ["user", "user", "assistant"]
        assert rows[1].content == "Also the hall"
        mark = json.loads(rows[1].events)
        assert [(e["type"], e["id"]) for e in mark] == [("steer", answer["id"])]
        # Where the reply was when it went in: the chat splits the reply there (also after a reload).
        assert set(mark[0]["at"]) >= {"chars", "tools"} and mark[0]["at"]["tools"] >= 1
        assert rows[2].content == "Kitchen and hall are on."
        states = [(e.get("state"), e.get("id")) for e in written if e.get("type") == "steer"]
        assert states == [("pending", answer["id"]), ("injected", answer["id"])]
        assert written[-1]["type"] == "done"
        assert (await _list(hass, session.id))["items"] == []
        store.close()

    asyncio.run(run())


def test_turn_that_ends_first_queues_the_message_exactly_once(tmp_path: Path, monkeypatch) -> None:
    async def run():
        in_tool, go_on, after = asyncio.Event(), asyncio.Event(), asyncio.Event()
        provider = _SteerProvider(in_tool, go_on, after_answer=after)
        store, session, data, hass, written = _env(tmp_path, monkeypatch, provider)
        task = await _start(hass, data, store, session)
        go_on.set()
        await asyncio.wait_for(after.wait(), 5)
        answer = await _steer(hass, session.id, "And the garage?")
        assert answer["state"] == "pending"
        await asyncio.wait_for(task, 5)
        assert provider.seen == []
        rows = store.list_messages(session.id)
        assert [row.role for row in rows] == ["user", "assistant"]
        kinds = [e["type"] for e in written]
        # Queued before "done", so the page sends it next like any queued message.
        assert kinds.index("steer") < kinds.index("done")
        queued = [e for e in written if e.get("type") == "steer" and e.get("state") == "queued"]
        assert [e["id"] for e in queued] == [answer["id"]]
        # It waits in Home Assistant (reload, locked phone) until a page sends it.
        assert [(i["id"], i["state"]) for i in (await _list(hass, session.id))["items"]] == [(answer["id"], "queued")]
        # No running turn: a new steer is queued by the page as before.
        assert (await _steer(hass, session.id, "later")) == {"state": "queue"}

        # The page sends it with its id: claimed once.
        box = steer_box(hass, session.id)
        assert box.claim(answer["id"]) is not None
        assert box.claim(answer["id"]) is None
        store.close()

    asyncio.run(run())


def test_chat_request_with_a_claimed_steer_id_is_refused(tmp_path: Path, monkeypatch) -> None:
    async def run():
        provider = _SteerProvider(asyncio.Event(), asyncio.Event())
        store, session, data, hass, _written = _env(tmp_path, monkeypatch, provider)
        view = object.__new__(http.ChatView)
        request = _Request(hass, {"message": "x", "steer_id": "gone"}, hass_user=_user())
        with pytest.raises(http.web.HTTPGone):
            await view.post(request, session.id)
        # The lock is free again: the chat is not stuck.
        assert not data["locks"].get(session.id, asyncio.Lock()).locked()
        store.close()

    asyncio.run(run())


def test_stopped_turn_keeps_pending_messages_as_queued(tmp_path: Path, monkeypatch) -> None:
    async def run():
        in_tool, go_on = asyncio.Event(), asyncio.Event()
        provider = _SteerProvider(in_tool, go_on)
        store, session, data, hass, _written = _env(tmp_path, monkeypatch, provider)
        task = await _start(hass, data, store, session)
        await asyncio.wait_for(in_tool.wait(), 5)
        answer = await _steer(hass, session.id, "Also the hall")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert live_turn(hass, session.id) is None
        items = (await _list(hass, session.id))["items"]
        assert [(i["id"], i["state"]) for i in items] == [(answer["id"], "queued")]
        store.close()

    asyncio.run(run())


def test_runtime_turn_forwards_and_stores_the_message(tmp_path: Path, monkeypatch) -> None:
    async def run():
        provider = _SteerProvider(asyncio.Event(), asyncio.Event())
        store, session, data, hass, _written = _env(tmp_path, monkeypatch, provider)
        from custom_components.ai_workspace.live_turn import start_turn

        live = start_turn(hass, session.id)
        asked: list[tuple[str, str]] = []

        async def forward(item_id, text):
            asked.append((item_id, text))
            return True

        SteerTap(hass, session.id, live).forward_ready(forward)
        answer = await _steer(hass, session.id, "Use Celsius")
        assert answer["state"] == "injected"
        assert asked == [(answer["id"], "Use Celsius")]
        rows = store.list_messages(session.id)
        assert rows[-1].content == "Use Celsius" and json.loads(rows[-1].events)[0]["type"] == "steer"
        assert (await _list(hass, session.id))["items"] == []

        async def refuse(item_id, text):
            return False

        SteerTap(hass, session.id, live).forward_ready(refuse)
        refused = await _steer(hass, session.id, "Then the hall")
        # The engine could not take it: queued (not dropped, not stored as delivered).
        assert refused["state"] == "queued"
        assert [i["state"] for i in (await _list(hass, session.id))["items"]] == ["queued"]
        assert len(store.list_messages(session.id)) == len(rows)
        store.close()

    asyncio.run(run())


def test_runtime_handover_is_announced_as_forwarding_then_injected(tmp_path: Path, monkeypatch) -> None:
    """The chip says "handed over" (no cancel) while the Runtime is asked, then goes away."""

    async def run():
        provider = _SteerProvider(asyncio.Event(), asyncio.Event())
        store, session, data, hass, _written = _env(tmp_path, monkeypatch, provider)
        from custom_components.ai_workspace.live_turn import start_turn

        live = start_turn(hass, session.id)
        asked, release = asyncio.Event(), asyncio.Event()

        async def forward(item_id, text):
            asked.set()
            await release.wait()
            return True

        SteerTap(hass, session.id, live).forward_ready(forward)
        task = asyncio.ensure_future(_steer(hass, session.id, "Use Celsius"))
        await asyncio.wait_for(asked.wait(), 5)
        listed = (await _list(hass, session.id))["items"]
        assert [i["state"] for i in listed] == ["forwarding"]
        # Handed over: a late cancel cannot take it back (and does no harm).
        view = object.__new__(http.ChatSteerItemView)
        gone = await view.delete(_Request(hass, hass_user=_user()), session.id, listed[0]["id"])
        assert json.loads(gone.body) == {"ok": False}
        release.set()
        answer = await asyncio.wait_for(task, 5)
        assert answer["state"] == "injected"
        states = [(e.get("state"), e.get("id")) for e in live.events if e.get("type") == "steer"]
        assert states == [("forwarding", answer["id"]), ("injected", answer["id"])]
        # A reload after the delivery shows no chip.
        assert (await _list(hass, session.id))["items"] == []
        store.close()

    asyncio.run(run())


def test_runtime_steer_asks_again_with_the_same_id_and_queues_on_old_runtime() -> None:
    class _Resp:
        def __init__(self, status, body):
            self.status = status
            self._body = body

        async def json(self, content_type=None):
            return self._body

        def release(self):
            pass

    class _Http:
        def __init__(self, answers):
            self.answers = list(answers)
            self.bodies: list[dict] = []

        async def post(self, url, json, headers, timeout):
            self.bodies.append(dict(json))
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    async def run(monkeypatch_sleep):
        flaky = _Http([ConnectionError("reset"), _Resp(200, {"state": "injected"})])
        assert await http._runtime_steer(flaky, "http://rt", "c1", "s1", "hi", {}) is True
        assert [b["id"] for b in flaky.bodies] == ["s1", "s1"]
        old = _Http([_Resp(404, {"detail": "Not Found"})])
        assert await http._runtime_steer(old, "http://rt", "c1", "s2", "hi", {}) is False

    async def no_sleep(_s):
        return None

    original = http.asyncio.sleep
    http.asyncio.sleep = no_sleep
    try:
        asyncio.run(run(None))
    finally:
        http.asyncio.sleep = original


# --- setting and UI wiring ---------------------------------------------------------------------------


def test_setting_is_offered_and_translated_everywhere() -> None:
    base = ROOT / "custom_components" / "ai_workspace"
    for path in [base / "strings.json", *sorted((base / "translations").glob("*.json"))]:
        data = json.loads(path.read_text(encoding="utf-8"))
        for top, step in (("config", "user"), ("options", "init")):
            chat = data[top]["step"][step]["sections"]["chat"]
            assert chat["data"]["busy_input"].strip(), path.name
            assert chat["data_description"]["busy_input"].strip(), path.name
        options = data["selector"]["busy_input"]["options"]
        assert set(options) == {"queue", "steer"}, path.name
    from custom_components.ai_workspace.config_flow import _chat_schema
    from custom_components.ai_workspace.const import CONF_BUSY_INPUT

    schema = _chat_schema({})
    keys = {str(key): key for key in schema.schema}
    assert keys[CONF_BUSY_INPUT].default() == "queue"


def test_yaml_accepts_busy_input() -> None:
    from custom_components.ai_workspace.yaml_config import YAML_SCHEMA, options_from_yaml

    conf = YAML_SCHEMA({"busy_input": "Steer"})
    assert options_from_yaml(conf)["busy_input"] == "steer"
    with pytest.raises(Exception):
        YAML_SCHEMA({"busy_input": "interrupt"})


def test_chat_sends_steer_ids_and_follows_steer_events() -> None:
    chat = (ROOT / "custom_components" / "ai_workspace" / "www" / "chat.js").read_text(encoding="utf-8")
    assert "steer_id: queuedTurn?.steerId || undefined" in chat
    assert "steer_id: turn.steerId || undefined" in chat
    assert chat.count('name === "steer"') == 2
    assert "busyMode = busyModeOf(body.busy_input)" in chat
    assert 'event.type !== "steer"' in chat


def test_a_tool_task_cannot_take_the_chat_turns_messages() -> None:
    async def run():
        hass = SimpleNamespace(data={})
        live = LiveTurn()
        tap = SteerTap(hass, "chat1", live)
        token = set_tap(tap)
        try:
            steer_ready()
            steer_box(hass, "chat1", create=True).add("Also the hall")

            async def nested_agent():
                # A tool call's task inherits the context; an agent started there gets nothing.
                steer_off()
                return take_steers()

            assert await asyncio.ensure_future(nested_agent()) == []
            assert live.steer_kind == "boundary"
            assert [item.text for item in take_steers()] == ["Also the hall"]
        finally:
            reset_tap(token)

    asyncio.run(run())

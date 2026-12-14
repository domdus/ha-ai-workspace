"""No notice for a job state the chat's agent already saw itself (1.6.5b5).

Chat "Tailscale-Netze verbinden" (1.6.5b2/b3): the agent started worker job 8c611c5c6d574197,
waited for it in the same turn (agent_job returned the final result) and answered with it. Right
after, the notice "Worker-Job fertig · 8c611c5c ..." started an automatic turn in which the agent
only said "the result is already in my last answer": a wasted turn and a push notification.

Now every job tool result of a turn and every approval card asked inside the turn records a mark
for that chat; such a notice is not created, a queued one is dropped, and the chat's latest reply
is checked once more before a notice turn starts. Events the agent never saw still get exactly
one notice.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.ai_workspace import job_followup as jf

from test_job_followup import _HaStore, _ready, _turns
from test_pending_approvals import _setup

JOB = "8c611c5c6d574197"
D1 = "0bfd20d4" * 8
D2 = "550851fc" * 8


def _bg(status="working", job_id=JOB, digest="", asked="", message=""):
    job = {
        "job_id": job_id,
        "status": status,
        "status_message": message or f"{status}: connecting the tailnets",
        "conversation_id": "chat-1",
        "background": True,
        "waiting_for_approval": status == "input_required",
    }
    if status == "input_required":
        job["approval"] = {"tool": "ssh", "host": "router", "user": "root", "command": "sh -s",
                           "digest": digest, "requested_at": asked}
    return job


def _owner(session):
    return "u1" if session == "chat-1" else ""


def _payload(status="completed", job_id=JOB):
    """What agent-worker's agent_job returns (job_payload), long result included."""
    return {
        "job_id": job_id,
        "status": status,
        "legacy_status": "succeeded" if status == "completed" else status,
        "status_message": f"{status}: done",
        "engine": "claude",
        "workspace": "tailscale",
        "model": None,
        "conversation_id": "chat-1",
        "background": True,
        "task": {"taskId": job_id, "status": status, "statusMessage": "done"},
        "result": "Both tailnets are connected now. " * 40,
    }


def _cut(value, limit=300):
    """The Runtime's tool_detail: one line, at most 300 characters."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# --- reading what a tool result showed --------------------------------------------------------


def test_marks_from_full_and_shortened_results() -> None:
    full = _payload()
    assert jf.marks_in_result(full) == [f"job:{JOB}:completed"]
    # The Runtime's detail: shortened JSON text, no longer parseable as a whole.
    assert jf.marks_in_result(_cut(json.dumps(full, indent=2))) == [f"job:{JOB}:completed"]
    # An MCP result whose text block was dumped whole (escaped quotes).
    mcp = {"content": [{"type": "text", "text": json.dumps(full)}], "isError": False}
    assert jf.marks_in_result(_cut(mcp)) == [f"job:{JOB}:completed"]
    assert jf.marks_in_result(mcp) == [f"job:{JOB}:completed"]
    # Legacy names, failed and cancelled.
    assert jf.marks_in_result({"job_id": JOB, "status": "error"}) == [f"job:{JOB}:failed"]
    assert jf.marks_in_result({"job_id": JOB, "legacy_status": "canceled"}) == [f"job:{JOB}:cancelled"]


def test_running_jobs_and_unknown_digests_give_no_mark() -> None:
    assert jf.marks_in_result(_payload("working")) == []
    assert jf.marks_in_result(_cut(_payload("working"))) == []
    assert jf.marks_in_result("Job started, see agent_job.") == []
    assert jf.marks_in_result({"status": "rejected", "error": "no"}) == []
    # An approval whose digest is cut off: no mark, its notice still goes out.
    waiting = {**_payload("input_required"), "approval": {"digest": D1, "command": "x" * 400}}
    waiting["task"]["statusMessage"] = "y" * 300
    assert jf.marks_in_result(_cut(waiting)) == []
    assert jf.marks_in_result(waiting) == [f"digest:{D1}"]


def test_agent_jobs_list_gives_a_mark_per_job() -> None:
    rows = {"jobs": [_bg("completed"), _bg("working", job_id="other"), _bg("input_required", "j3", D2)]}
    assert jf.marks_in_result(rows) == [f"job:{JOB}:completed", f"digest:{D2}"]


def test_approval_marks_of_cards() -> None:
    assert jf.approval_marks({"worker": {"job_id": JOB, "digest": D1.upper()}}) == [f"digest:{D1}"]
    assert jf.approval_marks({"review": {"digest": D2}}) == [f"digest:{D2}"]
    # Which request it was is unknown: no mark, the notice still goes out.
    assert jf.approval_marks({"worker": {"job_id": JOB}}) == []
    assert jf.approval_marks({"message": "Allow?"}) == []


# --- the rules ----------------------------------------------------------------------------------


def test_observe_skips_what_the_agent_saw_and_keeps_the_rest() -> None:
    seen: dict = {}
    told = {"chat-1": {f"job:{JOB}:completed": 1.0, f"digest:{D1}": 1.0}}
    jf.observe([_bg("working")], seen, _owner, "w", now=1.0, told=told)
    assert jf.observe([_bg("input_required", digest=D1, asked="a")], seen, _owner, "w", now=2.0, told=told) == []
    # A new approval the agent never saw: one notice.
    fresh = jf.observe([_bg("input_required", digest=D2, asked="b")], seen, _owner, "w", now=3.0, told=told)
    assert [n["state"] for n in fresh] == ["input_required"] and jf.notice_mark(fresh[0]) == f"digest:{D2}"
    assert jf.observe([_bg("completed")], seen, _owner, "w", now=4.0, told=told) == []
    assert seen[f"w\n{JOB}"]["key"] == "completed"
    # Marks are per chat: another chat's agent seeing it changes nothing.
    seen2: dict = {}
    jf.observe([_bg("working")], seen2, _owner, "w", now=1.0, told={"chat-2": told["chat-1"]})
    assert len(jf.observe([_bg("completed")], seen2, _owner, "w", now=2.0, told={"chat-2": told["chat-1"]})) == 1


def test_a_queued_notice_is_dropped_once_the_agent_saw_it() -> None:
    seen: dict = {}
    jf.observe([_bg("working")], seen, _owner, "w", now=1.0)
    notices = jf.observe([_bg("completed")], seen, _owner, "w", now=2.0)
    send, keep = jf.ready_notices(notices, seen, 100.0, {f"job:{JOB}:completed": 50.0})
    assert send == [] and keep == []
    send, _keep = jf.ready_notices(notices, seen, 100.0, {f"job:{JOB}:failed": 50.0})
    assert len(send) == 1


def test_told_is_pruned() -> None:
    now = 10 * jf.KEEP_SECONDS
    told = {"a": {"job:x:completed": now - jf.KEEP_SECONDS - 1}, "b": {f"job:{n}:completed": float(n) + now for n in range(jf.MAX_TOLD + 5)}}
    jf.prune_told(told, now)
    assert "a" not in told and len(told["b"]) == jf.MAX_TOLD and "job:0:completed" not in told["b"]


# --- the field case through the poller ------------------------------------------------------


def _clock(monkeypatch, start=1_000_000.0):
    clock = [start]
    monkeypatch.setattr(jf.time, "time", lambda: clock[0])
    return clock


def test_field_case_waited_in_the_turn_no_extra_turn(tmp_path, monkeypatch) -> None:
    """The poller sees the end while the turn still runs; the turn's agent_job result then shows it."""
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    found = _ready(hass)
    started = _turns(monkeypatch)
    clock = _clock(monkeypatch)
    asyncio.run(poller.poll())
    lock = asyncio.Lock()

    async def turn():
        await lock.acquire()
        hass.data["ai_workspace"]["locks"] = {"chat-1": lock}
        client.jobs = [_bg("completed")]
        await poller.poll()
        assert [n["state"] for n in found.pending["chat-1"]] == ["completed"]
        # agent_job (wait_seconds) returns the final result inside the turn.
        found.agent_saw("chat-1", jf.marks_in_result(_cut(_payload())))
        assert found.pending == {}
        lock.release()

    asyncio.run(turn())
    found.turn_ended("chat-1")
    clock[0] += jf.AFTER_TURN_SECONDS + jf.MIN_GAP_SECONDS
    asyncio.run(poller.poll())
    assert started == [] and found.pending == {}
    assert _HaStore.saved["told"]["chat-1"] == {f"job:{JOB}:completed": clock[0] - jf.AFTER_TURN_SECONDS - jf.MIN_GAP_SECONDS}


def test_agent_saw_it_before_the_poller_did(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    found = _ready(hass)
    started = _turns(monkeypatch)
    _clock(monkeypatch)
    asyncio.run(poller.poll())
    found.agent_saw("chat-1", [f"job:{JOB}:completed"])
    client.jobs = [_bg("completed")]
    asyncio.run(poller.poll())
    assert started == [] and found.pending == {}
    assert found.seen[f"worker\n{JOB}"]["key"] == "completed"


def test_an_unseen_end_still_gets_exactly_one_notice(tmp_path, monkeypatch) -> None:
    """The agent saw the job working (and an earlier approval); the end it did not see is told once."""
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    found = _ready(hass)
    started = _turns(monkeypatch)
    clock = _clock(monkeypatch)
    asyncio.run(poller.poll())
    found.agent_saw("chat-1", jf.marks_in_result(_payload("working")) + [f"digest:{D1}"])
    client.jobs = [_bg("completed")]
    asyncio.run(poller.poll())
    clock[0] += jf.MIN_GAP_SECONDS
    asyncio.run(poller.poll())
    assert len(started) == 1 and "abgeschlossen" in started[0][1]


def test_approval_asked_in_the_turn_needs_no_notice(tmp_path, monkeypatch) -> None:
    from custom_components.ai_workspace import approvals

    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    _ready(hass)
    started = _turns(monkeypatch)
    clock = _clock(monkeypatch)
    asyncio.run(poller.poll())
    # The worker asks by elicitation inside the agent's agent_job call: card in the running turn.
    approvals._agent_saw(hass, "chat-1", {"review": {"digest": D1}})
    client.jobs = [_bg("input_required", digest=D1, asked="a")]
    asyncio.run(poller.poll())
    clock[0] += jf.APPROVAL_SETTLE_SECONDS + jf.MIN_GAP_SECONDS
    asyncio.run(poller.poll())
    assert started == []
    # The next approval of the same job, asked while no turn runs: one notice.
    client.jobs = [_bg("working")]
    asyncio.run(poller.poll())
    client.jobs = [_bg("input_required", digest=D2, asked="b")]
    asyncio.run(poller.poll())
    clock[0] += jf.APPROVAL_SETTLE_SECONDS + jf.MIN_GAP_SECONDS
    asyncio.run(poller.poll())
    assert len(started) == 1 and "wartet auf Freigabe" in started[0][1]


def test_runtime_card_marks_only_inside_a_running_turn(tmp_path, monkeypatch) -> None:
    pytest.importorskip("aiohttp")
    from custom_components.ai_workspace import approvals

    marked = []
    monkeypatch.setattr(approvals, "_agent_saw", lambda hass, session_id, card: marked.append((session_id, card)))

    async def nothing(*_a, **_k):
        return {}

    monkeypatch.setattr(approvals, "_announce", nothing)
    monkeypatch.setattr(approvals, "_close_twins", nothing)
    store, hass, *_rest = _setup(tmp_path, monkeypatch, [])
    hass.data.setdefault("ai_workspace", {})["store"] = store
    who = SimpleNamespace(session_id="chat-1", user_id="u1")
    monkeypatch.setattr(approvals, "_caller", lambda request: (hass, who))
    body = {"event": "open", "id": "r1", "kind": "worker", "key": "k1", "message": "Allow?",
            "worker": {"job_id": JOB, "host": "router", "digest": D1}}

    class _Request:
        async def json(self):
            return dict(body)

    view = approvals.ApprovalCallbackView()
    view.json = lambda payload, **_kw: payload
    live = [None]
    monkeypatch.setattr(approvals, "live_turn", lambda hass_, sid: live[0])

    async def executor(func, *args):
        return func(*args)

    hass.async_add_executor_job = executor
    asyncio.run(view.post(_Request()))
    assert marked == []
    live[0] = object()
    body["id"] = "r2"
    asyncio.run(view.post(_Request()))
    assert [sid for sid, _card in marked] == ["chat-1"] and marked[0][1]["worker"]["digest"] == D1


def test_last_reply_with_the_result_stops_the_notice(tmp_path, monkeypatch) -> None:
    """Marks lost (or never recorded) but stored with the latest reply: still no notice turn."""
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    hass.data["ai_workspace"]["store"] = store
    found = _ready(hass)
    started = _turns(monkeypatch)
    clock = _clock(monkeypatch)
    asyncio.run(poller.poll())
    store.add_message("chat-1", "user", "Verbinde die Tailscale-Netze", "[]")
    tools = [{"name": "mcp__worker__agent_job", "phase": "end", "text": "Finished", "jobs": [f"job:{JOB}:completed"]}]
    store.add_message("chat-1", "assistant", "Beide Tailnets sind verbunden.", json.dumps(tools))
    found.told = {}
    client.jobs = [_bg("completed")]
    asyncio.run(poller.poll())
    clock[0] += jf.MIN_GAP_SECONDS
    asyncio.run(poller.poll())
    assert started == [] and found.pending == {}
    # A user message after that reply: the latest message is no reply, the check does not apply.
    client.jobs = [_bg("working", job_id="j2")]
    asyncio.run(poller.poll())
    store.add_message("chat-1", "user", "Und jetzt?", "[]")
    client.jobs = [_bg("completed", job_id="j2")]
    asyncio.run(poller.poll())
    clock[0] += jf.MIN_GAP_SECONDS
    asyncio.run(poller.poll())
    assert len(started) == 1


def test_told_survives_a_restart(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    saved = {"seen": {f"worker\n{JOB}": {"key": "working", "session": "chat-1", "at": time.time()}},
             "told": {"chat-1": {f"job:{JOB}:completed": time.time()}}}
    found = jf.followups(hass)
    # A turn recorded a mark before the first poll loaded the file: both are kept.
    found.agent_saw("chat-1", [f"digest:{D1}"])
    found._store = None
    monkeypatch.setattr("homeassistant.helpers.storage.Store", lambda *_a: _HaStore(saved), raising=False)
    asyncio.run(found.load())
    assert set(found.told["chat-1"]) == {f"job:{JOB}:completed", f"digest:{D1}"}
    hass.config = SimpleNamespace(language="de")
    started = _turns(monkeypatch)
    client.jobs = [_bg("completed")]
    asyncio.run(poller.poll())
    assert started == [] and found.pending == {}


# --- the chat turn records what its tools showed ------------------------------------------------

http = pytest.importorskip("custom_components.ai_workspace.http")


def test_turn_loop_reads_job_tool_results() -> None:
    from custom_components.ai_workspace.const import DOMAIN

    hass = SimpleNamespace(data={DOMAIN: {}})
    calls: set[str] = set()
    start = {"type": "tool", "name": "mcp__worker__agent_job", "phase": "start", "id": "t1", "detail": '{"job_id": "x"}'}
    assert http._jobs_seen_in(hass, "chat-1", start, calls) == [] and calls == {"t1"}
    end = {"type": "tool", "name": "tool", "phase": "end", "id": "t1", "detail": _cut(_payload())}
    assert http._jobs_seen_in(hass, "chat-1", end, calls) == [f"job:{JOB}:completed"]
    # Another tool's result that happens to look like a job: ignored.
    other = {"type": "tool", "name": "tool", "phase": "end", "id": "t2", "detail": _cut(_payload(job_id="zz"))}
    assert http._jobs_seen_in(hass, "chat-1", other, calls) == []
    # An agent in Home Assistant hands the marks over itself.
    api = {"type": "tool", "name": "worker_agent_jobs", "phase": "end", "jobs": [f"digest:{D1}"]}
    assert http._jobs_seen_in(hass, "chat-1", api, calls) == [f"digest:{D1}"]
    assert set(jf.followups(hass).told["chat-1"]) == {f"job:{JOB}:completed", f"digest:{D1}"}


def test_api_agent_tool_end_carries_the_marks() -> None:
    from custom_components.ai_workspace.api_provider import job_marks_of, tool_end_event

    result = {"content": [{"type": "text", "text": json.dumps(_payload())}], "structuredContent": _payload()}
    marks = job_marks_of("agent_job", result)
    assert marks == [f"job:{JOB}:completed"]
    assert job_marks_of("ha_get_state", result) == []
    assert tool_end_event("w__agent_job", "agent_job", None, False, marks)["jobs"] == marks
    assert "jobs" not in tool_end_event("x", "x", None, False)


class _JobAgent:
    kind = "api"
    allow_internet = False
    check_house = True
    model = "m"
    info = SimpleNamespace(available=True, label="Test", id="agent1")

    async def send(self, session, message, on_agent_id, **kw):
        yield {"type": "tool", "name": "mcp__worker__agent_job", "phase": "start", "text": "Calling", "id": "t1",
               "detail": json.dumps({"job_id": JOB, "wait_seconds": 600})}
        yield {"type": "tool", "name": "tool", "phase": "end", "text": "Finished", "id": "t1",
               "detail": _cut({"content": [{"type": "text", "text": json.dumps(_payload())}]})}
        yield {"type": "text", "delta": "Beide Tailnets sind verbunden."}
        yield {"type": "result", "text": "Beide Tailnets sind verbunden.", "status": "finished"}


async def _executor(func, *args):
    return func(*args)


def test_a_turn_stores_the_marks_with_its_reply(tmp_path: Path, monkeypatch) -> None:
    from custom_components.ai_workspace.const import DOMAIN
    from custom_components.ai_workspace.live_turn import live_turn
    from custom_components.ai_workspace.store import Store

    async def run():
        store = Store(tmp_path / "db.sqlite")
        session = store.create_session("u1", "agent1")
        data = {"providers": {"agent1": _JobAgent()}, "chat_jobs": set(), "locks": {}, "store": store}
        data["settings"] = SimpleNamespace(
            change_history=False, model_switcher=False, cross_chat=True, context_window=0, busy_input="queue",
            allow_users=False,
        )
        user = SimpleNamespace(id="u1", is_admin=True, is_active=True, name="Dom", refresh_tokens={})

        async def get_user(_uid):
            return user

        hass = SimpleNamespace(
            data={DOMAIN: data},
            async_add_executor_job=_executor,
            auth=SimpleNamespace(async_get_user=get_user),
            config=SimpleNamespace(language="de", external_url="https://ha.example", internal_url=None),
        )
        monkeypatch.setattr(http, "assist_agent_ids", lambda hass_: set())

        async def no_activity(*_a, **_k):
            return {}

        monkeypatch.setattr(http, "_activity_kwargs", no_activity)

        class _Response:
            async def prepare(self, request):
                raise AssertionError("no page")

            async def write(self, chunk):
                raise AssertionError("no page")

        monkeypatch.setattr(http.web, "StreamResponse", lambda **_kw: _Response())
        notice = jf.notice_event([{"job_id": "other", "state": "completed", "text": "ok", "target": ""}], "de")
        assert await http.start_notice_turn(hass, session.id, "[Worker-Job other abgeschlossen]", notice) is True
        turn = live_turn(hass, session.id)
        so_far, queue = turn.follow()
        await asyncio.wait_for(asyncio.gather(*data["chat_jobs"]), 5)
        followed = list(so_far)
        while not queue.empty():
            event = queue.get_nowait()
            if event is not None:
                followed.append(event)
        reply = store.list_messages(session.id)[-1]
        assert reply.role == "assistant"
        assert jf.marks_of_events(reply.events) == {f"job:{JOB}:completed"}
        assert set(jf.followups(hass).told[session.id]) == {f"job:{JOB}:completed"}
        # The page never gets the detail or the marks.
        assert all("jobs" not in e and "detail" not in e for e in followed if e.get("type") == "tool")
        store.close()

    asyncio.run(run())

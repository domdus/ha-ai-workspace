"""Background worker jobs report back by themselves (1.6.4b7).

Chat "Eigene Domain" started job 115cc5e5b7f14cba with agent_run background=true; it asked for four
router approvals in a row and the user had to write "Status" after every one and once more at the
end. Now the approvals poller hands every agent_jobs answer to job_followup.py: a background job of
one of our chats that ends, or waits for a new approval, starts one short automatic turn in that
chat (queued while a turn runs there), at most once per (job, state/digest), and nothing is
replayed after a restart.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.ai_workspace import job_followup as jf

from test_pending_approvals import _setup

JOB = "115cc5e5b7f14cba"
D1 = "0bfd20d4" * 8
D2 = "550851fc" * 8


def _bg(status="working", job_id=JOB, conversation="chat-1", digest="", asked="", message=""):
    job = {
        "job_id": job_id,
        "status": status,
        "status_message": message or f"{status}: running the router change",
        "conversation_id": conversation,
        "background": True,
        "waiting_for_approval": status == "input_required",
    }
    if status == "input_required":
        job["approval"] = {
            "tool": "ssh",
            "host": "router",
            "user": "root",
            "command": "sh -s",
            "digest": digest,
            "requested_at": asked,
            "expires_in": 840,
        }
    return job


def _owner(session):
    return "u1" if session == "chat-1" else ""


# --- pure rules -------------------------------------------------------------------------------


def test_a_finished_background_job_gives_one_notice() -> None:
    seen: dict = {}
    assert jf.observe([_bg("working")], seen, _owner, "worker", now=1.0) == []
    notices = jf.observe([_bg("completed", message="completed: domain set up")], seen, _owner, "worker", now=2.0)
    assert [(n["job_id"], n["session"], n["state"], n["text"]) for n in notices] == [
        (JOB, "chat-1", "completed", "domain set up")
    ]
    # The same answer again (next poll): nothing new.
    assert jf.observe([_bg("completed")], seen, _owner, "worker", now=3.0) == []


def test_every_new_approval_digest_gives_a_notice_once() -> None:
    seen: dict = {}
    first = jf.observe([_bg("input_required", digest=D1, asked="04:48")], seen, _owner, "worker", now=1.0)
    assert [n["state"] for n in first] == ["input_required"]
    assert first[0]["target"] == "ssh root@router sh -s"
    assert jf.observe([_bg("input_required", digest=D1, asked="04:48")], seen, _owner, "worker", now=2.0) == []
    assert jf.observe([_bg("working")], seen, _owner, "worker", now=3.0) == []
    again = jf.observe([_bg("input_required", digest=D2, asked="04:55")], seen, _owner, "worker", now=4.0)
    assert len(again) == 1 and again[0]["key"] != first[0]["key"]
    # The same command asked again later is a new request too.
    jf.observe([_bg("working")], seen, _owner, "worker", now=5.0)
    third = jf.observe([_bg("input_required", digest=D2, asked="05:01")], seen, _owner, "worker", now=6.0)
    assert len(third) == 1


def test_only_background_jobs_of_our_chats() -> None:
    seen: dict = {}
    foreground = {**_bg("working"), "background": False}
    other = _bg("working", job_id="j2", conversation="not-ours")
    no_chat = {**_bg("working", job_id="j3"), "conversation_id": ""}
    jf.observe([foreground, other, no_chat], seen, _owner, "worker", now=1.0)
    done = [
        {**_bg("completed"), "background": False},
        _bg("completed", job_id="j2", conversation="not-ours"),
        {**_bg("completed", job_id="j3"), "conversation_id": ""},
    ]
    assert jf.observe(done, seen, _owner, "worker", now=2.0) == []
    assert seen == {}


def test_an_end_never_seen_happen_is_not_replayed() -> None:
    # First look after an update (or at old jobs): finished ones stay quiet.
    seen: dict = {}
    assert jf.observe([_bg("completed"), _bg("failed", job_id="j2")], seen, _owner, "worker", now=1.0) == []
    assert set(seen) == {f"worker\n{JOB}", "worker\nj2"}


def test_failed_and_cancelled_and_legacy_names() -> None:
    seen: dict = {}
    jf.observe([_bg("running"), _bg("running", job_id="j2")], seen, _owner, "w", now=1.0)
    out = jf.observe([_bg("error"), _bg("cancelled", job_id="j2")], seen, _owner, "w", now=2.0)
    assert sorted(n["state"] for n in out) == ["cancelled", "failed"]
    seen = {}
    jf.observe([_bg("running")], seen, _owner, "w", now=1.0)
    assert [n["state"] for n in jf.observe([_bg("succeeded")], seen, _owner, "w", now=2.0)] == ["completed"]


def test_notice_text_in_german_and_english() -> None:
    done = {"job_id": JOB, "state": "completed", "text": "domain set up", "target": ""}
    ask = {"job_id": JOB, "state": "input_required", "text": "x", "target": "ssh root@router sh -s"}
    assert jf.notice_line(done, "de") == "[Worker-Job 115cc5e5 abgeschlossen: domain set up]"
    assert jf.notice_line(ask, "de-DE") == "[Worker-Job 115cc5e5 wartet auf Freigabe: ssh root@router sh -s]"
    assert jf.notice_line(done, "en") == "[Worker job 115cc5e5 completed: domain set up]"
    assert jf.notice_line(done, "fr").startswith("[Worker job 115cc5e5 completed")
    message = jf.notice_message([ask], "de")
    assert message.startswith("[Worker-Job 115cc5e5 wartet auf Freigabe")
    assert "nicht vom Benutzer" in message and "'Status'" in message
    event = jf.notice_event([done, ask], "en")
    assert event["type"] == "job_notice"
    assert [(j["job_id"], j["state"]) for j in event["jobs"]] == [(JOB, "completed"), (JOB, "input_required")]
    assert event["jobs"][0]["text"] == "Worker job 115cc5e5 completed: domain set up"


def test_queue_keeps_the_newest_notice_of_a_job() -> None:
    pending: dict = {}
    seen: dict = {}
    jf.observe([_bg("working")], seen, _owner, "w", now=1.0)
    jf.queue_notices(pending, jf.observe([_bg("input_required", digest=D1, asked="a")], seen, _owner, "w", now=2.0))
    jf.queue_notices(pending, jf.observe([_bg("completed")], seen, _owner, "w", now=3.0))
    assert [n["state"] for n in pending["chat-1"]] == ["completed"]


def test_answered_approval_needs_no_notice_and_approval_waits_a_moment() -> None:
    seen: dict = {}
    notices = jf.observe([_bg("input_required", digest=D1, asked="a")], seen, _owner, "w", now=100.0)
    send, keep = jf.ready_notices(notices, seen, now=101.0)
    assert send == [] and len(keep) == 1
    send, keep = jf.ready_notices(notices, seen, now=100.0 + jf.APPROVAL_SETTLE_SECONDS)
    assert len(send) == 1
    # The user allowed it on the card before the notice went out: dropped.
    jf.observe([_bg("working")], seen, _owner, "w", now=105.0)
    assert jf.ready_notices(notices, seen, now=200.0) == ([], [])


def test_old_notices_expire() -> None:
    seen: dict = {}
    jf.observe([_bg("working")], seen, _owner, "w", now=1.0)
    notices = jf.observe([_bg("completed")], seen, _owner, "w", now=2.0)
    assert jf.ready_notices(notices, seen, now=2.0 + jf.NOTICE_TTL + 1) == ([], [])


def test_when_a_chat_may_get_an_automatic_turn() -> None:
    now = 10_000.0
    assert jf.chat_may_start(busy=False, now=now)
    assert not jf.chat_may_start(busy=True, now=now)
    # A turn just ended: a prompt the page queued goes first.
    assert not jf.chat_may_start(busy=False, now=now, ended_at=now - 2)
    assert jf.chat_may_start(busy=False, now=now, ended_at=now - jf.AFTER_TURN_SECONDS - 1)
    # A steer message waits for a page; after a while it no longer blocks.
    assert not jf.chat_may_start(busy=False, now=now, steer_waiting_since=now - 5)
    assert jf.chat_may_start(busy=False, now=now, steer_waiting_since=now - jf.STEER_WAIT_SECONDS - 1)
    # Debounce and an hourly cap.
    assert not jf.chat_may_start(busy=False, now=now, recent_auto=[now - 3])
    many = [now - 60 * (i + 1) for i in range(jf.MAX_PER_HOUR)]
    assert not jf.chat_may_start(busy=False, now=now, recent_auto=many)
    assert jf.chat_may_start(busy=False, now=now, recent_auto=[now - 4000] * 30)


def test_prune_forgets_old_jobs() -> None:
    now = 100 * 24 * 3600.0
    seen = {"a": {"key": "completed", "at": now - jf.KEEP_SECONDS - 1}, "b": {"key": "working", "at": now - 60}}
    jf.prune(seen, now=now)
    assert set(seen) == {"b"}


# --- through the poller -----------------------------------------------------------------------


class _HaStore:
    """Home Assistant's storage helper, in memory."""

    saved: dict = {}

    def __init__(self, data=None):
        self.data = data

    async def async_load(self):
        return self.data

    def async_delay_save(self, fn, _delay):
        _HaStore.saved = json.loads(json.dumps(fn()))


def _ready(hass, data=None):
    found = jf.followups(hass)
    found._store = _HaStore(data)
    found.seen = dict((data or {}).get("seen") or {})
    found.pending = dict((data or {}).get("pending") or {})
    found.loaded = True
    hass.config = SimpleNamespace(language="de")
    return found


def _turns(monkeypatch):
    started = []

    async def start(hass, session_id, message, notice):
        started.append((session_id, message, notice))
        return True

    from custom_components.ai_workspace import http

    monkeypatch.setattr(http, "start_notice_turn", start)
    return started


def test_poller_starts_one_turn_when_the_job_ends(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    found = _ready(hass)
    started = _turns(monkeypatch)
    asyncio.run(poller.poll())
    assert started == []
    client.jobs = [_bg("completed", message="completed: domain set up")]
    asyncio.run(poller.poll())
    assert len(started) == 1
    session_id, message, notice = started[0]
    assert session_id == "chat-1"
    assert message.startswith("[Worker-Job 115cc5e5 abgeschlossen: domain set up]")
    assert notice["type"] == "job_notice" and notice["jobs"][0]["state"] == "completed"
    asyncio.run(poller.poll())
    assert len(started) == 1
    assert found.pending == {}
    # What was seen is stored for the next start of Home Assistant.
    assert _HaStore.saved["seen"][f"worker\n{JOB}"]["key"] == "completed"


def test_four_router_approvals_each_get_one_notice(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    _ready(hass)
    started = _turns(monkeypatch)
    clock = [1_000_000.0]
    monkeypatch.setattr(jf.time, "time", lambda: clock[0])
    asyncio.run(poller.poll())
    for n, digest in enumerate((D1, D2, "aa" * 32, "bb" * 32)):
        client.jobs = [_bg("input_required", digest=digest, asked=f"05:0{n}")]
        asyncio.run(poller.poll())
        clock[0] += jf.APPROVAL_SETTLE_SECONDS + jf.MIN_GAP_SECONDS
        asyncio.run(poller.poll())
        assert len(started) == n + 1
        assert "wartet auf Freigabe: ssh root@router sh -s" in started[-1][1]
        client.jobs = [_bg("working")]
        asyncio.run(poller.poll())
        clock[0] += jf.MIN_GAP_SECONDS
    client.jobs = [_bg("completed")]
    asyncio.run(poller.poll())
    assert len(started) == 5 and "abgeschlossen" in started[-1][1]
    # The approval cards are still there as before (one per request).
    assert all(json.loads(row["card"])["worker"]["job_id"] == JOB for row in store.open_approvals())


def test_a_running_turn_is_not_interrupted(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    found = _ready(hass)
    started = _turns(monkeypatch)
    clock = [5_000.0]
    monkeypatch.setattr(jf.time, "time", lambda: clock[0])
    asyncio.run(poller.poll())
    lock = asyncio.Lock()

    async def busy_poll():
        await lock.acquire()
        hass.data["ai_workspace"]["locks"] = {"chat-1": lock}
        client.jobs = [_bg("completed")]
        await poller.poll()

    asyncio.run(busy_poll())
    assert started == [] and [n["state"] for n in found.pending["chat-1"]] == ["completed"]
    assert poller._live_seen  # keeps polling until it went out
    # The turn ends; the notice waits a moment for a prompt the page queued, then goes out.
    lock.release()
    found.turn_ended("chat-1")
    asyncio.run(poller.poll())
    assert started == []
    clock[0] += jf.AFTER_TURN_SECONDS + 1
    asyncio.run(poller.poll())
    assert len(started) == 1 and found.pending == {}


def test_restart_does_not_replay(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("input_required", digest=D1, asked="a")])
    saved = {"seen": {f"worker\n{JOB}": {"key": f"input_required:{D1}:a", "session": "chat-1", "at": time.time()}}}
    found = _ready(hass, saved)
    started = _turns(monkeypatch)
    assert found.has_live()
    asyncio.run(poller.poll())
    assert started == [] and found.pending == {}


def test_option_off_sends_nothing_but_remembers(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    hass.data["ai_workspace"]["settings"].job_followup = False
    try:
        found = _ready(hass)
        started = _turns(monkeypatch)
        asyncio.run(poller.poll())
        client.jobs = [_bg("completed")]
        asyncio.run(poller.poll())
        assert started == [] and found.pending == {}
        assert found.seen[f"worker\n{JOB}"]["key"] == "completed"
    finally:
        del hass.data["ai_workspace"]["settings"].job_followup


def test_a_deleted_chat_drops_its_notices(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working")])
    found = _ready(hass)
    from custom_components.ai_workspace import http

    async def gone(*_a):
        return None

    monkeypatch.setattr(http, "start_notice_turn", gone)
    asyncio.run(poller.poll())
    client.jobs = [_bg("completed")]
    asyncio.run(poller.poll())
    assert found.pending == {}


def test_turn_ended_reaches_the_followups(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [])
    found = _ready(hass)

    async def run():
        poller.turn_ended("chat-1")
        await asyncio.gather(*hass.tasks)

    asyncio.run(run())
    assert found._ended["chat-1"] > 0


# --- the automatic turn itself ----------------------------------------------------------------

http = pytest.importorskip("custom_components.ai_workspace.http")


class _Agent:
    kind = "api"
    allow_internet = False
    check_house = True
    model = "m"
    info = SimpleNamespace(available=True, label="Test", id="agent1")

    def __init__(self):
        self.messages = []

    async def send(self, session, message, on_agent_id, **kw):
        self.messages.append((message, kw.get("frontend_origin")))
        yield {"type": "text", "delta": "Die Domain ist eingerichtet."}
        yield {"type": "result", "text": "Die Domain ist eingerichtet.", "status": "finished"}


async def _executor(func, *args):
    return func(*args)


def test_start_notice_turn_runs_without_a_page(tmp_path: Path, monkeypatch) -> None:
    from custom_components.ai_workspace.const import DOMAIN
    from custom_components.ai_workspace.live_turn import live_turn
    from custom_components.ai_workspace.store import Store

    async def run():
        store = Store(tmp_path / "db.sqlite")
        session = store.create_session("u1", "agent1")
        store.rename_session("u1", session.id, "Eigene Domain")
        agent = _Agent()
        data = {"providers": {"agent1": agent}, "chat_jobs": set(), "locks": {}, "store": store}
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
                raise AssertionError("no page to answer")

            async def write(self, chunk):
                raise AssertionError("no page to answer")

        monkeypatch.setattr(http.web, "StreamResponse", lambda **_kw: _Response())
        notice = jf.notice_event([{"job_id": JOB, "state": "completed", "text": "ok", "target": ""}], "de")
        message = "[Worker-Job 115cc5e5 abgeschlossen: ok]"
        followed = []
        assert await http.start_notice_turn(hass, session.id, message, notice) is True
        turn = live_turn(hass, session.id)
        assert turn is not None
        so_far, queue = turn.follow()
        followed.extend(so_far)
        # A second notice while it runs: not started (it waits in the queue instead).
        assert await http.start_notice_turn(hass, session.id, message, notice) is False
        await asyncio.wait_for(asyncio.gather(*data["chat_jobs"]), 5)
        while not queue.empty():
            event = queue.get_nowait()
            if event is not None:
                followed.append(event)
        rows = store.list_messages(session.id)
        assert [row.role for row in rows] == ["user", "assistant"]
        assert rows[0].content == message
        assert [e["type"] for e in json.loads(rows[0].events)] == ["job_notice"]
        assert rows[1].content == "Die Domain ist eingerichtet."
        assert agent.messages == [(message, "https://ha.example")]
        # The chat title stays; the lock is free again.
        assert store.get_session("u1", session.id).title == "Eigene Domain"
        lock = data["locks"].get(session.id)
        assert lock is None or not lock.locked()
        assert followed and followed[0]["type"] == "job_notice"
        # A chat that no longer exists: None (its notices are dropped).
        assert await http.start_notice_turn(hass, "gone", message, notice) is None
        store.close()

    asyncio.run(run())


def test_prompt_tells_the_agent_results_arrive_by_themselves() -> None:
    from custom_components.ai_workspace.const import WORKER_JOB_RULES, workspace_system_prompt

    def settings(**kw):
        return SimpleNamespace(system_prompt="", house_map=False, notes=False, **kw)

    assert "do not tell the user to write 'Status'" in WORKER_JOB_RULES
    assert WORKER_JOB_RULES in workspace_system_prompt(settings(), admin=True)
    assert WORKER_JOB_RULES in workspace_system_prompt(settings(job_followup=True), admin=True)
    assert WORKER_JOB_RULES not in workspace_system_prompt(settings(job_followup=False), admin=True)
    assert WORKER_JOB_RULES not in workspace_system_prompt(settings(), admin=False)

    from app import prompt

    assert "Never tell the user to write 'Status'" in prompt.CURSOR_IDENTITY

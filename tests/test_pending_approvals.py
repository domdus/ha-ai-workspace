"""Pending approvals independent of the chat turn: worker jobs found through agent_jobs.

A job that waits for an approval after the agent's turn ended (no open tool call, so no
elicitation) gets a card in its chat, or in the global list; Allow/Deny call agent_approve with
the digest; one card per approval; answered or no longer waiting closes it everywhere.
"""

import asyncio
import json

from custom_components.ai_workspace import pending_approvals as pa
from custom_components.ai_workspace.store import Store

D = "ab" * 32
APPROVE_SCHEMA = {
    "type": "object",
    "properties": {
        "job_id": {"type": "string"},
        "approve": {"type": "boolean"},
        "digest": {"type": "string"},
        "scope": {"type": "string", "enum": ["once", "job_host"]},
    },
    "required": ["job_id", "approve"],
}


def _job(job_id="j1", conversation="chat-1", digest=D, waiting=True):
    return {
        "job_id": job_id,
        "status": "input_required",
        "waiting_for_approval": waiting,
        "conversation_id": conversation,
        "approval": {
            "tool": "ssh",
            "host": "proxmox",
            "user": "root",
            "command": "bash -s",
            "script": "echo hi\n",
            "stdin": {"kind": "script", "lines": 1, "bytes": 8, "sha256": "cd" * 32},
            "digest": digest,
            "expires_in": 840,
        },
    }


def _jobs_result(*jobs):
    return {"content": [{"type": "text", "text": json.dumps({"jobs": list(jobs)})}]}


class _Client:
    def __init__(self, jobs):
        self.jobs = list(jobs)
        self.calls = []

    async def call_tool(self, name, arguments=None, **kwargs):
        self.calls.append((name, arguments, kwargs))
        if name == "agent_jobs":
            return _jobs_result(*self.jobs)
        return {"content": [{"type": "text", "text": '{"ok": true}'}]}


class _Bus:
    def __init__(self):
        self.fired = []

    def async_fire(self, name, data):
        self.fired.append((name, data))


class _Settings:
    mcp_servers = {"worker": {"type": "http", "url": "http://worker:8080/mcp", "tool_timeout_sec": 30}}
    approval_notify = "off"


class _Hass:
    def __init__(self, store):
        self.data = {"ai_workspace": {"store": store, "settings": _Settings()}}
        self.bus = _Bus()
        self.tasks = []

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)

    def async_create_task(self, coro):
        return asyncio.ensure_future(coro)

    def async_create_background_task(self, coro, name):
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        return task


def _setup(tmp_path, monkeypatch, jobs):
    store = Store(tmp_path / "s.sqlite")
    store.create_session("u1", "claude", "chat-1")
    hass = _Hass(store)
    poller = pa.PendingApprovals(hass)
    client = _Client(jobs)
    conn = pa._Connection()
    conn.client = client
    conn.tools = {"agent_jobs": {"name": "agent_jobs"}, "agent_approve": {"name": "agent_approve", "inputSchema": APPROVE_SCHEMA}}

    async def connection(name, cfg):
        return conn

    monkeypatch.setattr(poller, "_connection", connection)
    shown = []
    from custom_components.ai_workspace import approvals

    monkeypatch.setattr(approvals, "publish", lambda hass, session_id, card: shown.append((session_id, card)))
    return store, hass, poller, client, shown


def test_polling_finds_a_pending_approval_after_the_turn_ended(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, shown = _setup(tmp_path, monkeypatch, [_job()])

    async def run():
        poller.turn_ended()
        await asyncio.gather(*hass.tasks)

    asyncio.run(run())
    assert client.calls[0][0] == "agent_jobs"
    assert client.calls[0][2]["timeout"] == 30.0
    rows = store.open_approvals()
    assert len(rows) == 1 and rows[0]["session_id"] == "chat-1" and rows[0]["user_id"] == "u1"
    assert rows[0]["kind"] == "pending"
    card = json.loads(rows[0]["card"])
    assert card["worker"]["host"] == "proxmox" and card["worker"]["digest"] == D
    assert card["scopes"] == ["once", "job_host"]
    assert [b["kind"] for b in card["review"]["blocks"]][:2] == ["command", "script"]
    assert 800 < rows[0]["expires_at"] - __import__("time").time() <= 840
    assert hass.bus.fired[0][0] == "ai_workspace_approval"
    assert shown and shown[0][0] == "chat-1"


def test_a_job_of_no_known_chat_goes_to_the_global_list(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_job("j9", conversation="elsewhere")])
    asyncio.run(poller.poll())
    row = store.open_approvals()[0]
    assert row["session_id"] == "" and row["user_id"] == ""
    # Chat vs global placement: the chat's user sees chat cards; admins see global ones.
    store.save_approval("x1", "chat-1", "u1", "elicitation", "{}", "k", 9e9)
    rows = store.open_approvals()
    assert [r["id"] for r in pa.placed(rows, "u1", admin=False)] == ["x1"]
    assert {r["id"] for r in pa.placed(rows, "u1", admin=True)} == {"x1", row["id"]}
    assert [r["id"] for r in pa.placed(rows, "u2", admin=True)] == [row["id"]]


def test_one_card_with_an_elicitation_of_the_same_approval(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_job()])
    card = {"message": "Allow?", "review": {"digest": D, "blocks": []}}
    store.save_approval("e1", "chat-1", "u1", "elicitation", json.dumps(card), "key", 9e9)
    asyncio.run(poller.poll())
    assert [r["id"] for r in store.open_approvals()] == ["e1"]
    # Polled first, elicitation later: the polled card closes as merged.
    store.close_approval("e1", "cancel")
    asyncio.run(poller.poll())
    polled = store.open_approvals()[0]
    store.save_approval("e2", "chat-1", "u1", "elicitation", json.dumps(card), "key", 9e9)
    closed = pa.close_twins(store, card, "e2", "merged")
    assert closed == [(polled["id"], "chat-1")]
    assert [r["id"] for r in store.open_approvals()] == ["e2"]


def test_allow_calls_agent_approve_with_the_digest_and_the_card_goes(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, shown = _setup(tmp_path, monkeypatch, [_job()])
    asyncio.run(poller.poll())
    row = store.open_approvals()[0]

    async def run():
        result = await poller.answer(row["answer_key"], True, D, "job_host")
        await asyncio.gather(*hass.tasks)
        return result

    client.jobs = []  # the worker runs the job: it waits no more
    assert asyncio.run(run()) == {"status": "answered"}
    name, args, _kw = next(call for call in client.calls if call[0] == "agent_approve")
    assert args == {"job_id": "j1", "approve": True, "digest": D, "scope": "job_host"}
    # The next poll (right after the answer) closes the card everywhere.
    assert store.open_approvals() == []
    assert any(card.get("status") == "resolved" for _sid, card in shown)


def test_deny_and_older_schemas() -> None:
    assert pa.approve_arguments(APPROVE_SCHEMA, "j1", False, D, "job_host") == {"job_id": "j1", "approve": False, "digest": D}
    schema = {"type": "object", "properties": {"job_id": {}, "decision": {"enum": ["allow", "deny"]}, "digest": {}}}
    assert pa.approve_arguments(schema, "j1", True, D, "job_host") == {"job_id": "j1", "decision": "allow", "digest": D}
    assert pa.scopes_of(schema) == []
    card, _left = pa.job_card(_job(), "worker", [])
    assert "scopes" not in card


def test_only_waiting_jobs_count() -> None:
    data = pa.tool_data({"structuredContent": {"jobs": [_job(), _job("j2", waiting=False), {"job_id": "j3"}]}})
    assert [job["job_id"] for job in pa.waiting_jobs(data)] == ["j1"]
    assert pa.tool_data({"content": [{"type": "text", "text": "not json"}]}) is None
    assert pa.notify_mode_of("PUSH") == "push" and pa.notify_mode_of("x") == "off"

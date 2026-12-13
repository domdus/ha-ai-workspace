"""Field case "Totalausfall durch überbuchten Speicherpool" (1.6.5b2).

Two background agent-worker jobs (418ce7a074a147d0, 6995e51a1f664d00) of chat
000a38d0fd38430bbcf5cf41ccc881e1 waited for approvals for hours, and no automatic notice ever
arrived. Cause: the approvals poller only looked at MCP connections that offer *both* agent_jobs
and agent_approve. agent-worker offers agent_approve only with APPROVAL_TOOL=true (off by
default), so that worker was never polled and job_followup.py never saw its jobs.

Now agent_jobs alone is enough for the notices; the cards from polling still need agent_approve.
Without it, the approval notice asks the agent to call agent_job once (the worker then asks by
elicitation, which is a card too). Also covered: agent-worker 0.7.7's "grant" field on
elicitation cards ("allow for this job"), and a withdrawn-and-reasked approval naming the card
it replaces.
"""

from __future__ import annotations

import asyncio
import json

from custom_components.ai_workspace import job_followup as jf
from custom_components.ai_workspace import pending_approvals as pa
from custom_components.ai_workspace.elicitation_form import approval_field, card_of, check_answer, form_fields

from test_job_followup import _bg, _ready, _turns
from test_pending_approvals import _setup

JOB = "418ce7a074a147d0"
D1 = "c9" * 32
D2 = "7a" * 32


def _no_approve(poller, monkeypatch, client):
    """The poller's connection as agent-worker offers it by default: agent_jobs, no agent_approve."""
    conn = pa._Connection()
    conn.client = client
    conn.tools = {"agent_jobs": {"name": "agent_jobs"}}

    async def connection(name, cfg):
        return conn

    monkeypatch.setattr(poller, "_connection", connection)


def test_a_worker_without_agent_approve_still_gets_notices(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, shown = _setup(tmp_path, monkeypatch, [_bg("working", job_id=JOB)])
    _no_approve(poller, monkeypatch, client)
    _ready(hass)
    started = _turns(monkeypatch)
    clock = [2_000_000.0]
    monkeypatch.setattr(jf.time, "time", lambda: clock[0])
    asyncio.run(poller.poll())
    # A live job of ours keeps the poller going with no page open.
    assert poller._live_seen
    client.jobs = [_bg("input_required", job_id=JOB, digest=D1, asked="03:47:31")]
    asyncio.run(poller.poll())
    clock[0] += jf.APPROVAL_SETTLE_SECONDS + 1
    asyncio.run(poller.poll())
    assert len(started) == 1
    message = started[0][1]
    assert "wartet auf Freigabe" in message
    # No card from polling (no agent_approve): the agent's agent_job call brings the card.
    assert f"agent_job einmal mit job_id {JOB}" in message
    assert "Sprache des Benutzers" in message
    assert store.open_approvals() == []
    # Exactly once per (job, digest): more polls send nothing new.
    clock[0] += 60
    asyncio.run(poller.poll())
    assert len(started) == 1
    # The job ends: one more notice.
    client.jobs = [_bg("completed", job_id=JOB, message="completed: snapshots deleted")]
    clock[0] += 60
    asyncio.run(poller.poll())
    assert len(started) == 2 and "abgeschlossen: snapshots deleted" in started[1][1]
    asyncio.run(poller.poll())
    assert len(started) == 2


def test_notice_waits_for_the_turn_and_goes_out_after_it_with_no_page(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_bg("working", job_id=JOB)])
    _no_approve(poller, monkeypatch, client)
    found = _ready(hass)
    started = _turns(monkeypatch)
    clock = [3_000_000.0]
    monkeypatch.setattr(jf.time, "time", lambda: clock[0])
    asyncio.run(poller.poll())
    lock = asyncio.Lock()

    async def busy_poll():
        await lock.acquire()
        hass.data["ai_workspace"]["locks"] = {"chat-1": lock}
        client.jobs = [_bg("input_required", job_id=JOB, digest=D1, asked="a")]
        await poller.poll()
        clock[0] += jf.APPROVAL_SETTLE_SECONDS + 1
        await poller.poll()

    asyncio.run(busy_poll())
    assert started == [] and found.pending["chat-1"][0]["card"] is False
    lock.release()
    found.turn_ended("chat-1")
    clock[0] += jf.AFTER_TURN_SECONDS + 1
    # No page polls: the backend's own poll (live job) delivers it.
    assert poller._pages == {} and poller.active()
    asyncio.run(poller.poll())
    assert len(started) == 1 and found.pending == {}


def test_with_agent_approve_the_notice_points_to_the_card() -> None:
    notice = {"job_id": JOB, "state": "input_required", "target": "ssh root@proxmox bash -s", "card": True}
    text = jf.notice_message([notice], "en")
    assert "shows the approval card itself" in text and "agent_job" not in text
    ask = jf.notice_message([{**notice, "card": False}], "en")
    assert f"Call agent_job once with job_id {JOB}" in ask and "do not call agent_approve" in ask
    assert "user's language" in ask


def test_replaced_approval_names_the_card_it_replaces(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, shown = _setup(
        tmp_path, monkeypatch, [_bg("input_required", job_id=JOB, digest=D1, asked="1")]
    )
    asyncio.run(poller.poll())
    first = store.open_approvals()
    assert len(first) == 1
    client.jobs = [_bg("input_required", job_id=JOB, digest=D2, asked="2")]
    asyncio.run(poller.poll())
    rows = store.open_approvals()
    assert len(rows) == 1 and rows[0]["id"] != first[0]["id"]
    assert json.loads(rows[0]["card"])["replaces"] == first[0]["id"]


# --- agent-worker 0.7.7 elicitation: approve + optional grant + note ---------------------------

GRANT_SCHEMA = {
    "type": "object",
    "properties": {
        "approve": {"type": "boolean", "title": "Erlauben"},
        "grant": {"type": "boolean", "default": False, "title": "Für diesen Auftrag auf diesem Host freigeben"},
        "note": {"type": "string", "title": "Notiz"},
    },
    "required": ["approve"],
}
MESSAGE = (
    "Agent-Job 418ce7a074a147d0 möchte ssh auf root@proxmox (192.168.1.10) ausführen:\n\nbash -s\n\nErlauben?"
)


def test_grant_field_makes_a_two_button_approval() -> None:
    card = card_of({"message": MESSAGE, "requestedSchema": GRANT_SCHEMA})
    assert card["confirmation"] is True
    assert card["approval_field"] == "approve"
    assert card["grant_field"] == "grant"
    assert card["scopes"] == ["once", "job_host"]
    assert card["job_id"] == JOB and card["grant_host"] == "proxmox"
    # Plain Allow: grant stays off. "Allow for this job": grant true reaches the worker.
    once, _ = check_answer(GRANT_SCHEMA, "accept", {"approve": True})
    assert once == {"action": "accept", "content": {"approve": True}}
    wide, _ = check_answer(GRANT_SCHEMA, "accept", {"approve": True, "grant": True})
    assert wide["content"] == {"approve": True, "grant": True}


def test_other_forms_with_two_booleans_stay_forms() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "boolean"}, "b": {"type": "boolean"}},
        "required": ["a"],
    }
    assert approval_field(form_fields(schema)) == ""
    card = card_of({"message": "x", "requestedSchema": schema})
    assert card["confirmation"] is False and "grant_field" not in card
    # The approval without grant (worker before 0.7.7) is unchanged.
    old = {"type": "object", "properties": {"approve": {"type": "boolean"}, "note": {"type": "string"}}, "required": ["approve"]}
    card = card_of({"message": MESSAGE, "requestedSchema": old})
    assert card["approval_field"] == "approve" and "scopes" not in card


def test_prompt_rules_no_poll_loop_and_language() -> None:
    from custom_components.ai_workspace.const import WORKER_JOB_RULES, language_instruction

    assert "do not poll them in a loop" in WORKER_JOB_RULES
    assert "end your turn" in WORKER_JOB_RULES
    assert "Never promise a follow-up that does not exist" in WORKER_JOB_RULES
    assert "options the approval cards do not show" in WORKER_JOB_RULES
    assert "Keep status answers short" in WORKER_JOB_RULES
    for code in ("", "de"):
        assert "progress or status sentences between tool calls" in language_instruction(code)

    from app import prompt

    assert "do not poll them in a loop" in prompt.CURSOR_IDENTITY
    assert "progress or status sentences between tool calls" in prompt.CURSOR_IDENTITY

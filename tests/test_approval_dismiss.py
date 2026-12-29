"""Answered approval cards do not come back on a chat switch, and the X removes them for good (1.6.4b3).

The live replay of a running reply carried the card's "open" and "answered" events, so every chat
switch rebuilt an answered card ("Allowed.") whose X was disabled; agent_jobs listing the job as
waiting a moment longer made a new polled card of an approval already allowed.
"""

import asyncio
import json

from custom_components.ai_workspace import approvals
from custom_components.ai_workspace import pending_approvals as pa
from custom_components.ai_workspace.live_turn import LiveTurn, settled_replay
from custom_components.ai_workspace.store import Store

# pytest puts tests/ on sys.path (no package): "tests." may resolve to another installed package.
from test_pending_approvals import D, _job, _setup


def _approval(item_id, status="pending"):
    return {"type": "approval", "approval": {"id": item_id, "status": status, "session_id": "chat-1"}}


def test_replay_skips_answered_and_dismissed_cards() -> None:
    turn = LiveTurn()
    turn.publish({"type": "text", "delta": "hi"})
    turn.publish(_approval("e1"))
    turn.publish(_approval("e1", "accept"))
    turn.publish(_approval("e2"))
    turn.publish(_approval("e3"))
    so_far, _queue = turn.follow()
    shown = settled_replay(so_far, {"e3"})
    ids = [event["approval"]["id"] for event in shown if event["type"] == "approval"]
    assert ids == ["e2"]  # e1 answered, e3 dismissed; e2 still open, once
    assert shown[0] == {"type": "text", "delta": "hi"}
    assert settled_replay([_approval("e9")]) == [_approval("e9")]


def test_dismissal_is_stored_per_user(tmp_path) -> None:
    store = Store(tmp_path / "s.sqlite")
    store.dismiss_approval("u1", "e1")
    store.dismiss_approval("u1", "e1")
    assert store.dismissed_approvals("u1") == {"e1"}
    assert store.dismissed_approvals("u2") == set()


def test_a_job_still_waiting_after_allow_gets_no_new_card(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_job()])
    card = {"message": "Allow?", "review": {"digest": D, "blocks": []}}
    store.save_approval("e1", "chat-1", "u1", "elicitation", json.dumps(card), "key", 9e9)
    store.close_approval("e1", "accept")
    asyncio.run(poller.poll())
    assert store.open_approvals() == []
    # An elicitation that only ended with its tool call still hands over to a polled card.
    store.save_approval("e2", "chat-1", "u1", "elicitation", json.dumps({"review": {"digest": "ef" * 32}}), "key", 9e9)
    store.close_approval("e2", "ended")
    client.jobs = [_job("j2", digest="ef" * 32)]
    asyncio.run(poller.poll())
    assert [json.loads(r["card"])["worker"]["job_id"] for r in store.open_approvals()] == ["j2"]


class _User:
    # Approval cards are for administrators (1.6.8); test_non_admin.py covers everyone else.
    id = "u1"
    is_admin = True


class _Request(dict):
    def __init__(self, hass):
        super().__init__(hass_user=_User())
        self.app = {"hass": hass}
        self.query = {}


def test_x_on_an_answered_card_dismisses_it_everywhere(tmp_path, monkeypatch) -> None:
    store, hass, _poller, _client, _shown = _setup(tmp_path, monkeypatch, [])
    monkeypatch.setattr(pa, "poller", lambda hass: None)
    store.save_approval("e1", "chat-1", "u1", "elicitation", "{}", "key", 9e9)
    store.save_approval("e2", "chat-1", "u1", "elicitation", "{}", "key", 9e9)
    store.close_approval("e1", "accept")

    async def run():
        view = approvals.ApprovalDismissView()
        done = json.loads((await view.post(_Request(hass), "e1")).text)
        # An open card is never dismissed for good: the page only hides it (badge keeps it).
        still = json.loads((await view.post(_Request(hass), "e2")).text)
        listed = json.loads((await approvals.SessionApprovalsView().get(_Request(hass), "chat-1")).text)
        pending = json.loads((await approvals.PendingApprovalsView().get(_Request(hass))).text)
        return done, still, listed, pending

    done, still, listed, pending = asyncio.run(run())
    assert done == {"status": "dismissed"} and still == {"status": "open"}
    assert store.dismissed_approvals("u1") == {"e1"}
    assert [card["id"] for card in listed] == ["e2"]
    assert [card["id"] for card in pending] == ["e2"]

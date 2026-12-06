"""A worker job that asks for several approvals in a row: every one gets a card (1.6.4b6).

Job 115cc5e5... asked for ssh root@router (digest 0bfd20d4...), the user allowed it, and the job
asked again (digest 550851fc..., agent_jobs: input_required, waiting_for_approval). The second
approval showed nowhere until the user wrote into the chat: a card of an approval that had been
closed without an answer (merged into an elicitation, resolved by a poll in between, timed out)
kept its id in the store, and the next card of that approval was never stored again. Cards are
now per request (job, digest, requested_at), a closed one never blocks a new one, and the poller
keeps asking agent_jobs while a job of ours is still working.
"""

import asyncio
import json
import time

from custom_components.ai_workspace import pending_approvals as pa

# pytest puts tests/ on sys.path (no package): "tests." may resolve to another installed package.
from test_pending_approvals import _job, _setup

FIRST = "0bfd20d4" * 8
SECOND = "550851fc" * 8


def _asked(job_id, digest, requested_at, conversation="chat-1"):
    job = _job(job_id, conversation=conversation, digest=digest)
    job["approval"]["requested_at"] = requested_at
    job["approval"]["host"] = "router"
    return job


def _working(job_id="115cc5e5b7f14cba", conversation="chat-1"):
    return {"job_id": job_id, "status": "working", "waiting_for_approval": False, "conversation_id": conversation, "approval": None}


def _open(store):
    return [json.loads(row["card"])["worker"] for row in store.open_approvals()]


def test_second_approval_of_the_same_job_gets_its_own_card(tmp_path, monkeypatch) -> None:
    job = "115cc5e5b7f14cba"
    store, hass, poller, client, shown = _setup(tmp_path, monkeypatch, [_asked(job, FIRST, "2026-12-06T04:48:02.000+00:00")])
    asyncio.run(poller.poll())
    first = store.open_approvals()[0]
    assert json.loads(first["card"])["worker"]["requested_at"] == "2026-12-06T04:48:02.000+00:00"

    async def allow():
        result = await poller.answer(first["answer_key"], True, FIRST)
        await asyncio.gather(*hass.tasks)
        return result

    client.jobs = [_working(job)]
    assert asyncio.run(allow()) == {"status": "answered"}
    store.close_approval(first["id"], "accept")
    assert store.open_approvals() == []

    # Seven minutes later the same job asks again: a new card at once, in the same chat.
    client.jobs = [_asked(job, SECOND, "2026-12-06T04:55:49.000+00:00")]
    asyncio.run(poller.poll())
    rows = store.open_approvals()
    assert len(rows) == 1 and rows[0]["id"] != first["id"] and rows[0]["session_id"] == "chat-1"
    assert json.loads(rows[0]["card"])["worker"]["digest"] == SECOND
    assert any(card.get("id") == rows[0]["id"] for _sid, card in shown)


def test_same_command_asked_again_later_is_a_new_approval(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_asked("j1", FIRST, "2026-12-06T04:48:00+00:00")])
    asyncio.run(poller.poll())
    first = store.open_approvals()[0]
    store.close_approval(first["id"], "accept")
    # Still listed with the same request a moment after the answer: no second card.
    asyncio.run(poller.poll())
    assert store.open_approvals() == []
    # Same command (same digest), asked again: that is a new approval.
    client.jobs = [_asked("j1", FIRST, "2026-12-06T05:10:00+00:00")]
    asyncio.run(poller.poll())
    assert [w["requested_at"] for w in _open(store)] == ["2026-12-06T05:10:00+00:00"]


def test_answer_without_request_time_only_hides_its_twin_briefly() -> None:
    card, _left = pa.job_card(_asked("j1", FIRST, "2026-12-06T05:10:00+00:00"), "worker", [])
    elicited = {"review": {"digest": FIRST}}
    now = time.time()
    just_now = {"id": "e1", "card": json.dumps(elicited), "closed_at": __import__("datetime").datetime.fromtimestamp(now - 5).isoformat()}
    long_ago = {**just_now, "closed_at": __import__("datetime").datetime.fromtimestamp(now - 600).isoformat()}
    assert pa.answered_before([just_now], card, now) is True
    assert pa.answered_before([long_ago], card, now) is False


def test_a_merged_card_comes_back_when_its_elicitation_ends_unanswered(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_asked("j1", SECOND, "2026-12-06T04:55:49+00:00")])
    asyncio.run(poller.poll())
    polled = store.open_approvals()[0]
    # The agent's open agent_run call asks the same approval by elicitation: one card only.
    card = {"message": "Allow?", "review": {"digest": SECOND, "blocks": []}}
    store.save_approval("e1", "chat-1", "u1", "elicitation", json.dumps(card), "key", 9e9)
    assert pa.close_twins(store, card, "e1", "merged") == [(polled["id"], "chat-1")]
    asyncio.run(poller.poll())
    assert [r["id"] for r in store.open_approvals()] == ["e1"]
    # The turn ends, the call goes, its question closes unanswered: the job still waits.
    store.close_approval("e1", "ended")
    asyncio.run(poller.poll())
    rows = store.open_approvals()
    assert len(rows) == 1 and rows[0]["kind"] == "pending"
    # A new id: no page remembers it as merged/gone, no dismissal applies to it.
    assert rows[0]["id"] != polled["id"] and rows[0]["id"].startswith(polled["id"])


def test_a_card_resolved_by_a_poll_in_between_comes_back(tmp_path, monkeypatch) -> None:
    waiting = _asked("j1", SECOND, "2026-12-06T04:55:49+00:00")
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [waiting])
    asyncio.run(poller.poll())
    first_id = store.open_approvals()[0]["id"]
    client.jobs = []  # one answer of agent_jobs without it (moment of a status change)
    asyncio.run(poller.poll())
    assert store.open_approvals() == []
    client.jobs = [waiting]
    asyncio.run(poller.poll())
    rows = store.open_approvals()
    assert len(rows) == 1 and rows[0]["id"] == f"{first_id}-1"
    # Stays one card on every further poll.
    asyncio.run(poller.poll())
    assert [r["id"] for r in store.open_approvals()] == [f"{first_id}-1"]


def test_dismissal_applies_to_that_approval_only(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [_asked("j1", FIRST, "2026-12-06T04:48:00+00:00")])
    asyncio.run(poller.poll())
    first = store.open_approvals()[0]
    store.close_approval(first["id"], "timeout")
    store.dismiss_approval("u1", first["id"])
    client.jobs = [_asked("j1", SECOND, "2026-12-06T04:55:49+00:00")]
    asyncio.run(poller.poll())
    rows = store.open_approvals()
    assert len(rows) == 1 and rows[0]["id"] not in store.dismissed_approvals("u1")


def test_polling_goes_on_while_a_job_of_ours_works(tmp_path, monkeypatch) -> None:
    store, hass, poller, client, _shown = _setup(tmp_path, monkeypatch, [])
    client.jobs = [_working()]
    assert poller.active() is False
    asyncio.run(poller.poll())
    # No page open, no turn just ended: the job may still ask, so the poller keeps going.
    assert poller.active() is True
    # A job of a chat this Home Assistant does not know does not keep it going.
    client.jobs = [_working(conversation="other-ha")]
    asyncio.run(poller.poll())
    assert poller.active() is False
    client.jobs = [_working()]
    asyncio.run(poller.poll())
    client.jobs = []  # every job ended
    asyncio.run(poller.poll())
    assert poller.active() is False


def test_live_jobs() -> None:
    data = {"jobs": [_working("a"), {"job_id": "b", "status": "succeeded"}, _asked("c", FIRST, "x"), {"job_id": "d", "legacy_status": "running"}]}
    assert [job["job_id"] for job in pa.live_jobs(data)] == ["a", "c", "d"]


def test_an_open_card_from_before_the_update_stays(tmp_path, monkeypatch) -> None:
    waiting = _asked("j1", SECOND, "2026-12-06T04:55:49+00:00")
    store, hass, poller, client, shown = _setup(tmp_path, monkeypatch, [waiting])
    card, _left = pa.job_card(waiting, "worker", [])
    old_id = pa.item_id_of("worker", "j1", SECOND)  # 1.6.4b5: no requested_at in the id
    store.save_approval(old_id, "chat-1", "u1", pa.KIND, json.dumps(card), pa.answer_key("worker", "j1"), 9e9)
    asyncio.run(poller.poll())
    assert [r["id"] for r in store.open_approvals()] == [old_id]
    assert shown == []

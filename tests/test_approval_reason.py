"""Why a call needs an approval (agent-worker 0.7.9+: approval.readonly_reason).

Every card path passes it on as ``readonly_reason``: the elicitation's _meta
("io.github.domdus/approval"), agent_jobs/GET /jobs (Runtime fallback and Home Assistant's
poller) and the Runtime -> Home Assistant callback. Older workers send none: no field at all.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai_workspace"))

from app.elicitation import ElicitationBroker, Target  # noqa: E402
from app.elicitation_form import REASON_CHARS, card_of, readonly_reason_of  # noqa: E402
import pytest  # noqa: E402

REASON = "iptables -t nat -A … is not a listing option … [in: iptables -t nat -A PREROUTING -j DNAT]"
SCHEMA = {"type": "object", "properties": {"approve": {"type": "boolean"}}, "required": ["approve"]}
D = "ab" * 32


def _approval(**extra):
    return {"tool": "ssh", "host": "pve", "user": "root", "command": "iptables -t nat -A PREROUTING -j DNAT",
            "digest": D, "requested_at": "2026-12-14T10:00:00Z", **extra}


class _Target(Target):
    def __init__(self) -> None:
        super().__init__("http://ha", "key")
        self.sent: list[dict] = []

    def send(self, payload):  # noqa: D401 - test double
        self.sent.append(payload)
        return True


def test_reason_text_is_one_clean_line() -> None:
    assert readonly_reason_of(REASON) == REASON
    assert readonly_reason_of("  a\n\tb\x00c  ") == "a b c"
    assert readonly_reason_of(None) == "" and readonly_reason_of("   ") == "" and readonly_reason_of({"x": 1}) == ""
    assert len(readonly_reason_of("x" * 5000)) == REASON_CHARS


def test_elicitation_meta_reason() -> None:
    params = {"message": "Agent job j1 wants to run ssh on root@pve:\n\n```\nqm stop 105\n```\n\nAllow it?",
              "requestedSchema": SCHEMA,
              "_meta": {"io.github.domdus/approval": {**_approval(), "readonly_reason": "qm stop … (inside pct exec 105 --)"}}}
    assert card_of(params)["readonly_reason"] == "qm stop … (inside pct exec 105 --)"
    # Also when the meta value nests the approval object.
    nested = {**params, "_meta": {"io.github.domdus/approval": {"approval": {"readonly_reason": REASON}}}}
    assert card_of(nested)["readonly_reason"] == REASON
    # Older workers: no field.
    assert "readonly_reason" not in card_of({**params, "_meta": {"io.github.domdus/approval": _approval()}})
    assert "readonly_reason" not in card_of({"message": "Allow?", "requestedSchema": SCHEMA})


def test_runtime_worker_card_carries_the_reason() -> None:
    broker = ElicitationBroker()
    target = _Target()
    job = {"job_id": "j1", "status": "input_required", "approval": _approval(readonly_reason=REASON)}
    broker.note_worker_jobs([job], session_id="chat", server="w", upstream_url="http://w/mcp",
                            upstream_headers={}, target=target)
    assert target.sent[0]["readonly_reason"] == REASON
    old = ElicitationBroker()
    old_target = _Target()
    old.note_worker_jobs([{"job_id": "j2", "status": "input_required", "approval": _approval()}], session_id="chat",
                         server="w", upstream_url="http://w/mcp", upstream_headers={}, target=old_target)
    assert "readonly_reason" not in old_target.sent[0]


def test_home_assistant_keeps_the_reason_from_the_runtime() -> None:
    pytest.importorskip("homeassistant.components.http")
    from custom_components.ai_workspace import approvals

    worker = {"job_id": "j1", "host": "pve", "user": "root", "command": "iptables", "digest": D}
    stored = approvals.card_from_runtime(
        {"kind": "worker", "id": "w1", "key": "k", "message": "ssh root@pve", "worker": worker,
         "readonly_reason": REASON + "\n"})
    assert stored["readonly_reason"] == REASON
    # An elicitation card is rebuilt from its message; the Runtime's reason still comes along.
    shown = approvals.card_from_runtime(
        {"kind": "elicitation", "id": "e1", "key": "k", "message": "Allow?", "schema": SCHEMA, "readonly_reason": REASON})
    assert shown["readonly_reason"] == REASON
    # An older Runtime/worker: nothing.
    assert "readonly_reason" not in approvals.card_from_runtime(
        {"kind": "elicitation", "id": "e2", "key": "k", "message": "Allow?", "schema": SCHEMA})
    assert "readonly_reason" not in approvals.card_from_runtime(
        {"kind": "elicitation", "id": "e3", "key": "k", "message": "Allow?", "schema": SCHEMA, "readonly_reason": ["x"]})


def test_polled_job_card_carries_the_reason() -> None:
    pytest.importorskip("homeassistant.components.http")
    from custom_components.ai_workspace import pending_approvals as pa

    job = {"job_id": "j1", "status": "input_required", "approval": _approval(readonly_reason=REASON)}
    card, _left = pa.job_card(job, "worker", [], now=0)
    assert card["readonly_reason"] == REASON
    card, _left = pa.job_card({"job_id": "j1", "status": "input_required", "approval": _approval()}, "worker", [], now=0)
    assert "readonly_reason" not in card

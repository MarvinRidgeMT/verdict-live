import json

import pytest

from agent.gate import approval as A
from agent.gate import proposal as prop
from agent.gate import reasons as R
from agent.gate.testkit import EV, INC, sample_preview

DIFF = "--- a/platform/manifests/boutique/cartservice.yaml\n+++ b/x\n"


@pytest.fixture
def store(tmp_path):
    return prop.ProposalStore(tmp_path)


def gated(store, decision):
    p = prop.new_patch(INC, DIFF, "r", [EV], source="tier1")
    p = p.with_gate({"decision": decision, "checks": [], "reasons": []}, preview=sample_preview())
    store.save(p)
    return p


def test_approve_records_and_logs(store, tmp_path):
    p = gated(store, R.ASK_HUMAN)  # a person may approve what the gate asked about
    out = A.decide(
        store,
        p.proposal_id,
        A.APPROVE,
        by="human:t",
        shown_sha256=p.patch_sha256,
        shown_preview_sha256=A.preview_sha256(p),
    )
    assert out.approval["decision"] == A.APPROVE and store.load(p.proposal_id).approval
    assert A.is_unchanged_since_approval(store.load(p.proposal_id))
    line = json.loads((tmp_path / "runlog.jsonl").read_text())
    assert line["component"] == "approval" and line["ok"] is True


def test_block_can_never_be_approved(store):
    p = gated(store, R.BLOCK)
    with pytest.raises(A.ApprovalRefused):
        A.decide(
            store,
            p.proposal_id,
            A.APPROVE,
            by="h",
            shown_sha256=p.patch_sha256,
            shown_preview_sha256=A.preview_sha256(p),
        )
    assert A.pending(store) == []


def test_approval_bound_to_shown_bytes_and_decided_once(store):
    p = gated(store, R.ALLOW)
    with pytest.raises(A.ApprovalRefused):
        A.decide(store, p.proposal_id, A.APPROVE, by="h", shown_sha256="0" * 64)
    A.decide(store, p.proposal_id, A.REJECT, by="h")
    with pytest.raises(A.ApprovalRefused):
        A.decide(
            store,
            p.proposal_id,
            A.APPROVE,
            by="h",
            shown_sha256=p.patch_sha256,
            shown_preview_sha256=A.preview_sha256(p),
        )


def test_record_edited_after_approval_is_detected(store):
    p = gated(store, R.ALLOW)
    A.decide(
        store,
        p.proposal_id,
        A.APPROVE,
        by="h",
        shown_sha256=p.patch_sha256,
        shown_preview_sha256=A.preview_sha256(p),
    )
    path = store.path(p.proposal_id)
    doc = json.loads(path.read_text())
    doc["rationale"] = "edited later"
    path.write_text(json.dumps(doc))
    assert not A.is_unchanged_since_approval(store.load(p.proposal_id))


def test_request_change_loops_back_to_tier1(store, tmp_path):
    p = gated(store, R.ALLOW)
    with pytest.raises(A.ApprovalRefused):
        A.decide(store, p.proposal_id, A.REQUEST_CHANGE, by="h")
    A.decide(store, p.proposal_id, A.REQUEST_CHANGE, by="h", comment="raise to 320Mi, not 384Mi")
    assert A.pending_constraints(tmp_path) == ["raise to 320Mi, not 384Mi"]
    assert A.pending(store) == []


def test_wait_for_decision_returns_decision_or_times_out(store):
    p = gated(store, R.ALLOW)
    t = [0.0]

    def sleep(s):
        t[0] += s
        if t[0] >= 3:
            A.decide(store, p.proposal_id, A.REJECT, by="h")

    got = A.wait_for_decision(store, p.proposal_id, 10, sleep=sleep, clock=lambda: t[0])
    assert got["decision"] == A.REJECT
    q = gated(store, R.ALLOW)

    def idle(s):
        t[0] += s

    assert A.wait_for_decision(store, q.proposal_id, 2, sleep=idle, clock=lambda: t[0]) is None


def test_terminal_review(store):
    p = gated(store, R.ALLOW)
    answers = iter(["c", "use 320Mi"])
    out = A.review(store, read=lambda _prompt: next(answers))
    assert out.proposal_id == p.proposal_id and out.approval["decision"] == A.REQUEST_CHANGE

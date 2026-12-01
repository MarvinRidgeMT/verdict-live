import json

import pytest

from agent.gate import approval as A
from agent.gate import proposal as prop
from agent.gate import reasons as R
from agent.gate.testkit import EV, INC

DIFF = "--- a/platform/manifests/boutique/cartservice.yaml\n+++ b/x\n"


@pytest.fixture
def store(tmp_path):
    return prop.ProposalStore(tmp_path)


def gated(store, decision):
    p = prop.new_patch(INC, DIFF, "r", [EV], source="tier1").with_gate(
        {"decision": decision, "checks": [], "reasons": []}
    )
    store.save(p)
    return p


def rl(tmp_path):
    return A.RunlogTarget(tmp_path / "runlog.jsonl", "run-0123456789ab")


def test_interactive_approve_records_everywhere(store, tmp_path):
    verdict = json.loads(open("contracts/examples/verdict.example.json").read()) | {
        "incident_id": INC
    }
    (tmp_path / INC).mkdir(exist_ok=True)
    (tmp_path / INC / "verdict.json").write_text(json.dumps(verdict))
    p = gated(store, R.ALLOW)
    out = A.decide(
        store,
        INC,
        p.proposal_id,
        A.APPROVE,
        by="human:t",
        shown_sha256=p.patch_sha256,
        runlog=rl(tmp_path),
    )
    assert out.approval["decision"] == A.APPROVE and store.load(INC, p.proposal_id).approval
    v = json.loads((tmp_path / INC / "verdict.json").read_text())["approval"]
    assert v["approved"] is True and v["by"] == "human:t" and v["proposal_id"] == p.proposal_id
    line = json.loads((tmp_path / "runlog.jsonl").read_text())
    assert line["tool"] == "approval.decide" and line["ok"] is True


def test_block_can_never_be_approved(store, tmp_path):
    p = gated(store, R.BLOCK)
    with pytest.raises(A.ApprovalRefused):
        A.decide(
            store,
            INC,
            p.proposal_id,
            A.APPROVE,
            by="h",
            shown_sha256=p.patch_sha256,
            runlog=rl(tmp_path),
        )


def test_approval_bound_to_shown_bytes_and_decided_once(store, tmp_path):
    p = gated(store, R.ASK_HUMAN)
    with pytest.raises(A.ApprovalRefused):
        A.decide(
            store, INC, p.proposal_id, A.APPROVE, by="h", shown_sha256="0" * 64, runlog=rl(tmp_path)
        )
    A.decide(store, INC, p.proposal_id, A.REJECT, by="h", runlog=rl(tmp_path))
    with pytest.raises(A.ApprovalRefused):
        A.decide(
            store,
            INC,
            p.proposal_id,
            A.APPROVE,
            by="h",
            shown_sha256=p.patch_sha256,
            runlog=rl(tmp_path),
        )


def test_request_change_loops_back_to_tier1(store, tmp_path):
    p = gated(store, R.ALLOW)
    with pytest.raises(A.ApprovalRefused):
        A.decide(store, INC, p.proposal_id, A.REQUEST_CHANGE, by="h", runlog=rl(tmp_path))
    A.decide(
        store,
        INC,
        p.proposal_id,
        A.REQUEST_CHANGE,
        by="h",
        comment="raise to 320Mi, not 384Mi",
        runlog=rl(tmp_path),
    )
    assert A.pending_constraints(tmp_path / INC) == ["raise to 320Mi, not 384Mi"]
    assert A.pending(store, INC) == []


def test_auto_policy_needs_eval_flag_and_only_approves_allow(store, tmp_path, monkeypatch):
    p = gated(store, R.ALLOW)
    monkeypatch.delenv(A.EVAL_ENV, raising=False)
    with pytest.raises(A.ApprovalRefused):
        A.auto_decide(store, INC, p.proposal_id, A.AUTO, runlog=rl(tmp_path))
    monkeypatch.setenv(A.EVAL_ENV, "1")
    assert (
        A.auto_decide(store, INC, p.proposal_id, A.AUTO, rl(tmp_path)).approval["decision"]
        == A.APPROVE
    )
    q = gated(store, R.ASK_HUMAN)
    assert (
        A.auto_decide(store, INC, q.proposal_id, A.AUTO, rl(tmp_path)).approval["decision"]
        == A.REJECT
    )


def test_deny_all_and_interactive_policies(store, tmp_path):
    p = gated(store, R.ALLOW)
    assert A.auto_decide(store, INC, p.proposal_id, A.INTERACTIVE) is None
    assert (
        A.auto_decide(store, INC, p.proposal_id, A.DENY_ALL, rl(tmp_path)).approval["decision"]
        == A.REJECT
    )


def test_terminal_review(store, tmp_path, monkeypatch):
    monkeypatch.setenv("VERDICT_RUNLOG", str(tmp_path / "r.jsonl"))
    p = gated(store, R.ALLOW)
    answers = iter(["a"])
    out = A.review(store, INC, read=lambda _prompt: next(answers))
    assert out.proposal_id == p.proposal_id and out.approval["decision"] == A.APPROVE

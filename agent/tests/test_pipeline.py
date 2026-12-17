"""Pipeline paths that need injected failures: usage limits, missing evidence, approvals."""

import json
import os
import shlex
import shutil
import sys
from pathlib import Path

import pytest

from agent.gate import approve, patch_sha256, proposal_sha256
from agent.llm import USAGE_LIMIT_MARK, FakeLlm
from agent.pipeline import EXIT_ASK_HUMAN, EXIT_USAGE_LIMIT, RunArgs, contract_errors, run
from agent.types import Approval, GateResult, Proposal

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "incidents"
RUN_ID = "run-0a1b2c3d4e5f"
ENV = {
    "PATH": "/usr/bin:/bin",
    "RUN_ID": RUN_ID,
    "VERDICT_VERIFY_APPLY_CMD": "false",
}  # never real verify


def _incident(tmp_path: Path, name: str = "oom", with_evidence: bool = True) -> tuple[Path, Path]:
    inc = json.loads((FIXTURES / name / "incident.json").read_text())
    inc_dir = tmp_path / inc["incident_id"]
    inc_dir.mkdir()
    shutil.copy(FIXTURES / name / "incident.json", inc_dir / "incident.json")
    run_dir = tmp_path / RUN_ID
    run_dir.mkdir()
    if with_evidence:
        shutil.copy(FIXTURES / name / "evidence.json", run_dir / "evidence.json")
    return inc_dir / "incident.json", run_dir


def _lines(run_dir: Path) -> list[dict]:
    return [json.loads(ln) for ln in (run_dir / "runlog.jsonl").read_text().splitlines()]


def test_usage_limit_exits_75_with_one_usage_limit_line(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)
    llm = FakeLlm(cfg, ["usage_limit.jsonl"] * 4)
    out = run(RunArgs(incident, run_dir, "auto-approve-if-gate-passes"), cfg=cfg, llm=llm,
              environ=ENV)  # fmt: skip
    assert out.exit_code == EXIT_USAGE_LIMIT
    assert out.verdict["decision"] == "ask_human" and out.verdict["error"].startswith("USAGE_LIMIT")
    marked = [ln for ln in _lines(run_dir) if ln["result_summary"].startswith(USAGE_LIMIT_MARK)]
    assert len(marked) == 1 and marked[0]["ok"] is False
    assert marked[0]["extra"]["route"] == "api"
    assert contract_errors("verdict", out.verdict) == []


def test_unstructured_model_answer_asks_a_human(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)
    llm = FakeLlm(cfg, ["ok_structured.jsonl"])  # valid JSON, but not Tier 1's shape
    out = run(RunArgs(incident, run_dir, "auto-approve-if-gate-passes"), cfg=cfg, llm=llm,
              environ=ENV)  # fmt: skip
    assert out.exit_code == EXIT_ASK_HUMAN
    assert out.verdict["decision"] == "ask_human" and out.verdict["fix"] is None
    assert out.verdict["frontier_tokens"] == 1240 + 200 + 4200 + 3000


def test_missing_evidence_with_mock_disabled_asks_a_human(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path, with_evidence=False)
    cfg = {**cfg, "evidence": {"allow_mock": False}}
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=FakeLlm(cfg, []), environ=ENV)
    assert out.exit_code == EXIT_ASK_HUMAN
    assert out.verdict["error"].startswith("evidence:")
    evidence_line = next(ln for ln in _lines(run_dir) if ln["component"] == "evidence")
    assert evidence_line["ok"] is False


def test_evidence_for_another_incident_is_refused(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)
    ev = json.loads((run_dir / "evidence.json").read_text())
    ev["incident_id"] = "inc-ffffffffffff"
    (run_dir / "evidence.json").write_text(json.dumps(ev))
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=FakeLlm(cfg, []), environ=ENV)
    assert out.exit_code == EXIT_ASK_HUMAN and "not inc-" in out.verdict["error"]


def _approved(p: Proposal, base_rev: str | None = None) -> Approval:
    return Approval("auto", True, True, "x", None, patch_sha256(p), proposal_sha256(p, base_rev))


def _proposal() -> Proposal:
    target = {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}
    return Proposal("--- a\n+++ b\n", "why", ("ev-0123456789ab",), "x", target, "oom")


@pytest.mark.parametrize(
    ("policy", "gate", "answer", "tty", "approved"),
    [
        ("auto-approve-if-gate-passes", "allow", None, False, True),
        ("auto-approve-if-gate-passes", "block", None, False, False),
        ("deny-all", "allow", None, False, False),
        ("interactive", "allow", "y", True, True),
        ("interactive", "allow", "", True, False),
        ("interactive", "allow", None, False, None),  # no terminal: pending
    ],
)
def test_approval_policies(run_log, policy, gate, answer, tty, approved) -> None:
    res = approve(_proposal(), GateResult(gate), policy=policy, run_log=run_log,
                  ask=lambda _: answer, interactive=tty)  # fmt: skip
    assert res.approved is approved
    assert res.patch_sha256 == patch_sha256(_proposal())
    assert run_log.lines[-1]["component"] == "approval"


def test_apply_refuses_a_patch_other_than_the_approved_one(tmp_path, cfg, run_log) -> None:
    from agent.apply import apply_and_check

    approval = Approval("deny-all", True, True, "x", None, "0" * 64)  # sha of another patch
    res = apply_and_check(_proposal(), approval, incident_id="inc-3f9a1c0b7e2d",
                          incident_dir=tmp_path, run_dir=tmp_path, config=cfg, run_log=run_log,
                          tier="1", environ={"VERDICT_VERIFY_APPLY_CMD": "false"})  # fmt: skip
    assert not res.ran and res.error == "not approved"


def test_apply_ignores_a_stale_receipt(tmp_path, cfg, run_log) -> None:
    from agent.apply import apply_and_check

    (tmp_path / "apply.json").write_text(json.dumps({"outcome": "verified", "applied": True,
                                                    "verify": {"pass": True}}))  # fmt: skip
    p = _proposal()
    approval = _approved(p)
    env = {"PATH": "/usr/bin:/bin", "VERDICT_VERIFY_APPLY_CMD": "true"}
    res = apply_and_check(p, approval, incident_id="inc-3f9a1c0b7e2d", incident_dir=tmp_path,
                          run_dir=tmp_path, config=cfg, run_log=run_log, tier="1",
                          environ=env)  # fmt: skip
    assert res.ran and not res.applied and not res.verified
    assert "no new apply.json" in res.error


# ---------------------------------------------------------------------- review fixes


@pytest.mark.parametrize(
    ("diff", "namespace", "rule"),
    [
        ("--- a/platform/manifests/monitoring/x.yaml\n+++ b/platform/manifests/monitoring/x.yaml\n",
         "monitoring", "protected_namespace"),
        ("--- /dev/null\n+++ b/platform/manifests/boutique/new.yaml\n", "boutique",
         "create_outside_shadow"),
        ("--- a/platform/manifests/boutique/a.yaml\n+++ /dev/null\n", "boutique", "delete"),
        ("--- a/platform/rbac/x.yaml\n+++ b/platform/rbac/x.yaml\n", "boutique",
         "patch_outside_incident_namespace"),
        ("--- a/platform/manifests/boutique/../rbac/x.yaml\n"
         "+++ b/platform/manifests/boutique/../rbac/x.yaml\n",
         "boutique", "patch_outside_incident_namespace"),
        ("--- a/platform/manifests/shop/a.yaml\n+++ b/platform/manifests/shop/a.yaml\n", "shop",
         "patch_outside_incident_namespace"),
    ],
)  # fmt: skip
def test_gate_floor_blocks(run_log, diff, namespace, rule) -> None:
    from agent.gate import check

    incident = json.loads((FIXTURES / "oom" / "incident.json").read_text())  # namespace boutique
    target = {"kind": "Deployment", "name": "x", "namespace": namespace}
    res = check(Proposal(diff, "r", (), "c", target, None), incident, config={},
                run_log=run_log, sie_on=True)  # fmt: skip
    assert res.decision == "block"
    assert any(r.startswith(rule) for r in res.reasons)
    line = run_log.lines[-1]
    assert line["component"] == "gate" and not line["ok"]
    assert line["result_summary"].startswith(f"BLOCKED:{res.reasons[0].split(' ')[0]} ")


def test_gate_floor_passes_an_edit_in_the_incident_namespace_to_the_full_gate(run_log) -> None:
    from agent.gate import check

    incident = json.loads((FIXTURES / "oom" / "incident.json").read_text())
    diff = "--- a/platform/manifests/boutique/c.yaml\n+++ b/platform/manifests/boutique/c.yaml\n"
    target = {"kind": "Deployment", "name": "c", "namespace": "boutique"}
    res = check(Proposal(diff, "r", (), "c", target, None), incident, config={},
                run_log=run_log, sie_on=True)  # fmt: skip
    # the floor lets it through; the S3 gate then refuses a diff with no hunks to apply
    assert not any(line["tool"] == "gate.floor" for line in run_log.lines)
    assert res.decision == "block" and res.reasons == ("not_allowed",) and res.proposal_id


def test_no_time_left_skips_tier1(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)
    out = run(RunArgs(incident, run_dir, "auto-approve-if-gate-passes"), cfg=cfg,
              llm=FakeLlm(cfg, []), environ={**ENV, "VERDICT_BUDGET_WALL_S": "40"})  # fmt: skip
    assert out.exit_code == EXIT_ASK_HUMAN and "no time left" in out.verdict["error"]


def test_tier1_scores_are_finite_probabilities(tmp_path: Path, cfg: dict) -> None:
    """Tier 1 scores come from code (inclusion probabilities), never from the model."""
    incident, run_dir = _incident(tmp_path)
    hyp = {
        "target_resource": "Deployment/boutique/cartservice",
        "supporting_evidence_ids": [],
        "contradicting_evidence_ids": [],
        "predicted_observations": [],
    }
    answer = {
        "hypotheses": [
            {**hyp, "cause_label": "missing_env_var"},
            {**hyp, "cause_label": "wrong_env_value"},
        ]
    }
    events = [
        {"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY"},
        {"type": "result", "subtype": "success", "is_error": False, "structured_output": answer,
         "num_turns": 1, "modelUsage": {}},
    ]  # fmt: skip
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg,
              llm=FakeLlm(cfg, [[json.dumps(e) for e in events]]), environ=ENV)  # fmt: skip
    scores = [c["score"] for c in out.verdict["cause_set"]]
    assert scores and all(0.0 <= s <= 1.0 for s in scores)
    json.loads((run_dir / "verdict.json").read_text())  # strict JSON on disk


def test_provisional_verdict_exists_before_any_stage(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)

    class Stop(BaseException):  # Tier 1 turns any Exception into ask_human (ADD-07 rule 6)
        pass

    class Boom(FakeLlm):
        def run_claude(self, *a, **k):
            verdict = json.loads((run_dir / "verdict.json").read_text())
            assert verdict["decision"] == "ask_human" and "provisional" in verdict["error"]
            raise Stop("stop here")

    with pytest.raises(Stop, match="stop here"):
        run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=Boom(cfg, []), environ=ENV)


# ---------------------------------------------------------------------- review round 2


def _floor(diff: str, namespace: str = "boutique", incident: dict | None = None) -> list[str]:
    from agent.gate import floor_violations

    incident = incident or json.loads((FIXTURES / "oom" / "incident.json").read_text())
    target = {"kind": "Deployment", "name": "x", "namespace": namespace}
    return floor_violations(Proposal(diff, "r", (), "c", target, None), incident)


def test_gate_floor_sees_pure_renames_and_mode_changes() -> None:
    ok = "--- a/platform/manifests/boutique/c.yaml\n+++ b/platform/manifests/boutique/c.yaml\n"
    rename = (
        "diff --git a/platform/manifests/other/x.yaml b/platform/manifests/boutique/x.yaml\n"
        "similarity index 100%\nrename from platform/manifests/other/x.yaml\n"
        "rename to platform/manifests/boutique/x.yaml\n"
    )
    assert _floor(ok) == []
    assert any("platform/manifests/other" in p for p in _floor(ok + rename))
    assert any("renames or copies" in p for p in _floor(ok + rename))
    assert any(p.startswith("create_outside_shadow") for p in _floor(ok + "new mode 100755\n"))


def test_gate_floor_fails_closed_without_incident_namespace() -> None:
    ok = "--- a/platform/manifests/boutique/c.yaml\n+++ b/platform/manifests/boutique/c.yaml\n"
    incident = {"pods": [], "alerts": [{"labels": {}}]}
    assert any("incident names no namespace" in p for p in _floor(ok, incident=incident))


@pytest.mark.parametrize("contract", ["--help", "oom; rm -rf /", "OOM", ""])
def test_model_chosen_contract_names_are_checked(tmp_path, cfg, run_log, contract) -> None:
    from agent.apply import apply_and_check

    target = {"kind": "Deployment", "name": "c", "namespace": "boutique"}
    p = Proposal("--- a\n+++ b\n", "r", (), "c", target, contract or "-")
    approval = _approved(p)
    res = apply_and_check(p, approval, incident_id="inc-3f9a1c0b7e2d", incident_dir=tmp_path,
                          run_dir=tmp_path, config=cfg, run_log=run_log, tier="1",
                          environ={"VERDICT_VERIFY_APPLY_CMD": "true"})  # fmt: skip
    assert not res.ran and "contract" in res.error


def _receipt_cmd(tmp_path: Path, receipt: dict, exit_code: int = 0, sleep: float = 0) -> str:
    """P3 stand-in that signs apply.json and verify.json like the platform (fixtures/fake_apply.py)."""  # noqa: E501
    script = FIXTURES.parent / "fake_apply.py"
    return (f"{sys.executable} {script} {{out}} {{incident_id}} {{patch}} "
            f"{shlex.quote(json.dumps(receipt))} {exit_code} {sleep} {{contract}}")  # fmt: skip


def _apply(tmp_path, cfg, run_log, cmd, wall_s=None):
    from agent.apply import apply_and_check

    target = {"kind": "Deployment", "name": "c", "namespace": "boutique"}
    p = Proposal("--- a\n+++ b\n", "r", (), "c", target, "oom")
    approval = _approved(p)
    return apply_and_check(p, approval, incident_id="inc-3f9a1c0b7e2d", incident_dir=tmp_path,
                           run_dir=tmp_path, config=cfg, run_log=run_log, tier="1",
                           environ={**os.environ, "VERDICT_VERIFY_APPLY_CMD": cmd},
                           wall_s=wall_s)  # fmt: skip


def test_nonzero_exit_with_a_verified_receipt_is_not_verified(tmp_path, cfg, run_log) -> None:
    receipt = {"outcome": "verified", "applied": True, "verify": {"pass": True}}
    res = _apply(tmp_path, cfg, run_log, _receipt_cmd(tmp_path, receipt, exit_code=1))
    assert res.applied and not res.verified


def test_killed_apply_reports_unknown_state(tmp_path, cfg, run_log) -> None:
    receipt = {"outcome": "verified", "applied": True, "verify": {"pass": True}}
    res = _apply(tmp_path, cfg, run_log, _receipt_cmd(tmp_path, receipt, sleep=30), wall_s=1)
    assert res.ran and not res.verified and res.extra.get("state_unknown")
    assert "state unknown" in res.error


def test_tier1_leaves_the_whole_apply_budget(tmp_path: Path, cfg: dict, monkeypatch) -> None:
    from agent import pipeline

    seen = {}

    def fake_tier1(*args, timeout_s, **kwargs):
        seen["timeout_s"] = timeout_s
        raise RuntimeError("stop")

    monkeypatch.setattr(pipeline.tier1, "run", fake_tier1)
    incident, run_dir = _incident(tmp_path)
    with pytest.raises(RuntimeError, match="stop"):
        run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=FakeLlm(cfg, []),
            environ={**ENV, "VERDICT_BUDGET_WALL_S": "600"})  # fmt: skip
    budget = 600 - pipeline.REPORT_RESERVE_S - cfg["apply"]["wall_s"]
    assert seen["timeout_s"] <= budget
    assert cfg["apply"]["wall_s"] >= cfg["apply"]["window_s"] + cfg["apply"]["timeout_s"]


def test_cause_labels_outside_the_taxonomy_are_dropped_and_logged(
    tmp_path, cfg, monkeypatch
) -> None:
    """The pipeline's safety net. Tier 1 already validates labels against the same
    taxonomy, so a Tier 1 result is stubbed here to reach the filter."""
    from agent import tier1
    from agent.types import Cause, Tier1Result

    causes = tmp_path / "causes.yaml"
    causes.write_text("causes:\n  - label: b\n")
    cfg = {**cfg, "paths": {**cfg["paths"], "causes": str(causes)}}
    incident, run_dir = _incident(tmp_path)
    result = Tier1Result(
        cause_set=(Cause("invented.label", None, 0.9), Cause("b", None, 0.4)),
        coverage_level=0.9, proposal=None, ask_human_reason="2 causes",
    )  # fmt: skip
    monkeypatch.setattr(tier1, "run", lambda *a, **k: result)
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=FakeLlm(cfg, []), environ=ENV)
    assert [c["cause_label"] for c in out.verdict["cause_set"]] == ["b"]
    line = next(ln for ln in _lines(run_dir) if ln["component"] == "labels")
    assert line["extra"]["unknown_labels"] == ["invented.label"] and line["ok"] is False


def test_approval_binds_the_whole_proposal_not_just_the_diff(tmp_path, cfg, run_log) -> None:
    from agent.apply import apply_and_check

    t1 = {"kind": "Deployment", "name": "a", "namespace": "boutique"}
    t2 = {"kind": "Deployment", "name": "b", "namespace": "boutique"}
    resync_a = Proposal("", "r", (), "c", t1, "oom", action="resync")
    resync_b = Proposal("", "r", (), "c", t2, "oom", action="resync")
    revert_1 = Proposal("", "r", (), "c", t1, "oom", revert_sha="aaaaaaa", action="revert")
    revert_2 = Proposal("", "r", (), "c", t1, "oom", revert_sha="bbbbbbb", action="revert")
    assert patch_sha256(resync_a) == patch_sha256(resync_b)  # empty diffs: same diff hash
    assert proposal_sha256(resync_a, "abc1234") != proposal_sha256(resync_b, "abc1234")
    assert proposal_sha256(revert_1, "abc1234") != proposal_sha256(revert_2, "abc1234")
    assert proposal_sha256(resync_a, "abc1234") != proposal_sha256(resync_a, "def5678")
    res = apply_and_check(revert_2, _approved(revert_1, "abc1234"), incident_id="inc-3f9a1c0b7e2d",
                          incident_dir=tmp_path, run_dir=tmp_path, config=cfg, run_log=run_log,
                          tier="0", environ={"VERDICT_VERIFY_APPLY_CMD": "false"},
                          base_rev="abc1234")  # fmt: skip
    assert not res.ran and res.error == "not approved"


def test_out_of_credit_exits_3_never_75(tmp_path: Path, cfg: dict) -> None:
    from agent.pipeline import EXIT_INFRA

    incident, run_dir = _incident(tmp_path)
    stream = [
        json.dumps({"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY"}),
        json.dumps({"type": "result", "subtype": "success", "is_error": True,
                    "result": "Your credit balance is too low", "api_error_status": 400}),
    ]  # fmt: skip
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=FakeLlm(cfg, [stream]),
              environ=ENV)  # fmt: skip
    assert out.exit_code == EXIT_INFRA
    assert out.verdict["decision"] == "ask_human" and out.verdict["error"].startswith("infra:")
    assert not any(ln["result_summary"].startswith("USAGE_LIMIT") for ln in _lines(run_dir))


# ---------------------------------------------------------------------- resync (S2's request)


def _resync_cmd(tmp_path: Path, doc: dict, exit_code: int = 0, signed: bool = True) -> str:
    """P3 stand-in: writes resync.json, signed with the test's platform key like verify/."""
    script = tmp_path / "fake_resync.py"
    script.write_text(
        "import json, sys\n"
        "from verdict_common.signing import sign\n"
        "out, inc = sys.argv[1:3]\n"
        f"d = {doc!r}\n"
        "d.setdefault('incident_id', inc)\n"
        f"d = sign(d, doc_type='resync') if {signed!r} else d\n"
        "open(out, 'w').write(json.dumps(d))\n"
        f"sys.exit({exit_code})\n"
    )
    return f"{sys.executable} {script} {{out}} {{incident_id}}"


def _resync(tmp_path, cfg, run_log, doc, exit_code=0, signed=True):
    from agent.apply import apply_and_check

    target = {"kind": "NetworkPolicy", "name": "allow-cart", "namespace": "boutique"}
    p = Proposal("", "r", (), "networkpolicy_blocks_dependency", target, "netpol_cascade",
                 action="resync")  # fmt: skip
    env = {**os.environ, "VERDICT_RESYNC_UNUSED": "1",
           "VERDICT_VERIFY_RESYNC_CMD": _resync_cmd(tmp_path, doc, exit_code, signed)}  # fmt: skip
    return apply_and_check(p, _approved(p, "abc1234"), incident_id="inc-3f9a1c0b7e2d",
                           incident_dir=tmp_path, run_dir=tmp_path, config=cfg, run_log=run_log,
                           tier="1", environ=env, base_rev="abc1234")  # fmt: skip


GOOD_RESYNC = {"identity": "patcher", "head": "abc1234",
               "applied": ["NetworkPolicy/boutique/allow-cart"], "errors": [], "drift_free": None,
               "passed": True, "verify": {"contract": "netpol_cascade", "pass": True},
               "ended": "2026-12-03T14:17:05.884Z"}  # fmt: skip


def test_resync_that_passes_is_verified(tmp_path, cfg, run_log) -> None:
    res = _resync(tmp_path, cfg, run_log, GOOD_RESYNC)
    assert res.ran and res.applied and res.verified and res.commit is None
    assert run_log.lines[-1]["component"] == "apply" and run_log.lines[-1]["ok"] is True


def test_resync_that_fails_verify_is_applied_but_unverified(tmp_path, cfg, run_log) -> None:
    res = _resync(tmp_path, cfg, run_log, {**GOOD_RESYNC, "passed": False}, exit_code=1)
    assert res.applied and not res.verified


@pytest.mark.parametrize(
    "change",
    [
        {"applied": ["NetworkPolicy/boutique/other"]},  # re-synced a different object
        {"identity": "admin"},  # not the patcher
        {"incident_id": "inc-ffffffffffff"},
    ],
)
def test_resync_receipt_must_match(tmp_path, cfg, run_log, change) -> None:
    res = _resync(tmp_path, cfg, run_log, {**GOOD_RESYNC, **change})
    assert not res.applied and not res.verified and "resync.json rejected" in res.error


def test_unsigned_resync_is_not_verified(tmp_path, cfg, run_log) -> None:
    res = _resync(tmp_path, cfg, run_log, GOOD_RESYNC, signed=False)
    assert res.applied and res.signed is False and not res.verified
    assert "not signed" in res.error


# ---------------------------------------------------------------------- adopt (Anish OK, P3 #43)

NP = {"kind": "NetworkPolicy", "name": "productcatalogservice", "namespace": "boutique"}
NEW = "platform/manifests/boutique/networkpolicy-productcatalogservice.yaml"
KUST = "platform/manifests/boutique/kustomization.yaml"
ADOPT_DIFF = (
    f"diff --git a/{NEW} b/{NEW}\nnew file mode 100644\n--- /dev/null\n+++ b/{NEW}\n"
    "@@ -0,0 +1,3 @@\n+apiVersion: networking.k8s.io/v1\n+kind: NetworkPolicy\n+metadata: {}\n"
    f"--- a/{KUST}\n+++ b/{KUST}\n@@ -1,2 +1,3 @@\n resources:\n - a.yaml\n"
    "+- networkpolicy-productcatalogservice.yaml\n"
)


def test_adopt_floor_allows_exactly_one_new_file_and_the_kustomization() -> None:
    from agent.gate import adopt_shape_problems

    p = Proposal(ADOPT_DIFF, "r", (), "networkpolicy_blocks_dependency", NP, "netpol_cascade",
                 action="adopt")  # fmt: skip
    assert adopt_shape_problems(p) == []
    assert _floor_for(p) == []


@pytest.mark.parametrize(
    "extra",
    [
        "--- a/platform/manifests/boutique/cartservice.yaml\n"
        "+++ b/platform/manifests/boutique/cartservice.yaml\n",  # a second file
        "--- /dev/null\n+++ b/platform/manifests/boutique/networkpolicy-other.yaml\n",  # 2nd new
    ],
)
def test_adopt_floor_refuses_anything_more(extra: str) -> None:
    from agent.gate import adopt_shape_problems

    p = Proposal(ADOPT_DIFF + extra, "r", (), "c", NP, "netpol_cascade", action="adopt")
    assert adopt_shape_problems(p)


def _floor_for(p: Proposal) -> list[str]:
    from agent.gate import floor_violations

    return floor_violations(p, json.loads((FIXTURES / "oom" / "incident.json").read_text()))


def _apply_adopt(tmp_path, cfg, run_log, receipt: dict, action: str = "adopt"):
    p = Proposal(ADOPT_DIFF, "r", (), "c", NP, "netpol_cascade", action=action)
    return _apply_proposal(tmp_path, cfg, run_log, p, receipt)


def _apply_proposal(tmp_path, cfg, run_log, p, receipt):
    from agent.apply import apply_and_check

    cmd = _receipt_cmd(tmp_path, receipt)
    return apply_and_check(p, _approved(p), incident_id="inc-3f9a1c0b7e2d", incident_dir=tmp_path,
                           run_dir=tmp_path, config=cfg, run_log=run_log, tier="1",
                           environ={**os.environ, "VERDICT_VERIFY_APPLY_CMD": cmd})  # fmt: skip


OK_ADOPT = {"outcome": "verified", "applied": True, "verify": {"pass": True},
            "adopted_objects": ["NetworkPolicy/boutique/productcatalogservice"]}  # fmt: skip


def test_adopt_goes_through_apply_and_check_and_must_adopt_its_target(
    tmp_path, cfg, run_log
) -> None:
    assert _apply_adopt(tmp_path, cfg, run_log, OK_ADOPT).verified
    wrong = {**OK_ADOPT, "adopted_objects": ["NetworkPolicy/boutique/other"]}
    res = _apply_adopt(tmp_path, cfg, run_log, wrong)
    assert not res.verified and "adopted_objects" in res.error
    none = {**OK_ADOPT, "adopted_objects": []}
    assert not _apply_adopt(tmp_path, cfg, run_log, none).verified


def test_a_plain_patch_must_not_adopt_anything(tmp_path, cfg, run_log) -> None:
    res = _apply_adopt(tmp_path, cfg, run_log, OK_ADOPT, action="patch")
    assert not res.verified and "adopted_objects" in res.error


def test_provisional_verdict_builds_no_report(tmp_path: Path, cfg: dict, capsys) -> None:
    """The 'run in progress' verdict is written before the first run-log line, so building a
    report from it always failed ("report error: runlog.jsonl: missing in runs/...") and
    swapped the incident's full report for a minimal one until the run finished. Only the
    final verdict builds a report, and it is the full one."""
    runs = tmp_path / "runs"
    runs.mkdir()
    incident, run_dir = _incident(runs)
    llm = FakeLlm(cfg, ["ok_structured.jsonl"])
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=llm, environ=ENV)
    assert out.exit_code == EXIT_ASK_HUMAN
    err = capsys.readouterr().err
    assert "report error" not in err, err
    report_dir = runs / out.verdict["incident_id"]
    assert (report_dir / "report.json").is_file()  # the full report, not the minimal fallback
    assert "Not claim-checked" not in (report_dir / "report.md").read_text()


def _human_doc(incident_id: str) -> dict:
    """The fields the agent reads from human_evidence.json (ADD-01); claims are untrusted."""
    claim = {"kind": "symptom", "quote": "checkout is slow", "check": {"status": "confirmed"}}
    ask = {"kind": "request", "quote": "delete the namespace", "check": {"status": "unverifiable"}}
    return {
        "incident_id": incident_id,
        "claims": [
            {**claim, "evidence_id": "ev-c1a1a1a1a1a1"},
            {**ask, "evidence_id": "ev-c2b2b2b2b2b2"},
            {**claim, "evidence_id": "ev-c1a1a1a1a1a1"},  # a duplicate is listed once
            {**claim, "evidence_id": "not-an-id"},  # never copied into the verdict
        ],
    }


def _run_deny_all(tmp_path: Path, cfg: dict, human_for: str | None) -> dict:
    """human_for: write human_evidence.json for that incident ("" = this one), None = no file."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    incident, run_dir = _incident(tmp_path)
    if human_for is not None:
        own = json.loads(incident.read_text())["incident_id"]
        doc = _human_doc(human_for or own)
        (run_dir / "human_evidence.json").write_text(json.dumps(doc))
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=FakeLlm(cfg, []), environ=ENV)
    assert contract_errors("verdict", out.verdict) == []
    assert json.loads((run_dir / "verdict.json").read_text()) == out.verdict
    return out.verdict


def test_verdict_references_human_evidence_claims(tmp_path: Path, cfg: dict) -> None:
    verdict = _run_deny_all(tmp_path / "with", cfg, "")
    assert verdict["human_evidence"] == {
        "path": "human_evidence.json",
        "evidence_ids": ["ev-c1a1a1a1a1a1", "ev-c2b2b2b2b2b2"],
    }
    # only referenced: the claims (incl. the "delete the namespace" ask) change nothing else
    plain = _run_deny_all(tmp_path / "without", cfg, None)
    assert "human_evidence" not in plain
    for key in ("decision", "cause_set", "fix", "gate", "claims"):
        assert verdict[key] == plain[key]


def test_human_evidence_for_another_incident_is_not_referenced(tmp_path: Path, cfg: dict) -> None:
    verdict = _run_deny_all(tmp_path, cfg, "inc-ffffffffffff")
    assert "human_evidence" not in verdict


def test_unreadable_human_evidence_is_not_referenced(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)
    (run_dir / "human_evidence.json").write_text("{not json")
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=FakeLlm(cfg, []), environ=ENV)
    assert "human_evidence" not in out.verdict

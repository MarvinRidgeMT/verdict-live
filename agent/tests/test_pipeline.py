"""Pipeline paths that need injected failures: usage limits, missing evidence, approvals."""

import json
import shutil
from pathlib import Path

import pytest

from agent.gate import approve, patch_sha256
from agent.llm import USAGE_LIMIT_MARK, FakeLlm
from agent.pipeline import EXIT_ASK_HUMAN, EXIT_USAGE_LIMIT, RunArgs, contract_errors, run
from agent.types import Approval, GateResult, Proposal

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "incidents"
RUN_ID = "run-0a1b2c3d4e5f"
ENV = {"PATH": "/usr/bin:/bin", "RUN_ID": RUN_ID}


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
    approval = Approval("auto", True, True, "x", None, patch_sha256(p))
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


def test_gate_floor_allows_an_edit_in_the_incident_namespace(run_log) -> None:
    from agent.gate import check

    incident = json.loads((FIXTURES / "oom" / "incident.json").read_text())
    diff = "--- a/platform/manifests/boutique/c.yaml\n+++ b/platform/manifests/boutique/c.yaml\n"
    target = {"kind": "Deployment", "name": "c", "namespace": "boutique"}
    res = check(Proposal(diff, "r", (), "c", target, None), incident, config={},
                run_log=run_log, sie_on=True)  # fmt: skip
    assert res.decision == "allow"


def test_no_time_left_skips_tier1(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)
    out = run(RunArgs(incident, run_dir, "auto-approve-if-gate-passes"), cfg=cfg,
              llm=FakeLlm(cfg, []), environ={**ENV, "VERDICT_BUDGET_WALL_S": "40"})  # fmt: skip
    assert out.exit_code == EXIT_ASK_HUMAN and "no time left" in out.verdict["error"]


def test_nan_scores_from_the_model_are_dropped(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)
    answer = {"cause_set": [{"cause_label": "a", "target": None, "score": float("nan"),
                             "evidence_ids": []},
                            {"cause_label": "b", "target": None, "score": 0.4,
                             "evidence_ids": []}],
              "proposal": None, "no_action": False}  # fmt: skip
    events = [
        {"type": "system", "subtype": "init", "apiKeySource": "none"},
        {"type": "result", "subtype": "success", "is_error": False, "structured_output": answer,
         "num_turns": 1, "modelUsage": {}},
    ]  # fmt: skip
    out = run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg,
              llm=FakeLlm(cfg, [[json.dumps(e) for e in events]]), environ=ENV)  # fmt: skip
    assert [c["cause_label"] for c in out.verdict["cause_set"]] == ["b"]
    json.loads((run_dir / "verdict.json").read_text())  # strict JSON on disk


def test_provisional_verdict_exists_before_any_stage(tmp_path: Path, cfg: dict) -> None:
    incident, run_dir = _incident(tmp_path)

    class Boom(FakeLlm):
        def run_claude(self, *a, **k):
            verdict = json.loads((run_dir / "verdict.json").read_text())
            assert verdict["decision"] == "ask_human" and "provisional" in verdict["error"]
            raise RuntimeError("stop here")

    with pytest.raises(RuntimeError, match="stop here"):
        run(RunArgs(incident, run_dir, "deny-all"), cfg=cfg, llm=Boom(cfg, []), environ=ENV)

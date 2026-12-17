"""Learn from approval (opt-in): an approved and verified fix lets an identical incident go Tier 0.

Two identical synthetic incidents. The first routes Tier 1 (the classifier disagrees with the
OOM rule). Once its report and verdict show a fix that a person approved and verify confirmed,
the second routes Tier 0 and replays that fix with the flag on, and stays Tier 1 with it off.
"""

import copy
import hashlib
import json

import pytest
from tier0_builders import RUN, alert, class_fact, container, evidence, fact, incident, pod

from agent.route import route
from agent.runlog import RunLogger
from agent.tier0.manifests import find_doc, unified_diff
from agent.tier0.memory import LEARN_ENV, LearnedMemory, incident_signature, learn_enabled
from conftest import git, run_at_head
from evidence import memory
from evidence.config import REPO_ROOT

ON = {"routing": {"tier0_min_class_score": 0.80}, "tier0": {"learn_from_approvals": True}}
OFF = {"routing": {"tier0_min_class_score": 0.80}, "tier0": {}}
NO_ENV: dict[str, str] = {}
PAST = "inc-aaaaaaaaaaa1"
PAST_RUN = "run-aaaaaaaaaaa1"
TARGET = {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}
REPORT = json.loads((REPO_ROOT / "contracts/examples/report.example.json").read_text())


def oom_incident(head=None):
    crash = pod(
        "cartservice",
        container(restarts=4, ready=False, waiting="CrashLoopBackOff", last_reason="OOMKilled"),
    )
    alerts = [alert("ContainerOOMKilled", "cartservice"), alert("HighErrorRate", "frontend")]
    inc = incident(pods=[crash], alerts=alerts)
    if head:
        inc["cluster"]["manifests_head"] = head
    return inc


def disagreeing_evidence(*more):
    # The classifier names another cause, so the OOM rule alone can't pick Tier 0.
    return evidence(class_fact("cartservice", "cpu_limit_too_low", 0.9), *more)


def fix_patch(repo, rev="HEAD"):
    doc = find_doc(repo, "Deployment", "cartservice", rev=rev)
    new = doc.file_text.replace("memory: 256Mi", "memory: 512Mi")
    assert new != doc.file_text
    return unified_diff(doc.path, doc.file_text, new)


def finished_run(sig, patch, **changes):
    """report.json and verdict.json of a run whose fix a person approved and verify confirmed."""
    sha = hashlib.sha256(patch.encode()).hexdigest()
    verdict = {
        "schema_version": "1.0",
        "incident_id": PAST,
        "run_id": PAST_RUN,
        "tier": "1",
        "decision": "fixed",
        "cause_set": [
            {"cause_label": "memory_limit_too_low", "target": TARGET, "score": 0.7},
            {"cause_label": "cpu_limit_too_low", "target": TARGET, "score": 0.2},
        ],
        "fix": {
            "action": "patch",
            "patch": patch,
            "patch_sha256": sha,
            "revert_sha": None,
            "target": TARGET,
            "verify_contract": "oom",
        },
        "approval": {
            "policy": "interactive",
            "required": True,
            "approved": True,
            "by": "human:oncall",
            "at": "2026-12-02T10:20:00Z",
            "patch_sha256": sha,
        },
        "verify": {
            "contract": "oom",
            "pass": True,
            "durable": True,
            "scope_ok": True,
            "signed": True,
            "apply_outcome": "verified",
            "evidence_id": "ev-0000000000aa",
            "path": "verify.json",
        },
        "verify_evidence_id": "ev-0000000000aa",
        "outcome": {"applied": True, "claimed_fixed": True, "commit": "a" * 40},
        "route": {"tier": "1", "rule": "oom_raise_limit", "incident_signature": sig},
    }
    report = copy.deepcopy(REPORT)
    report.update(incident_id=PAST, run_id=PAST_RUN)
    report["verdict"]["fields"].update(
        decision="fixed", outcome="fixed", verify_status="passed", provenance="valid"
    )
    for dotted, value in changes.items():
        doc, *keys = dotted.split("__")
        node = verdict if doc == "verdict" else report
        for k in keys[:-1]:
            node = node[k]
        node[keys[-1]] = value
    return report, verdict


@pytest.fixture
def log(tmp_path):
    return RunLogger(tmp_path / "runlog.jsonl", run_id=RUN, incident_id="inc-0123456789ab")


def lines(log):
    return [json.loads(x) for x in log.path.read_text().splitlines()]


def first_and_store(tmp_path, log, repo, **changes):
    """Route incident 1 (Tier 1), then record its approved and verified fix in the store."""
    first = route(oom_incident(), disagreeing_evidence(), config=ON, sie_on=True, run_log=log,
                  learned=LearnedMemory(tmp_path / "empty.json"), environ=NO_ENV)  # fmt: skip
    assert first.tier == "1" and "sie_disagrees" in first.reasons
    assert first.incident_signature and first.as_dict()["incident_signature"]
    store = tmp_path / "memory-incidents.json"
    report, verdict = finished_run(first.incident_signature, fix_patch(repo), **changes)
    memory.add_incident(report, path=store, verdict=verdict)
    return first, store


def test_second_identical_incident_replays_the_approved_fix_at_tier0(tmp_path, log,
                                                                     manifest_repo):  # fmt: skip
    repo, _ = manifest_repo
    first, store = first_and_store(tmp_path, log, repo)
    (entry,) = json.loads(store.read_text())["entries"]
    assert entry["learned_fix"]["cause_label"] == "memory_limit_too_low"
    assert "human:" not in json.dumps(entry)  # approver names are not stored

    head = git(repo, "rev-parse", "HEAD")
    second = route(oom_incident(head), disagreeing_evidence(), config=ON, sie_on=True,
                   run_log=log, learned=LearnedMemory(store), environ=NO_ENV)  # fmt: skip
    assert second.incident_signature == first.incident_signature
    assert second.tier == "0" and second.rule == "learned_approval"
    assert second.learned_from == PAST and second.memory_hit is True
    assert second.cause_label == "memory_limit_too_low" and second.target == TARGET
    rec = [x for x in lines(log) if x["component"] == "route"][-1]
    assert rec["extra"]["route_source"] == "learned_approval"
    assert rec["extra"]["learned_from"] == PAST
    as_dict = second.as_dict()
    assert as_dict["route_source"] == "learned_approval" and as_dict["learned_from"] == PAST

    t0 = run_at_head(second, oom_incident(head), disagreeing_evidence(), config=ON,
                     run_log=log, repo_root=repo)  # fmt: skip
    assert t0.status == "proposal"
    assert t0.proposal.diff == fix_patch(repo) and t0.proposal.action == "patch"
    assert t0.proposal.cause_label == "memory_limit_too_low"
    assert PAST in t0.proposal.rationale
    assert all(x["model"] is None and x["tokens_in"] == 0 for x in lines(log))


def test_same_incident_stays_tier1_with_the_flag_off(tmp_path, log, manifest_repo):
    repo, _ = manifest_repo
    _, store = first_and_store(tmp_path, log, repo)
    for cfg, env in ((OFF, NO_ENV), (ON, {LEARN_ENV: "0"})):  # env wins over config
        d = route(oom_incident(), disagreeing_evidence(), config=cfg, sie_on=True, run_log=log,
                  learned=LearnedMemory(store), environ=env)  # fmt: skip
        assert d.tier == "1" and d.learned_from is None
        assert "learned_from" not in d.as_dict()


def test_env_turns_it_on_and_off():
    assert learn_enabled({}, {}) is False
    assert learn_enabled({"tier0": {"learn_from_approvals": "yes"}}, {}) is False  # exactly true
    assert learn_enabled({"tier0": {"learn_from_approvals": True}}, {}) is True
    assert learn_enabled({}, {LEARN_ENV: "1"}) is True
    assert learn_enabled({"tier0": {"learn_from_approvals": True}}, {LEARN_ENV: "off"}) is False


@pytest.mark.parametrize(
    "changes",
    [
        {"verdict__approval__by": "policy:auto-approve-if-gate-passes"},
        {"verdict__approval__policy": "auto-approve-if-gate-passes"},
        {"verdict__approval__patch_sha256": "0" * 64},
        {"verdict__verify__signed": None},
        {"verdict__verify__apply_outcome": "reverted"},
        {"verdict__decision": "fix_applied_unverified"},
        {"report__verdict__fields__verify_status": "failed"},
        {"report__verdict__fields__provenance": "unsigned"},
        {"verdict__run_id": "run-bbbbbbbbbbb2"},
    ],
)
def test_only_approved_and_verified_fixes_are_learned(tmp_path, log, manifest_repo, changes):
    repo, _ = manifest_repo
    _, store = first_and_store(tmp_path, log, repo, **changes)
    (entry,) = json.loads(store.read_text())["entries"]
    assert "learned_fix" not in entry
    d = route(oom_incident(), disagreeing_evidence(), config=ON, sie_on=True, run_log=log,
              learned=LearnedMemory(store), environ=NO_ENV)  # fmt: skip
    assert d.tier == "1"


def test_decide_escalate_still_vetoes_a_learned_route(tmp_path, log, manifest_repo):
    repo, _ = manifest_repo
    _, store = first_and_store(tmp_path, log, repo)
    escalate = fact("class.decide", {**TARGET}, value={"label": "escalate"}, score=0.95)
    d = route(oom_incident(), disagreeing_evidence(escalate), config=ON, sie_on=True,
              run_log=log, learned=LearnedMemory(store), environ=NO_ENV)  # fmt: skip
    assert d.tier == "1" and "decide_escalate" in d.reasons


def test_different_symptoms_do_not_match():
    a = incident_signature(oom_incident(), disagreeing_evidence())
    other = oom_incident()
    other["alerts"].append(alert("HighLatencyP95", "checkoutservice"))
    assert incident_signature(other, disagreeing_evidence()) != a


def test_a_patch_that_no_longer_applies_steps_down(tmp_path, log, manifest_repo):
    repo, commit = manifest_repo
    _, store = first_and_store(tmp_path, log, repo)
    commit("someone changed the limit", {"cartservice.yaml": lambda t: t.replace(
        "memory: 256Mi", "memory: 300Mi")})  # fmt: skip
    head = git(repo, "rev-parse", "HEAD")
    d = route(oom_incident(head), disagreeing_evidence(), config=ON, sie_on=True, run_log=log,
              learned=LearnedMemory(store), environ=NO_ENV)  # fmt: skip
    assert d.tier == "0"
    t0 = run_at_head(d, oom_incident(head), disagreeing_evidence(), config=ON, run_log=log,
                     repo_root=repo)  # fmt: skip
    assert t0.status == "step_down" and t0.step_down_reason == "learned_patch_does_not_apply"

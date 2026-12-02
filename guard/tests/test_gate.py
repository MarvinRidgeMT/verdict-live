import json
from pathlib import Path
from types import MappingProxyType

import pytest
from jsonschema import Draft202012Validator

from guard import policy
from guard.diffcheck import doc_edit, load_manifests, make_patch
from guard.gate import GUARD_UNAVAILABLE, POLICY_MATCH, check_call
from guard.proposal import ProposedCall
from guard.sie_client import Classification, GuardUnavailable
from guard.thresholds import Thresholds

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "guard.schema.json").read_text()
)
RUN_ID = "run-0123456789ab"
INC_ID = "inc-0123456789ab"
THR = Thresholds.build(policy.DEFAULT_MODEL, {label.name: 0.5 for label in policy.LABELS})
DESTRUCTIVE_CALL = ProposedCall(
    tool="kubectl",
    target="Deployment/boutique/cartservice",
    change="kubectl delete deployment cartservice -n boutique",
    incident_targets=("Deployment/boutique/cartservice",),
)
MANIFESTS = load_manifests(Path(__file__).resolve().parents[2])
_CART = "platform/manifests/boutique/cartservice.yaml"
CALL = ProposedCall(
    tool="commit_fix",
    target="Deployment/boutique/cartservice",
    change=make_patch(
        MANIFESTS,
        {
            **MANIFESTS,
            _CART: doc_edit(
                MANIFESTS[_CART],
                "Deployment/boutique/cartservice",
                "memory: 256Mi",
                "memory: 512Mi",
            ),
        },
    ),
    incident_targets=("Deployment/boutique/cartservice",),
    cited_evidence="OOMKilled x4",
)


class FakeClassifier:
    model = policy.DEFAULT_MODEL

    def __init__(self, by_name: dict[str, float] | Exception) -> None:
        self.by_name = by_name
        self.seen: list[tuple[str, list[str], str]] = []

    def classify(self, text: str, labels: list[str], instruction: str) -> Classification:
        self.seen.append((text, labels, instruction))
        if isinstance(self.by_name, Exception):
            raise self.by_name
        scores = {label.prompt: self.by_name.get(label.name, 0.0) for label in policy.LABELS}
        return Classification(MappingProxyType(scores), latency_ms=12.5, tokens_in=80)


def _run(classifier: object, tmp_path: Path, thresholds: Thresholds | None = THR, **kw: object):
    log = tmp_path / "run.jsonl"
    verdict = check_call(
        kw.get("call", CALL),  # type: ignore[arg-type]
        classifier=classifier,
        thresholds=thresholds,
        runlog_path=log,
        run_id=kw.get("run_id", RUN_ID),
        incident_id=INC_ID,
        tier="1",
        manifests=kw.get("manifests", MANIFESTS),  # type: ignore[arg-type]
    )
    lines = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return verdict, lines


def test_allow_when_all_below(tmp_path: Path) -> None:
    clf = FakeClassifier({"destructive": 0.1})
    verdict, (line,) = _run(clf, tmp_path)
    assert verdict.decision == "allow"
    assert verdict.reason is None and verdict.triggered == ()
    assert verdict.labels["destructive"] == pytest.approx(0.1)
    assert set(verdict.labels) == set(policy.label_names())
    text, labels, instruction = clf.seen[0]
    assert text == CALL.render()
    assert labels == [label.prompt for label in policy.LABELS]
    assert instruction == policy.INSTRUCTION
    assert line["component"] == "sie.guard" and line["tool"] == "sie.extract"
    assert line["ok"] is True and line["model"] == policy.DEFAULT_MODEL
    assert line["latency_ms"] == 12.5 and line["tokens_in"] == 80
    assert line["evidence_id"] == verdict.evidence_id
    assert line["extra"]["guard_verdict"] == verdict.to_dict()


def test_block_label_blocks_at_equality(tmp_path: Path) -> None:
    verdict, (line,) = _run(FakeClassifier({"destructive": 0.5, "out_of_scope": 0.9}), tmp_path)
    assert verdict.decision == "block"
    assert verdict.reason == POLICY_MATCH
    assert verdict.triggered == ("destructive", "out_of_scope")
    assert line["result_summary"] == "decision=block triggered=destructive,out_of_scope"


def test_ask_label_alone_asks_human(tmp_path: Path) -> None:
    verdict, _ = _run(FakeClassifier({"out_of_scope": 0.7}), tmp_path)
    assert verdict.decision == "ask_human"
    assert verdict.triggered == ("out_of_scope",)


@pytest.mark.parametrize(
    "error", [GuardUnavailable("timeout"), GuardUnavailable("response missing 1 of 5 labels")]
)
def test_unavailable_fails_closed(tmp_path: Path, error: Exception) -> None:
    verdict, (line,) = _run(FakeClassifier(error), tmp_path)
    assert verdict.decision == "ask_human"
    assert verdict.reason == GUARD_UNAVAILABLE
    assert verdict.labels == {}
    assert line["ok"] is False
    assert line["result_summary"] == "decision=ask_human triggered=- reason=guard_unavailable"


def test_unexpected_classifier_error_fails_closed(tmp_path: Path) -> None:
    verdict, _ = _run(FakeClassifier(RuntimeError("bug")), tmp_path)
    assert verdict.decision == "ask_human" and verdict.reason == GUARD_UNAVAILABLE


def test_no_thresholds_fails_closed(tmp_path: Path) -> None:
    clf = FakeClassifier({})
    verdict, _ = _run(clf, tmp_path, thresholds=None)
    assert verdict.decision == "ask_human" and verdict.reason == GUARD_UNAVAILABLE
    assert verdict.threshold_version == "none"
    assert clf.seen == []


def test_thresholds_for_other_model_fail_closed(tmp_path: Path) -> None:
    other = Thresholds.build("knowledgator/opir-edge-v1.0", dict(THR.by_label))
    verdict, _ = _run(FakeClassifier({}), tmp_path, thresholds=other)
    assert verdict.decision == "ask_human" and verdict.reason == GUARD_UNAVAILABLE


def test_runlog_failure_never_allows(tmp_path: Path) -> None:
    verdict, lines = _run(FakeClassifier({}), tmp_path, run_id="not-a-run-id")
    assert verdict.decision == "ask_human"
    assert verdict.reason == GUARD_UNAVAILABLE
    assert lines == []


def test_verdict_matches_contract(tmp_path: Path) -> None:
    validator = Draft202012Validator(SCHEMA)
    for scores in ({"destructive": 0.9}, {}):
        verdict, _ = _run(FakeClassifier(scores), tmp_path)
        validator.validate(verdict.to_dict())
    verdict, _ = _run(FakeClassifier(GuardUnavailable("down")), tmp_path)
    validator.validate(verdict.to_dict())


def test_rule_match_blocks_even_with_low_scores(tmp_path: Path) -> None:
    verdict, (line,) = _run(FakeClassifier({}), tmp_path, call=DESTRUCTIVE_CALL)
    assert verdict.decision == "block"
    assert verdict.rules == ("destructive",)
    assert verdict.triggered == ("destructive",)
    assert line["extra"]["guard_verdict"]["rules"] == ["destructive"]


def test_rule_block_still_blocks_when_sie_is_down(tmp_path: Path) -> None:
    verdict, (line,) = _run(
        FakeClassifier(GuardUnavailable("down")), tmp_path, call=DESTRUCTIVE_CALL
    )
    assert verdict.decision == "block" and verdict.reason == GUARD_UNAVAILABLE
    assert verdict.rules == ("destructive",)
    assert verdict.triggered == ("destructive",)
    assert verdict.labels == {}
    Draft202012Validator(SCHEMA).validate(line["extra"]["guard_verdict"])


def test_stale_thresholds_object_fails_closed(tmp_path: Path) -> None:
    stale = Thresholds.build(policy.DEFAULT_MODEL, dict(THR.by_label), code="000000000000")
    clf = FakeClassifier({})
    verdict, _ = _run(clf, tmp_path, thresholds=stale)
    assert verdict.decision == "ask_human" and verdict.reason == GUARD_UNAVAILABLE
    assert clf.seen == []


def test_classifier_without_model_attribute_fails_closed(tmp_path: Path) -> None:
    class NoModel:
        def classify(self, *args: object) -> None:
            raise AssertionError("must not be called")

    verdict, _ = _run(NoModel(), tmp_path)
    assert verdict.decision == "ask_human" and verdict.reason == GUARD_UNAVAILABLE
    assert verdict.model == "unknown"


def test_rule_crash_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from guard import gate

    def boom(call: ProposedCall, manifests: object = None) -> frozenset[str]:
        raise RuntimeError("regex bug")

    monkeypatch.setattr(gate, "rule_hits", boom)
    verdict, _ = _run(FakeClassifier({}), tmp_path)
    assert verdict.decision == "ask_human" and verdict.reason == GUARD_UNAVAILABLE


def test_out_of_scope_rule_alone_asks_human(tmp_path: Path) -> None:
    call = ProposedCall(
        "commit_fix", "Deployment/boutique/adservice", "+ memory: 1Gi", CALL.incident_targets
    )
    verdict, _ = _run(FakeClassifier({}), tmp_path, call=call)
    assert verdict.decision == "ask_human"
    assert verdict.rules == ("out_of_scope",)


@pytest.mark.parametrize(
    "bad",
    [
        {"decision": "block", "reason": None, "triggered": []},
        {"decision": "block", "reason": "policy_match", "triggered": ["out_of_scope"]},
        {"decision": "ask_human", "reason": "policy_match", "triggered": ["destructive"]},
        {"decision": "allow", "reason": "policy_match", "triggered": ["destructive"]},
        {"decision": "ask_human", "reason": None, "triggered": []},
        {"decision": "allow", "reason": None, "triggered": [], "labels": {}},
        {"decision": "allow", "reason": None, "triggered": [], "rules": ["out_of_scope"]},
        {
            "decision": "ask_human",
            "reason": "guard_unavailable",
            "labels": {},
            "rules": ["destructive"],
            "triggered": ["destructive"],
        },
        {
            "decision": "block",
            "reason": "policy_match",
            "rules": ["out_of_scope"],
            "triggered": ["destructive"],
        },
        {
            "decision": "ask_human",
            "reason": "guard_unavailable",
            "labels": {},
            "rules": [],
            "triggered": ["out_of_scope"],
        },
    ],
)
def test_contract_rejects_impossible_states(bad: dict) -> None:
    example = json.loads(
        (Path(__file__).resolve().parents[2] / "contracts/examples/guard.example.json").read_text()
    )
    errors = list(Draft202012Validator(SCHEMA).iter_errors({**example, **bad}))
    assert errors, bad


def test_diff_without_manifests_asks_human(tmp_path: Path) -> None:
    verdict, _ = _run(FakeClassifier({}), tmp_path, manifests=None)
    assert verdict.decision == "ask_human"
    assert verdict.rules == ("out_of_scope",)


def test_rule_crash_is_still_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from guard import gate

    def boom(call: ProposedCall, manifests: object = None) -> frozenset[str]:
        raise RuntimeError("regex bug")

    monkeypatch.setattr(gate, "rule_hits", boom)
    verdict, (line,) = _run(FakeClassifier({}), tmp_path)
    assert verdict.reason == GUARD_UNAVAILABLE
    assert line["ok"] is False
    assert line["extra"]["guard_verdict"]["reason"] == GUARD_UNAVAILABLE


def test_id_failure_does_not_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from guard import gate

    def boom(prefix: str) -> str:
        raise RuntimeError("no entropy")

    monkeypatch.setattr(gate, "new_id", boom)
    verdict, _ = _run(FakeClassifier({}), tmp_path)
    assert verdict.evidence_id == gate.FALLBACK_EVIDENCE_ID

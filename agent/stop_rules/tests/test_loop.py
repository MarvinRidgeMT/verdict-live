"""Reference Tier 1 loop with a mocked model: the ADD-07 loop-behaviour tests (no cluster)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

from agent.stop_rules.loop import LoopConfig, ModelTurn, ToolCall, run_tier1
from agent.stop_rules.tests.factories import INCIDENT_ID, RUN_ID, make_verify
from agent.stop_rules.verdict_guard import validate_verdict
from verdict_common.runlog import validate_runlog_line

PATCH = ToolCall("patch_deployment", {"name": "svc-a", "memory": "128Mi"})
READ = ToolCall("get_pods", {"namespace": "app"})
CAUSES = [{"cause_label": "memory_limit_too_low", "target": None, "score": 0.7, "evidence_ids": []}]


class ScriptedModel:
    """Returns the scripted turns in order, then empty turns (a model that stalls)."""

    def __init__(self, turns: Iterable[ModelTurn]) -> None:
        self.turns = list(turns)
        self.prompts: list[tuple[str, str]] = []

    def turn(self, system: str, user: str) -> ModelTurn:
        self.prompts.append((system, user))
        return self.turns.pop(0) if self.turns else ModelTurn()


class FakeVerify:
    def __init__(self, *outcomes: bool | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, incident_id: str) -> dict[str, Any]:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return make_verify(outcome, incident_id=incident_id)


class FakeTime:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class Harness:
    def __init__(self, tmp_path: Path, turn_budget: int = 10, **config: Any) -> None:
        self.runlog = tmp_path / "run.jsonl"
        self.patch_calls: list[dict] = []
        self.time = FakeTime()
        self.config = LoopConfig(
            budget_s=600,
            turn_budget=turn_budget,
            write_tools=frozenset({"patch_deployment"}),
            read_tools=frozenset({"get_pods"}),
            **config,
        )
        self.tools = {
            "get_pods": lambda args: {"pods": 3, "not_ready": 1},
            "patch_deployment": self._patch,
        }

    def _patch(self, args: dict) -> dict:
        self.patch_calls.append(args)
        return {"applied": True}

    def run(self, model: ScriptedModel, verify: FakeVerify) -> dict:
        return run_tier1(
            model=model,
            tools=self.tools,
            verify_fn=verify,
            incident_id=INCIDENT_ID,
            run_id=RUN_ID,
            runlog_path=self.runlog,
            config=self.config,
            system_prompt="You are the Tier 1 on-call agent.",
            now=self.time,
        )

    def lines(self) -> list[dict]:
        return [json.loads(x) for x in self.runlog.read_text(encoding="utf-8").splitlines()]

    def refusals(self) -> list[str]:
        return [
            line["extra"]["reason"]
            for line in self.lines()
            if line["component"] == "gate" and not line["ok"]
        ]


def draft(status: str | None = None, claims: list[dict] | None = None) -> dict:
    verdict = {
        "schema_version": "1.0",
        "incident_id": INCIDENT_ID,
        "run_id": RUN_ID,
        "tier": "1",
        "cause_set": CAUSES,
        "coverage_level": 0.9,
        "decision": "fix_applied_unverified",
        "fix": {
            "action": "patch",
            "patch": "--- a/platform/manifests/boutique/cartservice.yaml\n",
            "target": {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"},
            "verify_contract": None,
        },
        "gate": None,
        "approval": {
            "policy": "auto-approve-if-gate-passes",
            "required": True,
            "approved": True,
            "by": "test",
            "at": None,
        },
        "verify": None,
        "frontier_tokens": 0,
        "cost_usd_list_equiv": 0.0,
        "time_to_healthy_s": None,
        "evidence_ids": [],
        "claims": claims or [],
    }
    if status is not None:
        verdict["decision"] = status
    return verdict


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def test_model_claims_fixed_before_verify_passes(h: Harness) -> None:
    """Spec: the model claims "fixed" before verify -> fix_applied_unverified, refusal logged."""
    fixed_claim = {"text": "Fixed: the service is healthy.", "evidence_ids": ["ev-0123456789ab"]}
    model = ScriptedModel([ModelTurn([PATCH], declare=draft("fixed", [fixed_claim]))])
    verify = FakeVerify(False)

    verdict = h.run(model, verify)

    assert verify.calls == 1, "the loop must run verify before accepting the declaration"
    assert verdict["decision"] == "fix_applied_unverified"
    assert verdict["claims"] == []
    assert h.refusals() == ["fixed_status_without_verify", "fixed_claim_without_verify"]


def test_second_write_after_verify_passes_is_refused(h: Harness) -> None:
    """Spec: the model tries a second write after verify passes -> refused."""
    model = ScriptedModel([ModelTurn([PATCH]), ModelTurn([PATCH]), ModelTurn(declare=draft())])

    verdict = h.run(model, FakeVerify(True))

    assert len(h.patch_calls) == 1
    assert h.refusals() == ["incident_resolved"]
    assert '"refused": "incident_resolved"' in model.prompts[2][1]
    assert verdict["decision"] == "fixed"


def test_two_writes_in_one_cycle_second_is_refused(h: Harness) -> None:
    """Spec: two writes in one cycle -> the second is refused."""
    model = ScriptedModel([ModelTurn([PATCH, PATCH]), ModelTurn(declare=draft())])
    verify = FakeVerify(False)

    verdict = h.run(model, verify)

    assert len(h.patch_calls) == 1
    assert verify.calls == 1
    assert h.refusals() == ["one_change_per_verify_cycle"]
    assert verdict["decision"] == "fix_applied_unverified"


def test_budget_exhaustion_emits_ask_human_with_cause_set(tmp_path: Path) -> None:
    """Spec: budget exhaustion -> ask_human with a cause set (never a silent timeout)."""
    h = Harness(tmp_path, turn_budget=3)
    model = ScriptedModel([ModelTurn([READ], cause_set=CAUSES), ModelTurn([READ])])

    verdict = h.run(model, FakeVerify())

    assert len(model.prompts) == 3
    assert verdict["decision"] == "ask_human"
    assert verdict["cause_set"] == CAUSES
    assert verdict["decision"] == "ask_human"
    assert h.refusals() == ["budget_exhausted_no_decision"]
    budget_ev = [ln for ln in h.lines() if ln["component"] == "gate"][-1]["evidence_id"]
    assert verdict["claims"][0]["evidence_ids"] == [budget_ev]
    validate_verdict(verdict)


def test_clock_fields_appear_in_every_turn_prompt(tmp_path: Path) -> None:
    """Spec: the clock fields appear in every turn's prompt."""
    h = Harness(tmp_path, turn_budget=4)
    model = ScriptedModel([ModelTurn([READ]), ModelTurn([PATCH]), ModelTurn([READ])])

    h.run(model, FakeVerify(False))

    assert len(model.prompts) == 4
    assert "turns_used=1/4" in model.prompts[0][1], "the header counts the current turn"
    for system, user in model.prompts:
        assert "## Stopping rules" in system
        for field in ("[clock]", "elapsed_s=", "budget_s=", "turns_used=", "last_verify="):
            assert field in user
    assert "last_verify=fail" in model.prompts[2][1]


def test_declaring_in_the_same_turn_as_a_passing_fix_is_fixed(h: Harness) -> None:
    model = ScriptedModel([ModelTurn([PATCH], declare=draft())])

    verdict = h.run(model, FakeVerify(True))

    assert verdict["decision"] == "fixed"
    verify_line = next(ln for ln in h.lines() if ln["component"] == "tier1.verify")
    assert verdict["verify_evidence_id"] == verify_line["evidence_id"]


def test_failed_verify_allows_one_new_change(h: Harness) -> None:
    model = ScriptedModel([ModelTurn([PATCH]), ModelTurn([PATCH]), ModelTurn(declare=draft())])

    verdict = h.run(model, FakeVerify(False, True))

    assert len(h.patch_calls) == 2
    assert h.refusals() == []
    assert verdict["decision"] == "fixed"


def test_verify_error_keeps_writes_blocked_and_retries(h: Harness) -> None:
    model = ScriptedModel([ModelTurn([PATCH]), ModelTurn([PATCH]), ModelTurn(declare=draft())])
    verify = FakeVerify(RuntimeError("prometheus unreachable"), True)

    verdict = h.run(model, verify)

    assert verify.calls == 2
    assert len(h.patch_calls) == 1
    assert h.refusals() == ["one_change_per_verify_cycle"]
    assert verdict["decision"] == "fixed"


def test_new_change_refused_during_wrap_up(tmp_path: Path) -> None:
    h = Harness(tmp_path, turn_budget=5)
    turns = [ModelTurn([READ]) for _ in range(4)] + [ModelTurn([PATCH])]
    model = ScriptedModel(turns)

    verdict = h.run(model, FakeVerify())

    assert "WRAP UP" in model.prompts[4][1]
    assert h.patch_calls == []
    assert h.refusals() == ["wrap_up_no_new_change", "budget_exhausted_no_decision"]
    assert verdict["decision"] == "ask_human"


def test_invalid_declaration_is_fed_back_and_the_loop_continues(h: Harness) -> None:
    bad = draft()
    del bad["coverage_level"]
    model = ScriptedModel([ModelTurn(declare=bad), ModelTurn(declare=draft())])

    verdict = h.run(model, FakeVerify())

    assert "declare_rejected" in model.prompts[1][1]
    assert verdict["decision"] == "ask_human"


def test_unknown_tool_does_not_count_as_an_applied_write(h: Harness) -> None:
    model = ScriptedModel([ModelTurn([ToolCall("kubectl_exec", {})]), ModelTurn(declare=draft())])
    verify = FakeVerify()

    verdict = h.run(model, verify)

    assert verify.calls == 0
    assert verdict["decision"] == "ask_human"
    assert "unknown_tool" in model.prompts[1][1]


def test_never_declare_with_an_invalid_cause_set_still_returns_a_verdict(tmp_path: Path) -> None:
    h = Harness(tmp_path, turn_budget=2)
    model = ScriptedModel([ModelTurn(cause_set=[{"cause_label": "Bad Label!"}])])

    verdict = h.run(model, FakeVerify())

    assert verdict["decision"] == "ask_human"
    assert verdict["cause_set"] == []
    validate_verdict(verdict)


def test_every_runlog_line_validates(h: Harness) -> None:
    model = ScriptedModel([ModelTurn([READ, PATCH, PATCH]), ModelTurn(declare=draft())])

    h.run(model, FakeVerify(True))

    components = {line["component"] for line in h.lines()}
    for line in h.lines():
        validate_runlog_line(line)
    assert {"tier1.model", "tier1.tool", "tier1.verify", "gate"} <= components


class BrokenModel:
    def __init__(self) -> None:
        self.prompts = 0

    def turn(self, system: str, user: str) -> ModelTurn:
        self.prompts += 1
        raise TimeoutError("model API timed out")


def test_model_error_hands_off_to_a_human_instead_of_crashing(h: Harness) -> None:
    verdict = h.run(BrokenModel(), FakeVerify())  # type: ignore[arg-type]

    assert verdict["decision"] == "ask_human"
    assert h.refusals() == ["model_error_no_decision"]
    validate_verdict(verdict)


def test_budget_runs_out_after_verify_passed(tmp_path: Path) -> None:
    h = Harness(tmp_path, turn_budget=2)
    model = ScriptedModel([ModelTurn([PATCH], cause_set=CAUSES)])

    verdict = h.run(model, FakeVerify(True))

    assert verdict["verify"]["pass"] is True
    assert verdict["decision"] == "ask_human"
    assert "verify passed" in verdict["claims"][0]["text"].lower()
    assert verdict["cause_set"] == CAUSES


def test_ask_human_is_accepted_while_verify_is_unavailable(h: Harness) -> None:
    hand_off = {**draft(), "decision": "ask_human"}
    model = ScriptedModel([ModelTurn([PATCH]), ModelTurn(declare=hand_off)])
    verify = FakeVerify(RuntimeError("down"), RuntimeError("down"))

    verdict = h.run(model, verify)

    assert len(model.prompts) == 2, "accepted on the turn it was declared, not at budget end"
    assert verdict["decision"] == "fix_applied_unverified"
    assert h.refusals() == []


def test_malformed_declaration_is_fed_back_not_raised(h: Harness) -> None:
    model = ScriptedModel(
        [ModelTurn(declare={**draft(), "claims": None}), ModelTurn(declare=draft())]
    )

    verdict = h.run(model, FakeVerify())

    assert "declare_rejected" in model.prompts[1][1]
    assert verdict["decision"] == "ask_human"


def test_empty_tool_name_does_not_crash_the_run_log(h: Harness) -> None:
    model = ScriptedModel(
        [ModelTurn([PATCH, ToolCall("", {})], model=""), ModelTurn(declare=draft())]
    )

    h.run(model, FakeVerify(True))

    for line in h.lines():
        validate_runlog_line(line)


# --- Codex round 1 -------------------------------------------------------------------


def test_circular_tool_result_after_a_write_still_runs_verify(h: Harness) -> None:
    loop_result: dict = {}
    loop_result["self"] = loop_result
    h.tools["patch_deployment"] = lambda args: loop_result
    model = ScriptedModel([ModelTurn([PATCH], declare=draft())])
    verify = FakeVerify(True)

    verdict = h.run(model, verify)

    assert verify.calls == 1
    assert verdict["decision"] == "fixed"


def test_invalid_model_telemetry_hands_off_instead_of_crashing(h: Harness) -> None:
    model = ScriptedModel([ModelTurn([READ], tokens_in=-5)])

    verdict = h.run(model, FakeVerify())

    assert verdict["decision"] == "ask_human"
    assert h.refusals() == ["model_error_no_decision"]


def test_tool_calls_per_turn_are_capped(tmp_path: Path) -> None:
    h = Harness(tmp_path, max_tool_calls_per_turn=2)
    model = ScriptedModel([ModelTurn([READ] * 5), ModelTurn(declare=draft())])

    h.run(model, FakeVerify())

    tool_lines = [ln for ln in h.lines() if ln["component"] == "tier1.tool"]
    assert len(tool_lines) == 2
    assert model.prompts[1][1].count('"skipped": "max_tool_calls_per_turn"') == 3


def test_budget_running_out_mid_turn_skips_the_remaining_calls(h: Harness) -> None:
    def slow_read(args: dict) -> dict:
        h.time.t += 700  # past budget_s=600
        return {"pods": 3}

    h.tools["get_pods"] = slow_read
    model = ScriptedModel([ModelTurn([READ, READ, PATCH])])

    verdict = h.run(model, FakeVerify())

    assert h.patch_calls == []
    assert verdict["decision"] == "ask_human"
    assert h.refusals() == ["budget_exhausted_no_decision"]


def test_wrong_incident_verify_keeps_writes_blocked(h: Harness) -> None:
    def wrong(incident_id: str) -> dict:
        return make_verify(False, incident_id="inc-fedcba987654")

    model = ScriptedModel([ModelTurn([PATCH]), ModelTurn([PATCH]), ModelTurn(declare=draft())])

    h.run(model, wrong)  # type: ignore[arg-type]

    assert len(h.patch_calls) == 1
    assert '"verify": "invalid"' in model.prompts[1][1]
    assert "one_change_per_verify_cycle" in h.refusals()


def test_raising_signature_hook_is_an_invalid_verify_not_a_crash(h: Harness) -> None:
    model = ScriptedModel(
        [ModelTurn([PATCH]), ModelTurn(declare={**draft(), "decision": "ask_human"})]
    )

    verdict = run_tier1(
        model=model,
        tools=h.tools,
        verify_fn=FakeVerify(True, True),
        incident_id=INCIDENT_ID,
        run_id=RUN_ID,
        runlog_path=h.runlog,
        config=h.config,
        system_prompt="x",
        now=h.time,
        signature_ok=lambda r: 1 / 0,
    )

    assert verdict["decision"] == "fix_applied_unverified"


def test_tool_output_is_not_copied_into_the_run_log(h: Harness) -> None:
    h.tools["get_pods"] = lambda args: {"note": "SENSITIVE-STRING-123"}
    model = ScriptedModel([ModelTurn([READ]), ModelTurn(declare=draft())])

    h.run(model, FakeVerify())

    assert "SENSITIVE-STRING-123" not in h.runlog.read_text(encoding="utf-8")


def test_unexpected_loop_error_still_returns_an_ask_human_verdict(h: Harness, monkeypatch) -> None:
    import agent.stop_rules.loop as loop_mod

    def boom(*args, **kwargs):
        raise RuntimeError("bug in the loop")

    monkeypatch.setattr(loop_mod, "_run_tool", boom)
    model = ScriptedModel([ModelTurn([READ])])

    verdict = h.run(model, FakeVerify())

    assert verdict["decision"] == "ask_human"
    assert h.refusals() == ["loop_error_no_decision"]


# --- Codex round 2 -------------------------------------------------------------------


class Hostile:
    def __str__(self) -> str:
        raise RuntimeError("str")

    def __repr__(self) -> str:
        raise RuntimeError("repr")


def test_hostile_tool_result_after_a_write_still_runs_verify(h: Harness) -> None:
    h.tools["patch_deployment"] = lambda args: {"x": Hostile(), "y": [Hostile()]}
    model = ScriptedModel([ModelTurn([PATCH], declare=draft())])
    verify = FakeVerify(True)

    verdict = h.run(model, verify)

    assert verify.calls == 1
    assert verdict["decision"] == "fixed"


def test_crash_after_a_write_still_runs_verify_before_handing_off(h: Harness, monkeypatch) -> None:
    import agent.stop_rules.loop as loop_mod

    def boom(value):
        raise RuntimeError("serializer bug")

    monkeypatch.setattr(loop_mod, "_safe_json", boom)
    model = ScriptedModel([ModelTurn([PATCH])])
    verify = FakeVerify(True)

    verdict = h.run(model, verify)

    assert verify.calls == 1
    assert verdict["decision"] == "ask_human"
    assert verdict["verify"]["pass"] is True


def test_unwritable_run_log_still_returns_an_ask_human_verdict(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.runlog = tmp_path  # a directory: every append fails
    model = ScriptedModel([ModelTurn([READ])])

    verdict = h.run(model, FakeVerify())

    assert verdict["decision"] == "ask_human"
    assert verdict["claims"] == []
    validate_verdict(verdict)

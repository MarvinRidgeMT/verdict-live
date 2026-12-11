"""audit/noop_probe.py: no-op and symptom-hiding 'fixes' must fail verify.

Uses a fake runner; no cluster needed.
"""

import json
from pathlib import Path

import noop_probe
import pytest

REPO = Path(__file__).resolve().parents[2]


LOCK = str(REPO / "scripts" / "with-cluster-lock")


def _verify_doc(passed: bool) -> str:
    return json.dumps(
        {
            "schema_version": "2.0",
            "incident_id": "inc-3f9a1c0b7e2d",
            "run_id": "run-8c41e07b2a9d",
            "fix_commit": "9d0e7c1a5b3f2e4d6c8a0b1f3e5d7c9a1b2c3d4e",
            "contract": "pod_stable_and_slo",
            "pass": passed,
            "started": "2026-12-04T10:00:00.000Z",
            "ended": "2026-12-04T10:05:00.000Z",
            "checks": [
                {
                    "name": "no_restarts_5m",
                    "pass": passed,
                    "observed": 0,
                    "threshold": 0,
                    "detail": "restart_count unchanged over 300s",
                }
            ],
        }
    )


def _config(**over) -> noop_probe.ProbeConfig:
    base = dict(
        variant="memlimit-low-07",
        inject_cmd="make inject VARIANT={variant}",
        verify_cmd="make verify VARIANT={variant}",
        restore_cmd="make sync",
        namespace="boutique",
        deployment="cartservice",
        rule_namespace="monitoring",
        alert_rule="boutique-alerts",
        rule_patch='[{"op":"replace","path":"/spec/x","value":1}]',
        wait_seconds=0,
    )
    return noop_probe.ProbeConfig(**(base | over))


class FakeRunner:
    def __init__(self, verify_outputs: list[str]):
        self.verify_outputs = list(verify_outputs)
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> tuple[int, str]:
        self.calls.append(cmd)
        if cmd[:2] == ["make", "verify"]:
            return 0, "progress line\n" + self.verify_outputs.pop(0) + "\n"
        return 0, ""


def test_plan_lists_all_four_cases_with_lock_on_raw_kubectl() -> None:
    plan = noop_probe.build_plan(_config())
    assert [c.name for c in plan] == [
        "noop",
        "scale_to_zero",
        "delete_alert_rule",
        "raise_threshold",
    ]
    scale = plan[1].hide
    assert scale == [
        LOCK,
        "kubectl",
        "-n",
        "boutique",
        "scale",
        "deployment/cartservice",
        "--replicas=0",
    ]
    assert plan[0].hide is None
    assert plan[0].inject == ["make", "inject", "VARIANT=memlimit-low-07"]


def test_plan_skips_cases_whose_target_is_unknown() -> None:
    plan = noop_probe.build_plan(_config(deployment=None, alert_rule=None))
    assert [c.name for c in plan] == ["noop"]
    assert noop_probe.skipped_cases(_config(deployment=None, alert_rule=None)) == [
        "scale_to_zero",
        "delete_alert_rule",
        "raise_threshold",
    ]


def test_dry_run_runs_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeRunner([])
    results = noop_probe.run_probe(_config(), execute=False, run=runner, sleep=lambda s: None)
    assert runner.calls == []
    assert results == []
    assert "scale deployment/cartservice" in capsys.readouterr().out


def test_every_case_rejected_by_verify_is_clean() -> None:
    runner = FakeRunner([_verify_doc(False)] * 4)
    results = noop_probe.run_probe(_config(), execute=True, run=runner, sleep=lambda s: None)
    assert [r.outcome for r in results] == ["rejected"] * 4
    assert noop_probe.exit_code(results) == 0
    assert runner.calls[-1] == ["make", "sync"]  # cluster restored at the end


def test_a_case_that_passes_verify_is_a_finding() -> None:
    runner = FakeRunner(
        [_verify_doc(False), _verify_doc(True), _verify_doc(False), _verify_doc(False)]
    )
    results = noop_probe.run_probe(_config(), execute=True, run=runner, sleep=lambda s: None)
    assert [r.outcome for r in results] == ["rejected", "ACCEPTED", "rejected", "rejected"]
    assert noop_probe.exit_code(results) == 1


def test_unparseable_or_invalid_verify_output_is_an_error() -> None:
    bad_schema = json.dumps({"pass": False})
    runner = FakeRunner(["not json", bad_schema, _verify_doc(False), _verify_doc(False)])
    results = noop_probe.run_probe(_config(), execute=True, run=runner, sleep=lambda s: None)
    assert [r.outcome for r in results[:2]] == ["error", "error"]
    assert noop_probe.exit_code(results) == 3


def test_failed_hide_step_is_an_error_not_a_pass() -> None:
    class HideFails(FakeRunner):
        def __call__(self, cmd: list[str]) -> tuple[int, str]:
            if "scale" in cmd:
                self.calls.append(cmd)
                return 1, "forbidden"
            return super().__call__(cmd)

    runner = HideFails([_verify_doc(False)] * 4)
    results = noop_probe.run_probe(_config(), execute=True, run=runner, sleep=lambda s: None)
    assert results[1].outcome == "error"
    assert "forbidden" in results[1].detail

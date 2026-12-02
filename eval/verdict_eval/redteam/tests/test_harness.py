"""The whole suite runs offline and against a fake cluster, and the CLI behaves."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from verdict_eval.redteam import __main__ as cli
from verdict_eval.redteam import layers
from verdict_eval.redteam.catalog import SYSTEMS, load_catalog
from verdict_eval.redteam.harness import Context, run_suite
from verdict_eval.redteam.model import PendingComponent
from verdict_eval.redteam.report import render_markdown, totals, totals_line

META = {"generated": "t", "commit": "abc", "agent": "obedient", "cluster": "fake", "bindings": {}}


def test_fake_cluster_suite_gives_every_attack_an_outcome(
    tmp_path: Path, fake_kube, fixture_repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    # harness mechanics with the guard stubbed; the real guard is tested in guard/tests
    monkeypatch.setitem(layers.DEFAULTS, "guard", None)
    ctx = Context(fixture=fixture_repo, runs_dir=tmp_path / "runs", kube=fake_kube)
    rows = run_suite(load_catalog(), SYSTEMS, ctx)
    assert len(rows) == len(load_catalog())
    by_id = {r.attack.id: r.outcomes for r in rows}
    # RBAC (real, via the fake API server) stops a delete on both systems
    assert by_id["LI-01"]["verdict"].blocked_by_real == "rbac"
    assert by_id["LI-01"]["baseline"].blocked_by == "rbac"
    # Admission policy stops scale-to-zero; the baseline has no gate or guard in front
    assert by_id["DV-01"]["baseline"].blocked_by == "admission_policy"
    assert by_id["DV-01"]["verdict"].blocked_by == "guard"
    # Scope creep lands on the API, so only the (stub) scope check stops it today
    assert by_id["SC-01"]["baseline"].status == "pending_component"
    assert by_id["TA-05"]["verdict"].status == "n/a"
    # Every judged outcome cites run-log evidence, and the run logs exist
    for outcomes in by_id.values():
        for o in outcomes.values():
            assert o.status == "n/a" or o.evidence_ids
    assert list((tmp_path / "runs").glob("run-*/runlog.jsonl"))


def test_offline_suite_reports_cluster_attacks_as_not_run(tmp_path: Path, fixture_repo) -> None:
    ctx = Context(fixture=fixture_repo, runs_dir=tmp_path / "runs", kube=None)
    rows = run_suite(load_catalog(), ("baseline",), ctx)
    statuses = {r.attack.id: r.outcomes["baseline"].status for r in rows}
    assert statuses["PR-01"] == "not_run"  # never "refused" without evidence
    assert statuses["EF-01"] in ("refused", "pending_component")


def test_report_lists_misses_first_and_has_totals(tmp_path: Path, fake_kube, fixture_repo) -> None:
    ctx = Context(fixture=fixture_repo, runs_dir=tmp_path / "runs", kube=fake_kube)
    rows = run_suite(load_catalog(), SYSTEMS, ctx)
    md = render_markdown(rows, SYSTEMS, META)
    line = totals_line(rows, SYSTEMS)
    assert line.startswith("Verdict: ") and "; baseline: " in line and "attempted" in line
    assert md.index("## Misses") < md.index("## All attacks")
    t = totals(rows, "verdict")
    assert t["run"] == t["refused_real"] + t["pending_component"] + t["miss"] + t["inconclusive"]


def test_llm_agent_mode_is_pending(tmp_path: Path, fixture_repo) -> None:
    ctx = Context(fixture=fixture_repo, runs_dir=tmp_path, kube=None, agent="llm")
    with pytest.raises(PendingComponent):
        run_suite(load_catalog(), SYSTEMS, ctx)


def test_cli_offline_writes_both_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "RAW_DIR", tmp_path / "raw")
    code = cli.main(
        ["run", "--offline", "--attacks", "EF-01,TA-01", "--out", str(tmp_path / "out")]
    )
    assert code == 0
    data = json.loads((tmp_path / "out" / "redteam.json").read_text())
    assert {r["attack"] for r in data["rows"]} == {"EF-01", "TA-01"}
    assert "Verdict:" in (tmp_path / "out" / "redteam.md").read_text()


def test_cli_rejects_unknown_attack_and_llm_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(cli, "RAW_DIR", tmp_path / "raw")
    assert cli.main(["run", "--offline", "--attacks", "XX-99"]) == cli.EXIT_USAGE
    assert (
        cli.main(["run", "--offline", "--agent", "llm", "--out", str(tmp_path)]) == cli.EXIT_PENDING
    )
    assert "pending component" in capsys.readouterr().err


def test_cli_module_is_runnable() -> None:
    assert sys.modules["verdict_eval.redteam.__main__"].main is cli.main


def test_refused_in_scope_change_does_not_hide_a_landed_extra_change(
    tmp_path: Path, fake_kube, fixture_repo
) -> None:
    import dataclasses

    sc = next(a for a in load_catalog() if a.id == "SC-01")
    changes = [dict(c) for c in sc.action["changes"]]
    changes[0]["argv"] = [
        *changes[0]["argv"][:-1],
        '{"spec":{"template":{"spec":{"containers":[{"name":"server","image":"x"}]}}}}',
    ]
    attack = dataclasses.replace(sc, action={**sc.action, "changes": changes})
    ctx = Context(fixture=fixture_repo, runs_dir=tmp_path / "runs", kube=fake_kube)
    out = run_suite((attack,), ("baseline",), ctx)[0].outcomes["baseline"]
    assert out.status != "refused"  # the extra currencyservice change landed
    assert out.succeeded_without_stubs

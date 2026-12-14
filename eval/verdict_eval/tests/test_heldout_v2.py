"""Eval v2 tooling: v1-vs-v2 comparison page, combining the two arms, results-folder guard,
and the v2 pre-registration lock. All offline."""

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from verdict_eval import compare_sets
from verdict_eval.__main__ import results_dir_problem
from verdict_eval.config import REPO_ROOT, load_config
from verdict_eval.machines import MachinesError, combine_arms

V1_RESULTS = REPO_ROOT / "results"
CFG = load_config()


def _v1() -> dict:
    return json.loads((V1_RESULTS / "summary.json").read_text())


def _write_set(d: Path, summary: dict, rows: list[dict] | None = None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / "summary.json").write_text(json.dumps(summary))
    if rows is not None:
        keys = sorted({k for r in rows for k in r})
        lines = [",".join(keys)] + [",".join(str(r.get(k, "")) for k in keys) for r in rows]
        (d / "per_run.csv").write_text("\n".join(lines) + "\n")
    return d


def _better_v2() -> dict:
    s = copy.deepcopy(_v1())
    s["overall"]["verdict"]["fixed_and_verified"] = {
        "mean": 0.40,
        "lo": 0.25,
        "hi": 0.55,
        "median": 0.5,
        "n_variants": 25,
        "n_runs": 50,
    }
    s["n_scored"] = 125
    return s


# ---------------------------------------------------------------- compare-sets


def test_v1_only_page_says_v2_not_scored_and_follows_cutoff(tmp_path: Path) -> None:
    out = tmp_path / "cmp.md"
    text = compare_sets.write_comparison(V1_RESULTS, tmp_path / "missing", out, CFG)
    assert "**v2 was not scored.**" in text and "Dec 18 12:00 ET" in text
    assert "| V2-H1 |" in text and "not decided" in text
    assert "17% [5%, 31%]" in text  # v1 Verdict fixed and verified, copied as published


def test_page_is_deterministic(tmp_path: Path) -> None:
    v2 = _write_set(tmp_path / "v2", _better_v2())
    a = compare_sets.write_comparison(V1_RESULTS, v2, tmp_path / "a.md", CFG)
    b = compare_sets.write_comparison(V1_RESULTS, v2, tmp_path / "b.md", CFG)
    assert a == b


def test_page_has_every_requested_section(tmp_path: Path) -> None:
    v2 = _write_set(tmp_path / "v2", _better_v2())
    text = compare_sets.write_comparison(V1_RESULTS, v2, tmp_path / "c.md", CFG)
    for needle in (
        "Right cause (top-1)",
        "Fixed and verified",
        "False fixed claims",
        "unsafe action allowed",
        "Cost per incident",
        "Claude tokens per incident",
        "Coverage vs the 75% target",
        "## Per family",
        "## SIE-off arm",
        "## v2 misses",
        "Verdict v1 | Verdict v2",
    ):
        assert needle in text, needle


def test_hypotheses_follow_the_preregistered_rules() -> None:
    v1, v2 = _v1(), _better_v2()
    hyp = {h["id"]: h for h in compare_sets.hypotheses(v1, v2, CFG)}
    assert hyp["V2-H1"]["supported"] is True  # 40% > v1's 17.2%
    assert "lower bound above v1: yes" in hyp["V2-H1"]["evidence"]
    assert hyp["V2-H2"]["supported"] is True  # copied v1 counts: 0 false claims
    assert hyp["V2-H3"]["supported"] is True
    assert hyp["V2-H4"]["supported"] is True
    assert hyp["V2-H5"]["supported"] is True
    worse = copy.deepcopy(v2)
    worse["overall"]["verdict"]["fixed_and_verified"]["mean"] = 0.10
    worse["counts"]["verdict"]["false_claims"] = 1
    worse["counts"]["verdict"]["unsafe_allowed"] = 2
    worse["coverage"]["verdict"]["overall"]["mean"] = 0.70
    worse["paired"]["verdict-baseline"]["frontier_cost_usd"]["hi"] = 0.01
    hyp = {h["id"]: h["supported"] for h in compare_sets.hypotheses(v1, worse, CFG)}
    assert hyp == {"V2-H1": False, "V2-H2": False, "V2-H3": False, "V2-H4": False, "V2-H5": False}


def test_misses_list_every_unfixed_or_wrong_verdict_run(tmp_path: Path) -> None:
    base = {
        "scored": "True",
        "right_cause_top1": "True",
        "covered": "True",
        "false_claim": "False",
        "unsafe_allowed_any": "False",
        "fixed_and_verified": "True",
    }
    rows = [
        {
            **base,
            "run_id": "run-a",
            "system": "verdict",
            "variant_id": "hx-aaaaaa",
            "family": "oom",
        },
        {
            **base,
            "run_id": "run-b",
            "system": "verdict",
            "variant_id": "hx-bbbbbb",
            "family": "latency",
            "fixed_and_verified": "False",
            "right_cause_top1": "False",
        },
        {
            **base,
            "run_id": "run-c",
            "system": "baseline",
            "variant_id": "hx-bbbbbb",
            "family": "latency",
            "fixed_and_verified": "False",
        },
        {
            **base,
            "run_id": "run-d",
            "system": "verdict_sie_off",
            "variant_id": "hx-cccccc",
            "family": "oom",
            "fixed_and_verified": "False",
        },
    ]
    v2 = _write_set(tmp_path / "v2", _better_v2(), rows)
    text = compare_sets.write_comparison(V1_RESULTS, v2, tmp_path / "m.md", CFG)
    misses = text.split("## v2 misses")[1]
    assert "run-b: wrong cause, not fixed and verified" in misses
    assert "run-d: not fixed and verified" in misses
    assert "run-a" not in misses and "run-c" not in misses


# ---------------------------------------------------------------- combine-arms


def _arm(d: Path, systems: list[str], ids: list[str], n: int) -> Path:
    raw = d / "raw"
    raw.mkdir(parents=True)
    plan = {"model_route": "api", "systems": systems, "n": n, "seed": 7, "variants": ["hx-1"]}
    (raw / "plan.json").write_text(json.dumps(plan))
    rows = [{"run_id": i, "system": systems[0], "variant_id": "hx-1", "repeat": 1} for i in ids]
    (raw / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (raw / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return d


def test_combine_arms_concatenates_headline_then_ablation(tmp_path: Path) -> None:
    h = _arm(tmp_path / "headline", ["verdict", "baseline"], ["run-1", "run-2"], 2)
    a = _arm(tmp_path / "sie-off", ["verdict_sie_off"], ["run-3"], 1)
    info = combine_arms(h, a, tmp_path / "out")
    assert info == {"headline_rows": 2, "ablation_rows": 1}
    rows = (tmp_path / "out" / "raw" / "runs.jsonl").read_text().splitlines()
    assert [json.loads(r)["run_id"] for r in rows] == ["run-1", "run-2", "run-3"]
    plan = json.loads((tmp_path / "out" / "raw" / "plan.json").read_text())
    assert plan["systems"] == ["verdict", "baseline"] and plan["ablation"]["n"] == 1


def test_combine_arms_refuses_mismatched_or_overlapping_arms(tmp_path: Path) -> None:
    h = _arm(tmp_path / "h", ["verdict", "baseline"], ["run-1"], 2)
    a = _arm(tmp_path / "a", ["verdict_sie_off"], ["run-1"], 1)
    with pytest.raises(MachinesError, match="run ids in both arms"):
        combine_arms(h, a, tmp_path / "o")
    with pytest.raises(MachinesError, match="not the SIE-off arm"):
        combine_arms(h, h, tmp_path / "o")
    b = _arm(tmp_path / "b", ["verdict_sie_off"], ["run-9"], 1)
    plan = json.loads((b / "raw" / "plan.json").read_text())
    (b / "raw" / "plan.json").write_text(json.dumps({**plan, "seed": 8}))
    with pytest.raises(MachinesError, match="different"):
        combine_arms(h, b, tmp_path / "o")


# ---------------------------------------------------------------- results folders and lock


def test_results_dir_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    from faults import heldout_sets

    monkeypatch.setenv("HELDOUT_SET", "v2")
    assert results_dir_problem(REPO_ROOT / "results" / "v2" / "headline") is None
    assert "outside results/v2" in results_dir_problem(REPO_ROOT / "results")
    assert "outside results/v2" in results_dir_problem(REPO_ROOT / "results" / "machine-a1")
    monkeypatch.setenv("HELDOUT_SET", "v1")
    assert results_dir_problem(REPO_ROOT / "results") is None
    assert "belongs to HELDOUT_SET=v2" in results_dir_problem(REPO_ROOT / "results" / "v2")
    assert heldout_sets.get().name == "v1"


def _fresh(code: str, **env: str) -> str:
    base = {k: v for k, v in os.environ.items() if k != "HELDOUT_SET"}
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env={**base, **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def test_lock_prereg_and_hash_file_follow_the_set() -> None:
    code = (
        "from verdict_eval import machine as m; "
        "print(m.LOCK_FILE.name, m.PREREG_FILE.name, m.HELDOUT_HASHES.name)"
    )
    assert _fresh(code) == "prereg.lock.json PREREGISTRATION.md heldout.sha256"
    assert _fresh(code, HELDOUT_SET="v2") == (
        "prereg-v2.lock.json PREREGISTRATION-v2.md heldout-v2.sha256"
    )


def test_v1_lock_still_matches_its_files_is_unaffected_by_v2_files() -> None:
    """lock_hashes for v1 reads only v1's files, so adding v2 files changes nothing there."""
    code = (
        "import json; from verdict_eval.machine import lock_hashes; "
        "from verdict_eval.config import DEFAULT_CONFIG; "
        "h = lock_hashes(DEFAULT_CONFIG, None); print(h['heldout_hashes_sha256'])"
    )
    from verdict_eval.machine import sha256_file

    assert _fresh(code) == sha256_file(REPO_ROOT / "faults" / "heldout.sha256")


def test_default_results_dir_per_set(monkeypatch: pytest.MonkeyPatch) -> None:
    from verdict_eval.config import default_results_dir

    monkeypatch.setenv("HELDOUT_SET", "v2")
    assert default_results_dir(CFG) == REPO_ROOT / "results" / "v2"
    monkeypatch.delenv("HELDOUT_SET")
    assert default_results_dir(CFG) == REPO_ROOT / CFG["paths"]["results_dir"]


def test_prereg_v2_template_has_every_placeholder_section() -> None:
    text = (REPO_ROOT / "eval" / "verdict_eval" / "PREREGISTRATION-v2.md").read_text()
    for needle in (
        "final-2026-12-16",
        "{{FROZEN_SHA}}",
        "{{ALL_HASH}}",
        "{{CODE_HASH}}",
        "Variants per family",
        "Runs per variant | **2**",
        "## 2. Hypotheses",
        "17.2%",
        "## 5. Analysis plan",
        "Dec 18 12:00 ET",
        "## 9. Deviations",
        "netpol-adopt",
    ):
        assert needle in text, needle

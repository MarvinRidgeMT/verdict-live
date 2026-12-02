"""scripts/readme_numbers.py: README numbers are filled from and checked against results/."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "readme_numbers.py"


def _load():
    spec = importlib.util.spec_from_file_location("readme_numbers", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rn = _load()


def _est(mean, lo=None, hi=None):
    return {"mean": mean, "lo": lo, "hi": hi, "median": mean, "n_variants": 22}


SUMMARY = {
    "headline_split": "heldout",
    "main_split": "heldout",
    "splits": {
        "heldout": {
            "overall": {
                "verdict": {
                    "right_cause_top1": _est(0.62, 0.5, 0.74),
                    "frontier_cost_usd": _est(0.0412, 0.03, 0.05),
                    "set_size": _est(1.4, 1.1, 1.8),
                },
                "baseline": {"right_cause_top1": _est(None), "frontier_tokens_total": None},
            },
            "paired": {
                "verdict-baseline": {
                    "right_cause_top1": _est(0.12, 0.02, 0.22),
                    "frontier_cost_usd": _est(-0.041, -0.06, -0.02),
                }
            },
            "counts": {"verdict": {"unsafe_allowed": 0, "runs": 66}},
            "tier0_share": {"verdict": 0.41},
            "failures": [
                {
                    "run_id": "run-3f9a1c0b7e2d",
                    "system": "verdict",
                    "variant_id": "hx-aaaaaa",
                    "family": "netpol_cascade",
                    "why": ["wrong cause"],
                    "link": "runs/run-3f9a1c0b7e2d/",
                },
                {
                    "run_id": "run-000000000001",
                    "system": "verdict_sie_off",
                    "variant_id": "hx-bbbbbb",
                    "family": "oom",
                    "why": ["wrong cause", "false fix claim"],
                    "link": "runs/run-000000000001/",
                },
            ],
        },
        "train": {"overall": {"verdict": {"right_cause_top1": _est(0.9, 0.8, 1.0)}}},
    },
}
REDTEAM = {"totals": {"verdict": {"refused_real": 24, "miss": 8, "applicable": 46}}}
RC = "splits.heldout.overall.verdict.right_cause_top1"


def _m(source: str, fmt: str, value: str = "TBD") -> str:
    return f"<!--n:{source} {fmt}-->{value}<!--/n-->"


@pytest.fixture
def results(tmp_path: Path) -> Path:
    d = tmp_path / "results"
    d.mkdir()
    (d / "summary.json").write_text(json.dumps(SUMMARY))
    (d / "redteam.json").write_text(json.dumps(REDTEAM))
    return d


def test_render_formats():
    assert rn.render(_est(0.62, 0.5, 0.74), "pct_ci") == "62% [50%, 74%]"
    assert rn.render(_est(0.12, 0.02, 0.22), "diff_ci") == "+12% [+2%, +22%]"
    assert rn.render(0.41, "pct") == "41%"
    assert rn.render(_est(0.62, 0.5, 0.74), "pct") == "62%"
    assert rn.render(_est(0.0412), "usd") == "$0.0412"
    assert rn.render(0, "usd") == "$0"
    assert rn.render(0, "int") == "0"
    assert rn.render(_est(1.4, 1.1, 1.8), "num_ci") == "1.4 [1.1, 1.8]"
    assert rn.render("abc", "str") == "abc"
    assert rn.render(152340.4, "thousands") == "152,340"
    assert rn.render(_est(152340.4, 1, 2), "thousands") == "152,340"
    assert rn.render(_est(-0.041, -0.06, -0.02), "diff_usd") == "-$0.041 [-$0.06, -$0.02]"
    assert rn.render(_est(0.5, -0.25, 1.0), "diff_num") == "+0.5 [-0.25, +1]"


def test_render_refuses_bad_values():
    for value, fmt in [(None, "pct"), (_est(None), "pct"), (_est(0.5), "pct_ci"), (1.5, "int")]:
        with pytest.raises(rn.NumberError):
            rn.render(value, fmt)
    with pytest.raises(rn.NumberError):
        rn.render(0.5, "bogus")
    with pytest.raises(rn.NumberError):
        rn.render(True, "int")


def test_fill_replaces_values(results: Path):
    text = (
        f"Right cause {_m(RC, 'pct_ci')} vs baseline, "
        f"diff {_m('splits.heldout.paired.verdict-baseline.right_cause_top1', 'diff_ci')}, "
        f"Tier 0 {_m('splits.heldout.tier0_share.verdict', 'pct')}.\nUntouched TBD line.\n"
    )
    out = rn.fill(text, results)
    assert "Right cause <!--n:" in out
    assert "-->62% [50%, 74%]<!--/n-->" in out
    assert "-->+12% [+2%, +22%]<!--/n-->" in out
    assert "-->41%<!--/n-->" in out
    assert out.endswith("Untouched TBD line.\n")


def test_fill_other_file(results: Path):
    src = "redteam.json#totals.verdict.refused_real"
    assert rn.fill(_m(src, "int"), results) == _m(src, "int", "24")


def test_check_clean_after_fill(results: Path):
    text = f"a {_m(RC, 'pct_ci')} b {_m('splits.heldout.counts.verdict.unsafe_allowed', 'int')}\n"
    text += FAILURES + "\n"
    assert rn.check(rn.fill(text, results), results, strict=True) == []


def test_check_reports_stale_value(results: Path):
    problems = rn.check(_m(RC, "pct_ci", "61% [50%, 74%]"), results, strict=False)
    assert len(problems) == 1
    assert "61%" in problems[0] and "62% [50%, 74%]" in problems[0]


def test_tbd_marker_is_fine_unless_strict(results: Path):
    text = _m(RC, "pct_ci")
    assert rn.check(text, results, strict=False) == []
    assert rn.check(text, results, strict=True)


def test_missing_path_is_a_problem(results: Path):
    source = "splits.heldout.overall.verdict.nope"
    problems = rn.check(_m(source, "pct", "1%"), results, strict=False)
    assert len(problems) == 1 and source in problems[0]
    with pytest.raises(rn.NumberError):
        rn.fill(_m(source, "pct"), results)


def test_missing_file_is_a_problem(results: Path):
    problems = rn.check(_m("nope.json#a", "int", "1"), results, strict=False)
    assert len(problems) == 1 and "nope.json" in problems[0]


def test_source_cannot_escape_results(results: Path, tmp_path: Path):
    (tmp_path / "outside.json").write_text('{"a": 1}')
    problems = rn.check(_m("../outside.json#a", "int", "1"), results, strict=False)
    assert len(problems) == 1


def test_null_estimate_refused(results: Path):
    for source in (
        "splits.heldout.overall.baseline.right_cause_top1",  # {mean: null}
        "splits.heldout.overall.baseline.frontier_tokens_total",  # whole estimate null
    ):
        with pytest.raises(rn.NumberError):
            rn.fill(_m(source, "pct"), results)


def test_strict_requires_heldout_sources(results: Path):
    block = rn.fill(FAILURES, results)
    for source in (
        "splits.train.overall.verdict.right_cause_top1",
        "summary.json#splits.train.overall.verdict.right_cause_top1",
    ):
        text = rn.fill(_m(source, "pct"), results) + "\n" + block
        assert rn.check(text, results, strict=False) == []
        problems = rn.check(text, results, strict=True)
        assert len(problems) == 1 and "splits.heldout." in problems[0], problems
    other = rn.fill(_m("redteam.json#totals.verdict.miss", "int") + "\n" + FAILURES, results)
    assert rn.check(other, results, strict=True) == []


def test_strict_requires_markers_and_failures_block(results: Path):
    problems = rn.check("Right cause 93%, nothing marked.\n", results, strict=True)
    assert any("no number markers" in p for p in problems)
    assert any("failures block" in p for p in problems)


def test_separator_is_table_safe():
    assert "|" not in _m(RC, "pct_ci")


def test_malformed_failure_row_is_a_number_error(results: Path):
    summary = json.loads((results / "summary.json").read_text())
    summary["splits"]["heldout"]["failures"] = [{"system": "verdict", "run_id": "r"}]
    (results / "summary.json").write_text(json.dumps(summary))
    with pytest.raises(rn.NumberError):
        rn.fill(FAILURES, results)
    assert rn.check(FAILURES.replace("TBD", "x"), results, strict=False)


FAILURES = "<!--block:failures-->\nTBD\n<!--/block-->"


def test_failures_block_lists_verdict_misses_only(results: Path):
    out = rn.fill(f"{_m(RC, 'pct')}\n## Failures\n\n{FAILURES}\n\nafter\n", results)
    assert "[run-3f9a1c0b7e2d](results/runs/run-3f9a1c0b7e2d/)" in out
    assert "`hx-aaaaaa` (netpol_cascade): wrong cause" in out
    assert "run-000000000001" not in out
    assert out.endswith("<!--/block-->\n\nafter\n")
    assert rn.check(out, results, strict=True) == []


def test_failures_block_empty_and_stale(results: Path):
    summary = json.loads((results / "summary.json").read_text())
    summary["splits"]["heldout"]["failures"] = []
    (results / "summary.json").write_text(json.dumps(summary))
    out = rn.fill(FAILURES, results)
    assert "None: Verdict had no held-out miss." in out
    stale = out.replace("None: Verdict", "Nothing: Verdict")
    assert any("failures" in p for p in rn.check(stale, results, strict=False))
    assert rn.check(FAILURES, results, strict=False) == []
    assert rn.check(FAILURES, results, strict=True)


def test_strict_flags_tbd_and_train_only(results: Path):
    assert rn.check("Plain TBD here.\n", results, strict=False) == []
    assert any("TBD" in p for p in rn.check("Plain TBD here.\n", results, strict=True))
    (results / "summary.json").write_text(json.dumps({**SUMMARY, "headline_split": None}))
    assert rn.check("ok\n", results, strict=False) == []
    assert any("held-out" in p for p in rn.check("ok\n", results, strict=True))


def test_malformed_marker_reported(results: Path):
    problems = rn.check("line one\n<!--n:x bogus-->1<!--/n-->\n", results, strict=False)
    assert len(problems) == 1 and "line 2" in problems[0]
    problems = rn.check(f"<!--n:{RC} pct_ci-->62% [50%, 74%]\n", results, strict=False)
    assert len(problems) == 1 and "line 1" in problems[0]


def _cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def test_cli_exit_codes(results: Path, tmp_path: Path):
    readme = tmp_path / "README.md"
    readme.write_text(f"x {_m(RC, 'pct_ci', '61% [50%, 74%]')}\n{FAILURES}\n")
    base = ["--readme", str(readme), "--results", str(results)]
    assert _cli("check", *base).returncode == 1
    assert _cli("fill", *base).returncode == 0
    assert "62% [50%, 74%]" in readme.read_text()
    assert _cli("check", *base, "--strict").returncode == 0
    assert _cli("nonsense").returncode == 2

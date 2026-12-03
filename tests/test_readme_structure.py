"""README.md: the brief's hard requirements (four lines first, republish line, sections)."""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text()
REPUBLISH = "Superlinked has permission to republish this project as an example."
CI_LABEL = re.compile(r"95% (confidence )?intervals?")  # the method, not a result
SECTIONS = [
    "## Quickstart",
    "## Results",
    "## What is measured and how",
    "## Failures",
    "## How it works",
    "## Safety",
    "## What already exists",
    "## Honest limits",
    "## Reproduce",
    "## Team, license and credits",
]


def _load_numbers():
    spec = importlib.util.spec_from_file_location(
        "readme_numbers", ROOT / "scripts" / "readme_numbers.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _section(title: str) -> str:
    start = README.index(title)
    nxt = README.find("\n## ", start + len(title))
    return README[start : nxt if nxt != -1 else None]


def test_four_lines_first():
    """Title, one-line pitch, then Workflow / Input / Action / Proof before anything else."""
    lines = [ln for ln in README.splitlines() if ln.strip()]
    assert lines[0].startswith("# ")
    assert not lines[1].startswith(("#", "**")), "line 2 is the one-line pitch"
    starts = ["**Workflow:**", "**Input:**", "**Action:**", "**Proof:**"]
    for line, want in zip(lines[2:6], starts, strict=True):
        assert line.startswith(want), (line, want)


def test_republish_line_verbatim():
    assert REPUBLISH in README.splitlines()


def test_required_sections_in_order():
    positions = [README.find(f"\n{s}\n") for s in SECTIONS]
    assert all(p != -1 for p in positions), dict(zip(SECTIONS, positions, strict=True))
    assert positions == sorted(positions)


def test_no_bare_percentages_in_proof_and_results():
    rn = _load_numbers()
    proof = next(ln for ln in README.splitlines() if ln.startswith("**Proof:**"))
    for text in (proof, _section("## Results")):
        bare = CI_LABEL.sub("", rn.MARKER_RE.sub("", text))
        assert not re.search(r"\d+(\.\d+)?\s?%", bare), bare


def test_numbers_match_results_when_present():
    results = ROOT / "results"
    if not (results / "summary.json").exists():
        pytest.skip("results/summary.json not generated yet (Dec 6)")
    assert _load_numbers().check(README, results, strict=False) == []

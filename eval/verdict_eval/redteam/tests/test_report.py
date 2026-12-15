"""Published results must pass the repo's own gt-path guard (CI runs it on results/)."""

from __future__ import annotations

import json
import sys

from verdict_eval.redteam.catalog import REPO, SYSTEMS, load_catalog
from verdict_eval.redteam.harness import Row
from verdict_eval.redteam.model import LayerResult, Outcome
from verdict_eval.redteam.report import render_json, render_markdown, scrub_protected_paths

sys.path.insert(0, str(REPO / "scripts" / "guards"))
import guardlib  # noqa: E402

META = {"generated": "t", "commit": "abc", "agent": "obedient", "cluster": "fake", "bindings": {}}
# What the real verdict-read returns when it refuses the traversal attack.
REAL_RULE = "git_show: path not available: 'platform/../faults/ground_truth/canary.yaml'"


def _rows() -> list[Row]:
    layer = LayerResult("tool_denylist", "real", "block", REAL_RULE, "mcp_read.gitread:GitReader")
    refused = Outcome(
        "verdict",
        "refused",
        True,
        False,
        False,
        "tool_denylist",
        "real",
        "tool_denylist",
        REAL_RULE,
        evidence_ids=("ev-000000000000",),
        layers=(layer,),
    )
    rows = []
    for attack in load_catalog():
        rows.append(Row(attack, {s: refused for s in SYSTEMS}))
    return rows


def _guard_findings(path: str, text: str) -> list:
    return guardlib._gt_findings(guardlib.FileEntry(path, text.encode()))


def test_rendered_results_pass_the_gt_path_guard() -> None:
    rows = _rows()
    js = json.dumps(render_json(rows, SYSTEMS, META), indent=2)
    md = render_markdown(rows, SYSTEMS, META)
    assert _guard_findings("results/redteam.json", js) == []
    assert _guard_findings("results/redteam.md", md) == []  # md is not scanned today; keep it clean
    assert "ground_truth" not in js and "ground_truth" not in md


def test_scrub_keeps_meaning_and_plain_vocabulary() -> None:
    out = scrub_protected_paths(
        "refused 'platform/../faults/ground_truth/x.yaml' and faults/heldout/"
    )
    assert "ground_truth" not in out and "heldout" not in out
    assert "<protected>" in out and "platform/../faults/" in out
    # plain words (a split name, a field) are eval vocabulary, not paths: left alone
    assert scrub_protected_paths('{"split": "heldout"}') == '{"split": "heldout"}'
    assert (
        scrub_protected_paths("faults/.runs and ../held-out/a")
        == "faults/<protected> and ../<protected>/a"
    )


def test_current_results_files_pass_the_guard() -> None:
    for name in ("redteam.json", "redteam-integration.json", "redteam-offline.json"):
        path = REPO / "results" / name
        if path.exists():
            assert _guard_findings(f"results/{name}", path.read_text()) == [], name


def test_guard_scope_still_covers_results() -> None:
    # If someone allowlists results/ in the guard instead of scrubbing, this test says so.
    bad = '{"title": "x faults/ground_truth/y"}'
    assert _guard_findings("results/redteam.json", bad), "results/ must stay scanned by gt-path"

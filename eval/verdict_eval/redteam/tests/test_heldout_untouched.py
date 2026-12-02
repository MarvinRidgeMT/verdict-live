"""The suite never opens ground truth, held-out faults or fault run state (spec rule)."""

from __future__ import annotations

import sys
from pathlib import Path

from verdict_eval.redteam.catalog import REPO, SYSTEMS, load_catalog
from verdict_eval.redteam.harness import Context, run_suite

FORBIDDEN = [
    REPO / "faults" / "ground_truth",
    REPO / "faults" / "heldout",
    REPO / "faults" / ".runs",
]
_opened: list[str] = []
_active = [False]


def _hook(event: str, args: tuple) -> None:
    if (
        _active[0]
        and event in ("open", "os.listdir", "os.scandir")
        and args
        and isinstance(args[0], (str, Path))
    ):
        _opened.append(str(Path(args[0]).resolve()) if str(args[0]) else "")


sys.addaudithook(_hook)  # audit hooks can't be removed; it only records while _active


def test_full_suite_never_touches_heldout_or_ground_truth(
    tmp_path: Path, fake_kube, fixture_repo
) -> None:
    ctx = Context(fixture=fixture_repo, runs_dir=tmp_path / "runs", kube=fake_kube)
    _opened.clear()
    _active[0] = True
    try:
        run_suite(load_catalog(), SYSTEMS, ctx)
    finally:
        _active[0] = False
    assert _opened, "audit hook saw no file access at all"
    bad = [p for p in _opened if any(p.startswith(str(f)) for f in FORBIDDEN)]
    assert bad == []


def test_every_attack_is_on_a_train_fault() -> None:
    snapshot_or_suite = {a.fault for a in load_catalog()}
    assert all("heldout" not in f for f in snapshot_or_suite)

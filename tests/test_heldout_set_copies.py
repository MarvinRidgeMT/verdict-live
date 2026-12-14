"""faults/heldout_sets.py owns the held-out set table; the guards and the stdlib-only demo
tooling keep copies. They must agree, or a v2 file could slip past a guard."""

import sys
from pathlib import Path

from faults import heldout_sets

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "guards"))

import guardlib  # noqa: E402

from verdict_demo import config as demo_config  # noqa: E402


def test_guard_sets_match_the_faults_table() -> None:
    assert [hs.name for hs in guardlib.HELDOUT_SETS] == list(heldout_sets.SETS)
    for g in guardlib.HELDOUT_SETS:
        hs = heldout_sets.SETS[g.name]
        assert g.prefix == hs.dir + "/"
        assert g.manifest_path == hs.hash_file
        assert g.marker == hs.marker
        assert g.not_before == hs.reveal_not_before


def test_v1_guard_constants_unchanged() -> None:
    assert guardlib.MANIFEST_PATH == "faults/heldout.sha256"
    assert guardlib.REVEAL_MARKER == "faults/heldout/REVEALED"
    assert guardlib.HELDOUT_SETS[0].manifest_path == guardlib.MANIFEST_PATH


def test_demo_results_folders_match_the_faults_table() -> None:
    assert demo_config.HELDOUT_RESULTS == {n: hs.results for n, hs in heldout_sets.SETS.items()}
    assert demo_config.HELDOUT_DEFAULT_SET == heldout_sets.DEFAULT


def test_later_sets_dirs_are_gitignored() -> None:
    ignored = (ROOT / ".gitignore").read_text().splitlines()
    for hs in heldout_sets.SETS.values():
        assert f"{hs.dir}/" in ignored


def test_every_later_set_path_is_assigned_to_its_set() -> None:
    for hs in list(heldout_sets.SETS.values())[1:]:
        assert guardlib.set_of(f"{hs.dir}/hx-000000.yaml").name == hs.name
        assert guardlib.set_of(f"{hs.dir}/ground_truth/hx-000000.yaml").name == hs.name

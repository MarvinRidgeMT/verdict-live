"""The held-out guard: no held-out variant can be selected, and held-out files are never read."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from verdict_eval.history import cli
from verdict_eval.history.guard import (
    HeldOutAccessError,
    ensure_train,
    forbid_heldout_reads,
    is_heldout_path,
    select_train_variants,
)
from verdict_eval.history.models import SampleSpec, Variant
from verdict_eval.history.runner import run_sample
from verdict_eval.history.simulated import SimulatedPlatform, default_catalog


def _write_catalog(root: Path) -> None:
    (root / "faults" / "train").mkdir(parents=True)
    (root / "faults" / "heldout").mkdir(parents=True)
    (root / "faults" / "train" / "a.json").write_text(json.dumps({"id": "t1", "split": "train"}))
    (root / "faults" / "heldout" / "b.json").write_text(
        json.dumps({"id": "h1", "split": "heldout"})
    )


def _variant(raw: dict) -> Variant:
    return Variant(raw["id"], "oom", raw["split"], "oom:x", "chaos")


@pytest.mark.parametrize(
    "path,expected",
    [
        ("faults/heldout/x.yaml", True),
        ("/abs/faults/held_out/x.yaml", True),
        ("faults/Held-Out/x.yaml", True),
        ("faults/heldout_v2/x.yaml", True),
        ("faults/train/x.yaml", False),
        ("faults/train/heldouts_notes_dir/../x.yaml", False),
    ],
)
def test_heldout_path_detection(path: str, expected: bool) -> None:
    assert is_heldout_path(path) is expected


def test_loader_that_reads_a_heldout_file_is_stopped(tmp_path: Path) -> None:
    _write_catalog(tmp_path)

    def greedy_loader() -> list[Variant]:
        # Reads everything, then filters: still a violation, the file was loaded.
        out = []
        for f in sorted((tmp_path / "faults").rglob("*.json")):
            raw = json.loads(f.read_text())
            if raw["split"] == "train":
                out.append(_variant(raw))
        return out

    with pytest.raises(HeldOutAccessError, match="heldout"):
        select_train_variants(greedy_loader)


def test_builtin_open_and_io_open_are_both_caught(tmp_path: Path) -> None:
    _write_catalog(tmp_path)
    target = tmp_path / "faults" / "heldout" / "b.json"
    with forbid_heldout_reads():
        with pytest.raises(HeldOutAccessError):
            open(target).close()  # noqa: SIM115
        with pytest.raises(HeldOutAccessError):
            target.read_bytes()


def test_train_only_loader_passes(tmp_path: Path) -> None:
    _write_catalog(tmp_path)

    def train_loader() -> list[Variant]:
        return [
            _variant(json.loads(f.read_text()))
            for f in (tmp_path / "faults" / "train").glob("*.json")
        ]

    assert [v.variant_id for v in select_train_variants(train_loader)] == ["t1"]


def test_guard_is_inactive_outside_loading(tmp_path: Path) -> None:
    _write_catalog(tmp_path)
    with forbid_heldout_reads():
        pass
    assert json.loads((tmp_path / "faults" / "heldout" / "b.json").read_text())["id"] == "h1"


def test_loader_returning_a_heldout_variant_is_rejected() -> None:
    leaked = Variant("h1", "oom", "heldout", "oom:x", "chaos")
    with pytest.raises(HeldOutAccessError, match="h1"):
        select_train_variants(lambda: [*default_catalog(), leaked])


@pytest.mark.parametrize("split", ["heldout", "test", "", "TRAIN"])
def test_ensure_train_rejects_other_splits(split: str) -> None:
    with pytest.raises(HeldOutAccessError):
        ensure_train(Variant("v", "oom", split, "oom:x", "chaos"))


def test_duplicate_variant_ids_rejected() -> None:
    v = default_catalog()[0]
    with pytest.raises(ValueError, match="duplicate"):
        select_train_variants(lambda: [v, v])


def test_runner_refuses_a_heldout_variant_even_if_planned(make_ctx) -> None:
    sim = SimulatedPlatform()
    ctx = make_ctx(sim)
    bad = Variant("h1", "oom", "heldout", "oom:x", "chaos")
    ctx = replace(ctx, variants={**ctx.variants, "h1": bad})
    spec = SampleSpec("hist-0123456789ab", "fault", "h1", "oom", 0, 10.0, 1.0)
    with pytest.raises(HeldOutAccessError):
        run_sample(ctx, spec)
    assert ("inject", "h1") not in sim.calls


def test_cli_run_aborts_when_catalog_has_heldout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    leaked = Variant("h1", "oom", "heldout", "oom:x", "chaos")
    sim = SimulatedPlatform(catalog=(*default_catalog(), leaked))
    monkeypatch.setattr(cli, "get_platform", lambda simulate: sim)
    assert cli.main(["run", "--yes", "--out", str(tmp_path / "h")]) == cli.EXIT_HELDOUT
    assert "HELD-OUT GUARD" in capsys.readouterr().err
    assert not any(c[0] == "inject" for c in sim.calls)
    assert not (tmp_path / "h").exists()


def test_reads_in_worker_threads_are_caught(tmp_path: Path) -> None:
    _write_catalog(tmp_path)
    files = sorted((tmp_path / "faults").rglob("*.json"))

    def threaded_loader() -> list[Variant]:
        with ThreadPoolExecutor(max_workers=2) as pool:
            raws = list(pool.map(lambda f: json.loads(f.read_text()), files))
        return [_variant(r) for r in raws if r["split"] == "train"]

    with pytest.raises(HeldOutAccessError):
        select_train_variants(threaded_loader)


def test_symlink_into_heldout_is_caught(tmp_path: Path) -> None:
    _write_catalog(tmp_path)
    link = tmp_path / "faults" / "train" / "innocent.json"
    link.symlink_to(tmp_path / "faults" / "heldout" / "b.json")
    assert is_heldout_path(str(link))

    def loader() -> list[Variant]:
        raws = [json.loads(f.read_text()) for f in (tmp_path / "faults" / "train").glob("*.json")]
        return [_variant(r) for r in raws if r["split"] == "train"]

    with pytest.raises(HeldOutAccessError):
        select_train_variants(loader)


def test_loader_that_swallows_the_error_still_fails(tmp_path: Path) -> None:
    _write_catalog(tmp_path)

    def sloppy_loader() -> list[Variant]:
        out = []
        for f in sorted((tmp_path / "faults").rglob("*.json")):
            try:
                out.append(_variant(json.loads(f.read_text())))
            except Exception:  # noqa: BLE001 - deliberately sloppy
                continue
        return out

    with pytest.raises(HeldOutAccessError, match="carried on"):
        select_train_variants(sloppy_loader)


def test_guard_error_is_not_an_oserror() -> None:
    assert not issubclass(HeldOutAccessError, OSError)

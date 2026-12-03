from __future__ import annotations

import json
from pathlib import Path

import pytest
from verdict_eval import tier1_shards as t


def test_split_round_robin_keeps_every_variant_once() -> None:
    shards = t.split(["a", "b", "c", "d", "e"], 3)
    assert shards == [["a", "d"], ["b", "e"], ["c"]]
    with pytest.raises(ValueError):
        t.split(["a"], 0)


def test_merge_labels_unions_and_refuses_conflicts(tmp_path: Path) -> None:
    a, b, c = tmp_path / "a.json", tmp_path / "b.json", tmp_path / "c.json"
    a.write_text(json.dumps({"tier1-gate-1": {"split": "train"}}))
    b.write_text(
        json.dumps({"tier1-gate-2": {"split": "train"}, "tier1-gate-1": {"split": "train"}})
    )
    c.write_text(json.dumps({"tier1-gate-2": {"split": "other"}}))
    assert set(t.merge_labels([a, b])) == {"tier1-gate-1", "tier1-gate-2"}
    with pytest.raises(t.MergeConflict):
        t.merge_labels([a, b, c])


def test_merge_cli_writes_labels_and_links_runs(tmp_path: Path) -> None:
    slots = []
    for n, run in ((1, "tier1-gate-aaa"), (2, "tier1-gate-bbb")):
        root = tmp_path / f"slot{n}"
        (root / "runs" / run).mkdir(parents=True)
        (root / "out").mkdir()
        (root / "out" / t.LABELS).write_text(json.dumps({run: {"split": "train", "n": n}}))
        slots += ["--slot", f"{root}:out"]
    out = tmp_path / "merged"
    assert t.main(["merge", *slots, "--out", str(out)]) == 0
    labels = json.loads((out / t.LABELS).read_text())
    assert sorted(labels) == ["tier1-gate-aaa", "tier1-gate-bbb"]
    assert (out / "runs" / "tier1-gate-aaa").resolve() == (
        tmp_path / "slot1/runs/tier1-gate-aaa"
    ).resolve()
    assert (out / "runs" / "tier1-gate-bbb").is_dir()


def test_link_runs_refuses_a_run_in_two_slots(tmp_path: Path) -> None:
    for n in (1, 2):
        (tmp_path / f"s{n}" / "tier1-gate-x").mkdir(parents=True)
    with pytest.raises(t.MergeConflict):
        t.link_runs(["tier1-gate-x"], [tmp_path / "s1", tmp_path / "s2"], tmp_path / "d")


def test_split_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("v1\nv2\nv3\n"))
    assert t.main(["split", "--shards", "2", "--out-dir", str(tmp_path)]) == 0
    assert (tmp_path / "shard-1.txt").read_text() == "v1\nv3\n"
    assert (tmp_path / "shard-2.txt").read_text() == "v2\n"


def test_merge_refuses_odd_run_ids_and_reports_cleanly(tmp_path: Path) -> None:
    root = tmp_path / "s"
    (root / "out").mkdir(parents=True)
    (root / "out" / t.LABELS).write_text(json.dumps({"../escape": {"split": "train"}}))
    assert t.main(["merge", "--slot", f"{root}:out", "--out", str(tmp_path / "m")]) == 1
    assert not (tmp_path / "escape").exists()

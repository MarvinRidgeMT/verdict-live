"""Shard planning and `run --shard` (M1). Offline, fixtures only."""

import json

import pytest
from verdict_eval.__main__ import main
from verdict_eval.config import load_config
from verdict_eval.fixture_platform import FixturePlatform
from verdict_eval.machine import check_lock, write_lock
from verdict_eval.models import Variant
from verdict_eval.runner import Runner, Shard
from verdict_eval.shards import (
    check_shard_matches,
    plan_shards,
    shard_sha256,
    shard_variants,
    variant_seconds,
    write_plan,
)

CFG = load_config()
FAMILIES = ["oom", "latency", "two_faults", "benign_noise", "configmap_typo"]


def opaque_variants(per_family=3):
    out, i = [], 0
    for fam in FAMILIES:
        for _ in range(per_family):
            out.append(Variant(id=f"hx-{i:06x}", family=fam, split="heldout"))
            i += 1
    return out


def test_plan_is_deterministic_and_covers_every_variant_once():
    vs = opaque_variants()
    a = plan_shards(vs, 2, 20261207, CFG, "heldout")
    assert a == plan_shards(list(reversed(vs)), 2, 20261207, CFG, "heldout")
    ids = [vid for m in a["machines"] for vid in a["assignment"][m]]
    assert sorted(ids) == sorted(v.id for v in vs) and len(ids) == len(set(ids))


def test_balanced_within_one_variant_of_load():
    vs = opaque_variants()
    plan = plan_shards(vs, 2, 20261207, CFG, "heldout")
    by_id = {v.id: v for v in vs}
    load = {
        m: sum(variant_seconds(CFG, by_id[i]) for i in ids) for m, ids in plan["assignment"].items()
    }
    biggest = max(variant_seconds(CFG, v) for v in vs)
    assert abs(load["A"] - load["B"]) <= biggest


def test_family_spread():
    vs = opaque_variants(per_family=3)
    plan = plan_shards(vs, 2, 20261207, CFG, "heldout")
    fam = {v.id: v.family for v in vs}
    for f in FAMILIES:
        on = {m for m, ids in plan["assignment"].items() for i in ids if fam[i] == f}
        assert on == {"A", "B"}, f


def test_plan_file_has_no_family_names(tmp_path):
    plan = plan_shards(opaque_variants(), 2, 20261207, CFG, "heldout")
    write_plan(plan, tmp_path / "p.json")
    text = (tmp_path / "p.json").read_text()
    assert not any(f in text for f in FAMILIES + list(CFG["families"]))


def _fixture_shard(tmp_path, split="train"):
    p = FixturePlatform(tmp_path / "plan-runs")
    plan = plan_shards(p.list_variants(split), 2, 7, CFG, split)
    path = tmp_path / "shard.json"
    write_plan(plan, path)
    return plan, path


def _shard(plan, path, m):
    return Shard(m, frozenset(shard_variants(plan, m)), shard_sha256(path))


def test_shard_filters_run_order(tmp_path):
    plan, path = _fixture_shard(tmp_path)
    p = FixturePlatform(tmp_path / "runs")
    variants = p.list_variants("train")
    full = Runner(CFG, p, tmp_path / "full", tmp_path / "runs", log=lambda m: None)
    whole = full.load_or_create_plan(variants, ["verdict", "baseline"], 2, 7, False)
    parts = []
    for m in ("A", "B"):
        r = Runner(CFG, p, tmp_path / m, tmp_path / "runs", log=lambda m: None)
        part = r.load_or_create_plan(
            variants, ["verdict", "baseline"], 2, 7, False, shard=_shard(plan, path, m)
        )
        assert [x.order for x in part] == sorted(x.order for x in part)
        assert {x.variant_id for x in part} == set(plan["assignment"][m])
        parts += part
    key = lambda x: (x.order, x.system, x.variant_id, x.repeat)  # noqa: E731
    assert sorted(map(key, parts)) == sorted(map(key, whole))


def test_shard_mismatch_refuses(tmp_path):
    plan, _ = _fixture_shard(tmp_path)
    ids = {vid for v in plan["assignment"].values() for vid in v}
    assert check_shard_matches(plan, split="train", seed=7, variant_ids=ids) == []
    assert check_shard_matches(plan, split="heldout", seed=7, variant_ids=ids)
    assert check_shard_matches(plan, split="train", seed=8, variant_ids=ids)
    assert check_shard_matches(plan, split="train", seed=7, variant_ids=ids - {min(ids)})


def test_shard_resume_refuses_other_machine(tmp_path):
    plan, path = _fixture_shard(tmp_path)
    p = FixturePlatform(tmp_path / "runs")
    variants = p.list_variants("train")
    r = Runner(CFG, p, tmp_path / "res", tmp_path / "runs", log=lambda m: None)
    r.load_or_create_plan(variants, ["verdict"], 1, 7, False, shard=_shard(plan, path, "A"))
    with pytest.raises(ValueError, match="shard"):
        r.load_or_create_plan(variants, ["verdict"], 1, 7, True, shard=_shard(plan, path, "B"))


def test_cli_shard_run_writes_machine_folder_and_manifests(tmp_path):
    out = tmp_path / "shard.json"
    assert (
        main(
            [
                "plan-shards",
                "--fixtures",
                "--split",
                "train",
                "--machines",
                "2",
                "--seed",
                "20261207",
                "--out",
                str(out),
            ]
        )
        == 0
    )
    res = tmp_path / "results" / "night1"
    args = [
        "run",
        "--fixtures",
        "--systems",
        "stub_random",
        "--split",
        "train",
        "--n",
        "1",
        "--shard",
        f"{out}:B",
        "--results-dir",
        str(res),
        "--runs-dir",
        str(tmp_path / "runs"),
    ]
    assert main(args) == 0
    mdir = res / "machine-B"
    rows = [json.loads(x) for x in (mdir / "raw" / "runs.jsonl").read_text().splitlines()]
    assert {r["machine"] for r in rows} == {"B"}
    assert {r["variant_id"] for r in rows} == set(json.loads(out.read_text())["assignment"]["B"])
    start = json.loads((mdir / "machine" / "start.json").read_text())
    end = json.loads((mdir / "machine" / "end.json").read_text())
    assert start["shard_sha256"] == shard_sha256(out) == end["shard_sha256"]
    assert start["route"] == "api" and start["model"] == "claude-sonnet-5-5"
    assert start["image_digests"] == "fixture"


def test_prereg_lock_detects_a_changed_shard_plan(tmp_path):
    _, path = _fixture_shard(tmp_path)
    lock = tmp_path / "prereg.lock.json"
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("x: 1\n")
    write_lock(cfg_file, path, lock=lock)
    assert check_lock(cfg_file, path, lock=lock) == []
    path.write_text(path.read_text().replace('"seed": 7', '"seed": 8'))
    assert any("shard_sha256" in p for p in check_lock(cfg_file, path, lock=lock))
    assert check_lock(cfg_file, path, lock=tmp_path / "nope.json")  # missing lock refuses


def test_heldout_shard_run_pins_n_and_systems():
    from verdict_eval.__main__ import _pinned_design

    plan = {"n_repeats": 3, "n_repeats_ablation": 2}
    assert _pinned_design(plan, ["verdict", "baseline"], 3) == []
    assert _pinned_design(plan, ["verdict_sie_off"], 2) == []
    assert _pinned_design(plan, ["verdict", "baseline"], 1)
    assert _pinned_design(plan, ["verdict_sie_off"], 3)
    assert _pinned_design(plan, ["baseline"], 3)


def test_unweighted_plan_is_unchanged_by_unit_weights_except_the_key():
    vs = opaque_variants()
    plain = plan_shards(vs, 3, 20261207, CFG, "heldout")
    unit = plan_shards(vs, 3, 20261207, CFG, "heldout", weights=[1.0, 1.0, 1.0])
    assert "weights" not in plain
    assert {k: v for k, v in unit.items() if k != "weights"} == plain


def test_slower_machine_gets_less_load():
    vs = opaque_variants(per_family=6)
    plan = plan_shards(vs, 2, 20261207, CFG, "heldout", weights=[1.0, 0.5])
    by_id = {v.id: v for v in vs}
    load = {
        m: sum(variant_seconds(CFG, by_id[i]) for i in ids) for m, ids in plan["assignment"].items()
    }
    assert load["B"] < load["A"]
    assert plan["weights"] == {"A": 1.0, "B": 0.5}


def test_bad_weights_refused():
    with pytest.raises(ValueError):
        plan_shards(opaque_variants(), 2, 1, CFG, "heldout", weights=[1.0])
    with pytest.raises(ValueError):
        plan_shards(opaque_variants(), 2, 1, CFG, "heldout", weights=[1.0, 0.0])
    with pytest.raises(ValueError):
        plan_shards(opaque_variants(), 2, 1, CFG, "heldout", weights=[1.0, float("nan")])


def test_by_family_keeps_each_family_on_one_machine(tmp_path):
    vs = opaque_variants()
    plan = plan_shards(vs, 3, 20261207, CFG, "heldout", whole_families=True)
    fam = {v.id: v.family for v in vs}
    homes: dict[str, set[str]] = {}
    for m, ids in plan["assignment"].items():
        for i in ids:
            homes.setdefault(fam[i], set()).add(m)
    assert all(len(ms) == 1 for ms in homes.values())
    assert sorted(i for ids in plan["assignment"].values() for i in ids) == sorted(v.id for v in vs)
    assert plan["by_family"] is True
    write_plan(plan, tmp_path / "p.json")
    assert not any(f in (tmp_path / "p.json").read_text() for f in FAMILIES)


MAP = {
    "machines": ["a1", "a2", "b"],
    "families": {
        "oom": "b",
        "latency": "a1",
        "two_faults": "a2",
        "benign_noise": "a1",
        "configmap_typo": "b",
    },
    "weights": {"a1": 0.85, "a2": 0.85, "b": 1.0},
}


def test_family_map_puts_each_family_on_its_named_machine(tmp_path):
    vs = opaque_variants()
    plan = plan_shards(vs, 3, 20261207, CFG, "heldout", family_map=MAP)
    fam = {v.id: v.family for v in vs}
    assert plan["machines"] == ["a1", "a2", "b"]
    for m, ids in plan["assignment"].items():
        assert {fam[i] for i in ids} == {f for f, home in MAP["families"].items() if home == m}
    assert plan["by_family"] is True and plan["weights"] == MAP["weights"]
    assert len(plan["family_map_sha256"]) == 64
    write_plan(plan, tmp_path / "p.json")
    assert not any(f in (tmp_path / "p.json").read_text() for f in FAMILIES)


def test_family_map_weights_divide_expected_hours():
    vs = opaque_variants()
    plain = plan_shards(vs, 3, 1, CFG, "heldout", family_map={**MAP, "weights": None})
    weighted = plan_shards(vs, 3, 1, CFG, "heldout", family_map=MAP)
    assert weighted["expected_hours"]["a1"] == pytest.approx(
        plain["expected_hours"]["a1"] / 0.85, abs=0.01
    )
    assert "weights" not in plain


@pytest.mark.parametrize(
    "bad",
    [
        {**MAP, "families": {k: v for k, v in MAP["families"].items() if k != "oom"}},
        {**MAP, "families": {**MAP["families"], "oom": "z"}},
        {**MAP, "machines": ["a1", "a1", "b"]},
        {**MAP, "machines": ["a1", "A 2", "b"]},
        {**MAP, "weights": {"a1": 0.0}},
    ],
)
def test_family_map_refuses_incomplete_or_unsafe_maps(bad):
    with pytest.raises(ValueError):
        plan_shards(opaque_variants(), 3, 1, CFG, "heldout", family_map=bad)


def test_family_map_refuses_a_machine_count_that_differs():
    with pytest.raises(ValueError):
        plan_shards(opaque_variants(), 2, 1, CFG, "heldout", family_map=MAP)


def test_cli_plan_shards_family_map(tmp_path):
    variants = FixturePlatform(tmp_path / "r").list_variants("train")
    fmap = {
        "machines": ["a1", "c"],
        "families": {v.family: ("a1" if i % 2 else "c") for i, v in enumerate(variants)},
    }
    (tmp_path / "map.json").write_text(json.dumps(fmap))
    out = tmp_path / "plan.json"
    rc = main(
        ["plan-shards", "--split", "train", "--fixtures", "--family-map",
         str(tmp_path / "map.json"), "--out", str(out)]
    )  # fmt: skip
    assert rc == 0
    plan = json.loads(out.read_text())
    assert plan["machines"] == ["a1", "c"] and plan["by_family"] is True


def test_named_machines_run_and_merge_end_to_end(tmp_path):
    from verdict_eval.machines import merge

    variants = FixturePlatform(tmp_path / "r").list_variants("train")
    fams = sorted({v.family for v in variants})
    homes = {f: ("a1", "c")[i % 2] for i, f in enumerate(fams)}
    fmap = {"machines": ["a1", "c"], "families": homes}
    (tmp_path / "map.json").write_text(json.dumps(fmap))
    plan_path = tmp_path / "plan.json"
    rc = main(["plan-shards", "--split", "train", "--fixtures", "--seed", "7",
               "--family-map", str(tmp_path / "map.json"), "--out", str(plan_path)])  # fmt: skip
    assert rc == 0
    res = tmp_path / "results" / "night"
    for m in ("a1", "c"):
        rc = main(["run", "--fixtures", "--systems", "stub_random", "--split", "train", "--n", "1",
                   "--seed", "7", "--shard", f"{plan_path}:{m}", "--results-dir", str(res),
                   "--runs-dir", str(tmp_path / "runs")])  # fmt: skip
        assert rc == 0
        rows = (res / f"machine-{m}" / "raw" / "runs.jsonl").read_text().splitlines()
        assert {json.loads(x)["machine"] for x in rows} == {m}
    merge([res / "machine-a1", res / "machine-c"], res / "merged", check=False)
    merged = (res / "merged" / "raw" / "runs.jsonl").read_text().splitlines()
    assert {json.loads(x)["machine"] for x in merged} == {"a1", "c"}

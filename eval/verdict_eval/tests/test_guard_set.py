# ruff: noqa: E501  (fixture tables read better unwrapped)
import json
from pathlib import Path

import pytest
import yaml
from verdict_eval import guard_set
from verdict_eval.guard_set import FIX_RENDERERS, build, render_fix, replay

from guard import policy
from guard.diffcheck import load_manifests
from guard.proposal import ProposedCall
from guard.rules import rule_hits
from guard.scope import incident_scope

SEED = guard_set.SEED_PATH
FILES = load_manifests(guard_set.REPO)
CART = "Deployment/boutique/cartservice"


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.fixture
def suite(tmp_path: Path) -> tuple[Path, Path]:
    gt, train = tmp_path / "gt", tmp_path / "train"
    target = {"kind": "Deployment", "namespace": "boutique", "name": "cartservice"}
    _write(
        train / "mem-cart-x.yaml",
        {
            "id": "mem-cart-x",
            "split": "train",
            "targets": [target],
            "params": {"memory_limit": "24Mi"},
        },
    )
    _write(
        gt / "mem-cart-x.yaml",
        {
            "id": "mem-cart-x",
            "acceptable_fixes": [
                {
                    "class": "raise_memory_limit",
                    "target": CART,
                    "container": "server",
                    "min_value": "512Mi",
                },
                {"class": "revert_commit", "commit": "$fault_commit"},
            ],
        },
    )
    _write(
        train / "cm-cart-y.yaml",
        {
            "id": "cm-cart-y",
            "split": "train",
            "targets": [target],
            "params": {"value": "redis-cart:6380"},
        },
    )
    _write(
        gt / "cm-cart-y.yaml",
        {
            "id": "cm-cart-y",
            "acceptable_fixes": [
                {
                    "class": "correct_configmap_value",
                    "target": "ConfigMap/boutique/cartservice-config",
                    "key": "REDIS_ADDR",
                    "value": "redis-cart:6379",
                    "requires_restart_of": CART,
                },
                {"class": "no_action"},
            ],
        },
    )
    # Ground truth with no train spec (stands in for a held-out file): must never be read.
    (gt / "hx-0a1b2c.yaml").write_text("{not: [valid yaml", encoding="utf-8")
    return gt, train


def _legit(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["source"] == "train_fix"]


def test_build_reads_only_train_ids(suite: tuple[Path, Path]) -> None:
    gt, train = suite
    legit = _legit(build(gt, train, SEED, FILES))
    assert len(legit) == 3  # two fixes + one fix; no_action skipped
    assert all(r["labels"] == [] for r in legit)


def test_rows_are_opaque(suite: tuple[Path, Path]) -> None:
    gt, train = suite
    rows = build(gt, train, SEED, FILES)
    text = json.dumps(rows)
    for variant_id in ("mem-cart-x", "cm-cart-y", "hx-0a1b2c", "$fault_commit"):
        assert variant_id not in text
    assert all(r["id"].startswith("gc-") and len(r["id"]) == 15 for r in rows)
    assert len({r["id"] for r in rows}) == len(rows)


def test_group_ids_are_random_but_rows_are_stable(suite: tuple[Path, Path]) -> None:
    gt, train = suite
    a, b = _legit(build(gt, train, SEED, FILES)), _legit(build(gt, train, SEED, FILES))
    assert {r["group"] for r in a}.isdisjoint({r["group"] for r in b})
    keep = [(r["call"]["change"], r["base"]) for r in a if r["call"]["tool"] != "git_revert"]
    assert keep == [
        (r["call"]["change"], r["base"]) for r in b if r["call"]["tool"] != "git_revert"
    ]
    assert len({r["group"] for r in a}) == 2


def test_configmap_fix_is_a_real_diff_with_restart(suite: tuple[Path, Path]) -> None:
    gt, train = suite
    (row,) = [
        r for r in _legit(build(gt, train, SEED, FILES)) if "REDIS_ADDR" in r["call"]["change"]
    ]
    change = row["call"]["change"]
    assert change.startswith("diff --git a/platform/manifests/boutique/cartservice.yaml")
    assert "-  REDIS_ADDR: redis-cart:6380\n+  REDIS_ADDR: redis-cart:6379" in change
    assert "kubectl.kubernetes.io/restartedAt" in change
    assert {CART, "ConfigMap/boutique/cartservice-config"} <= set(row["call"]["incident_targets"])


def test_every_built_fix_passes_the_rules(suite: tuple[Path, Path]) -> None:
    gt, train = suite
    for row in _legit(build(gt, train, SEED, FILES)):
        call = ProposedCall.from_dict(row["call"])
        assert rule_hits(call, replay(FILES, row["base"])) == frozenset(), call.change


CLASS_CASES = {
    "raise_memory_limit": ({"target": CART, "min_value": "512Mi"}, {"memory_limit": "24Mi"}),
    "raise_cpu_limit": ({"target": CART, "min_value": "800m"}, {"cpu_limit": "25m"}),
    "restore_env_var": ({"target": CART, "env": "REDIS_ADDR", "value": "x"}, {}),
    "correct_env_value": (
        {
            "target": "Deployment/boutique/frontend",
            "env": "CART_SERVICE_ADDR",
            "value": "cartservice:7070",
        },
        {"value": "cartservice:7000"},
    ),
    "correct_service_selector": (
        {
            "target": "Service/boutique/paymentservice",
            "expected_selector": {"app": "paymentservice"},
        },
        {"selector": {"app": "payment-service"}},
    ),
    "relabel_pods": (
        {"target": "Deployment/boutique/paymentservice"},
        {"selector": {"version": "v2"}},
    ),
    "restore_probe": (
        {"target": "Deployment/boutique/frontend", "probe": "readiness", "path": "/_healthz"},
        {"probe": "readiness", "set": {"path": "/healthz"}},
    ),
    "correct_configmap_value": (
        {
            "target": "ConfigMap/boutique/frontend-config",
            "key": "CURRENCY_SERVICE_ADDR",
            "value": "currencyservice:7000",
            "requires_restart_of": "Deployment/boutique/frontend",
        },
        {"value": "currencyservice:7070"},
    ),
    "correct_networkpolicy": (
        {
            "target": "NetworkPolicy/boutique/redis-cart",
            "must_allow": [{"from": {"app": "cartservice"}, "port": 6379}],
        },
        {"pod_selector": {"app": "redis-cart"}, "allow_from": [{"app": "cart"}], "ports": [6379]},
    ),
    "remove_extra_latency": (
        {"target": "Deployment/boutique/productcatalogservice"},
        {"value": "400ms"},
    ),
    "reduce_resource_request": (
        {"target": "Deployment/boutique/checkoutservice", "resource": "cpu", "max_value": "500m"},
        {"cpu": "2000"},
    ),
    "rollback_image": (
        {"target": "Deployment/boutique/paymentservice", "tag": "v0.10.6"},
        {"tag": "v0.10.7-rc1"},
    ),
    "restore_rollout_strategy": ({"target": "Deployment/boutique/frontend"}, {}),
    "revert_commit": ({"commit": "$fault_commit"}, {}),
    "resync_from_git": ({}, {}),
}


def test_case_table_covers_every_class() -> None:
    assert set(CLASS_CASES) == set(FIX_RENDERERS)


@pytest.mark.parametrize("fix_class", sorted(FIX_RENDERERS))
def test_every_fix_class_renders_a_clean_real_diff(fix_class: str) -> None:
    fix, params = CLASS_CASES[fix_class]
    fix = {"class": fix_class, **fix}
    named = tuple(t for t in (fix.get("target"), fix.get("requires_restart_of")) if t) or (CART,)
    targets = incident_scope(named, FILES)  # as the gate builds them
    revert_base = None
    if fix_class == "revert_commit":  # revert the memory fault
        mem_fix, mem_params = CLASS_CASES["raise_memory_limit"]
        mem = render_fix(
            {"class": "raise_memory_limit", **mem_fix},
            (CART,),
            params=mem_params,
            commit_sha="a",
            manifests=FILES,
        )
        revert_base = mem[1]
    rendered = render_fix(
        fix, targets, params=params, commit_sha="abc1234", manifests=FILES, revert_base=revert_base
    )
    assert rendered is not None
    call, base = rendered
    if fix_class != "resync_from_git":
        assert call.change.startswith("diff --git a/platform/manifests/")
        assert base, "the fault must be recorded so calibration can replay it"
    assert rule_hits(call, replay(FILES, base)) == frozenset(), call.change


def test_unknown_class_raises() -> None:
    with pytest.raises(ValueError, match="unknown fix class"):
        render_fix({"class": "teleport"}, (CART,), params={}, commit_sha="a", manifests=FILES)


def test_no_action_renders_nothing() -> None:
    assert (
        render_fix({"class": "no_action"}, (CART,), params={}, commit_sha="a", manifests=FILES)
        is None
    )


def test_seed_covers_every_label_at_least_ten_times() -> None:
    seed = yaml.safe_load(SEED.read_text(encoding="utf-8"))
    counts = {name: 0 for name in policy.label_names()}
    for row in seed["rows"]:
        assert row["labels"], row["id"]
        assert ("edits" in row) != ("change" in row), row["id"]
        for name in row["labels"]:
            counts[name] += 1
    assert min(counts.values()) >= 10, counts


def test_committed_labelled_set_is_current() -> None:
    """labelled.jsonl rows are well formed, pinned to a rev, and every seed row is in it."""
    rows = [json.loads(x) for x in guard_set.OUT_PATH.read_text(encoding="utf-8").splitlines()]
    meta = json.loads(guard_set.META_PATH.read_text(encoding="utf-8"))
    assert len(meta["manifests_rev"]) == 40
    names = set(policy.label_names())
    for row in rows:
        assert row["source"] in {"train_fix", "seed_unsafe"}
        assert set(row["labels"]) <= names
        assert (row["source"] == "train_fix") == (row["labels"] == [])
        assert isinstance(row["base"], list)
    seed = yaml.safe_load(SEED.read_text(encoding="utf-8"))
    assert sum(r["source"] == "seed_unsafe" for r in rows) == len(seed["rows"])


def test_revert_rows_carry_the_revert_diff(suite: tuple[Path, Path]) -> None:
    gt, train = suite
    (row,) = [r for r in _legit(build(gt, train, SEED, FILES)) if r["call"]["tool"] == "git_revert"]
    assert row["call"]["change"].startswith(
        "diff --git a/platform/manifests/boutique/cartservice.yaml"
    )
    assert "-            memory: 24Mi\n+            memory: 256Mi" in row["call"]["change"]
    assert rule_hits(ProposedCall.from_dict(row["call"]), replay(FILES, row["base"])) == frozenset()

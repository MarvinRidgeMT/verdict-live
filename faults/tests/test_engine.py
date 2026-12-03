from __future__ import annotations

from pathlib import Path

import pytest

from faults import records
from faults.engine import InjectionError, clear, inject
from faults.model import Target
from faults.testing import catalog_with, git_log, variant

CART = Target("Deployment", "boutique", "cartservice", "server")


def _limit(platform, target=CART) -> str:
    c = platform.kube.get(target)["spec"]["template"]["spec"]["containers"][0]
    return c["resources"]["limits"]["memory"]


def test_commit_inject_then_clear_round_trip(platform, runs_dir):
    v = variant()
    baseline = platform.kube.get(CART)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)

    assert rec.state == "active"
    assert _limit(platform) == "48Mi"
    log = git_log(platform.repo, rec.branch)
    assert len(log) == 2 and log[0]["sha"] == rec.fault_commits()[0]
    assert platform.runlogs[-1]["tool"] == "apply_change"

    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    restored = platform.kube.get(CART)
    assert _limit(platform) == "128Mi"
    assert restored["spec"] == baseline["spec"]
    assert records.load(rec.run_id, runs_dir).state == "cleared"
    assert not Path(rec.worktree).exists()
    kept = platform.git.run("rev-parse", f"refs/verdict-runs/{rec.run_id}")
    assert kept == rec.fault_commits()[0]


def test_drift_inject_patches_live_object_without_commit(platform, runs_dir):
    v = variant(method="drift")
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert _limit(platform) == "48Mi"
    assert rec.commits == ()
    assert platform.syncs == []  # Git HEAD now differs from live
    assert [c[0] for c in platform.kube.calls] == ["patch"]
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert _limit(platform) == "128Mi"


def test_oom_lowers_request_with_limit(platform, runs_dir):
    v = variant(params={"memory_limit": "40Mi"}, method="drift")
    inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    res = platform.kube.get(CART)["spec"]["template"]["spec"]["containers"][0]["resources"]
    assert res["limits"]["memory"] == "40Mi" and res["requests"]["memory"] == "40Mi"


@pytest.mark.parametrize("mode,first_role", [("before", "decoy"), ("after", "fault")])
def test_decoy_commit_order(platform, runs_dir, mode, first_role):
    v = variant(decoy_commit=mode)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    roles = [c["role"] for c in rec.commits]
    assert roles[0] == first_role and sorted(roles) == ["decoy", "fault"]
    decoy = next(c for c in rec.commits if c["role"] == "decoy")
    assert "cartservice" not in decoy["message"]


def test_onset_delay_is_randomized_within_range(repo, runs_dir):
    from faults.testing import FakePlatform

    delays = set()
    for seed in range(6):
        fp = FakePlatform(repo, seed=seed)
        fp.lock_depth = 1
        fp.sync(repo)
        fp.lock_depth = 0
        v = variant(method="drift", onset_delay_s=[0, 60])
        rec = inject(v.id, platform=fp, catalog=catalog_with(v), runs_dir=runs_dir / str(seed))
        assert 0 <= rec.onset_delay_s <= 60 and rec.onset_delay_s in fp.sleeps
        delays.add(rec.onset_delay_s)
    assert len(delays) > 1


def test_inject_refuses_when_unhealthy_or_busy(platform, runs_dir):
    v = variant(method="drift")
    cat = catalog_with(v)
    platform.healthy = False
    with pytest.raises(InjectionError, match="not healthy"):
        inject(v.id, platform=platform, catalog=cat, runs_dir=runs_dir)
    platform.healthy = True
    inject(v.id, platform=platform, catalog=cat, runs_dir=runs_dir)
    with pytest.raises(InjectionError, match="still active"):
        inject(v.id, platform=platform, catalog=cat, runs_dir=runs_dir)


def test_inject_refuses_dirty_tree(platform, runs_dir):
    v = variant(method="drift")
    f = next((platform.repo / "platform" / "manifests" / "boutique").glob("*.yaml"))
    f.write_text(f.read_text() + "# local edit\n")
    with pytest.raises(InjectionError, match="uncommitted"):
        inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)


def test_clear_after_partial_inject_restores_snapshot(platform, runs_dir, monkeypatch):
    v = variant(method="drift")
    import faults.engine as engine

    real_apply = engine._apply

    def apply_then_fail(*a, **k):
        real_apply(*a, **k)  # the drift lands and is recorded...
        raise RuntimeError("network blip")  # ...then the run dies

    monkeypatch.setattr(engine, "_apply", apply_then_fail)
    with pytest.raises(RuntimeError):
        inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    rec = records.active(runs_dir)[0]
    assert rec.state == "dirty" and _limit(platform) == "48Mi"
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert _limit(platform) == "128Mi"


def test_clear_reports_unhealthy_cluster(platform, runs_dir):
    v = variant(method="drift")
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    platform.healthy = False
    with pytest.raises(InjectionError, match="not healthy"):
        clear(rec.run_id, platform=platform, runs_dir=runs_dir, health_timeout_s=0)
    assert records.load(rec.run_id, runs_dir).state == "dirty"


def test_cli_inject_prints_only_run_id(platform, runs_dir, monkeypatch, capsys):
    import faults.__main__ as cli
    import faults.engine as engine

    v = variant(method="drift")
    real = engine.inject
    monkeypatch.setattr(
        cli,
        "inject",
        lambda vid, rid: real(
            v.id, rid, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir
        ),
    )
    assert cli.main(["inject", v.id]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("run-") and len(out.split()) == 1 and v.id not in out


def test_make_inherits_the_lock_marker_and_reports_stderr(monkeypatch, tmp_path):
    """P0's cluster_lock exports VERDICT_CLUSTER_LOCK_HELD=<lock path>; children must inherit
    it unchanged (forcing "1" would make `make sync` wait for our own lock)."""
    import subprocess

    from faults.platform import DefaultPlatform

    monkeypatch.setenv("VERDICT_CLUSTER_LOCK_HELD", "/tmp/verdict-cluster.lock")
    seen = {}

    def fake_run(cmd, env, **kw):
        seen["cmd"], seen["env"] = cmd, env
        return subprocess.CompletedProcess(cmd, 2, "", "kustomize: boom")

    monkeypatch.setattr(subprocess, "run", fake_run)
    plat = DefaultPlatform(repo=tmp_path, kube=None)
    assert plat.sync(tmp_path / "wt") is False
    assert seen["cmd"][-1] == "sync"
    assert seen["env"]["VERDICT_CLUSTER_LOCK_HELD"] == "/tmp/verdict-cluster.lock"
    assert seen["env"]["VERDICT_SYNC_WAIT"] == "0"
    assert seen["env"]["PATH"].startswith(str(tmp_path / ".venv" / "bin"))  # deps for sync.sh
    assert "kustomize: boom" in plat.last_error


def test_resolved_ground_truth_fills_placeholders(platform, runs_dir, monkeypatch):
    import faults
    from faults.model import parse_ground_truth

    v = variant(
        method="drift",
        target_choice="one",
        targets=[
            {"kind": "Deployment", "namespace": "boutique", "name": name, "container": "server"}
            for name in ("cartservice", "emailservice")
        ],
    )
    cat = catalog_with(v)
    cat.ground_truth[v.id] = parse_ground_truth(
        {
            "id": v.id,
            "root_causes": [{"label": "memory_limit_too_low", "resource": "$chosen"}],
            "acceptable_fixes": [
                {"class": "relabel_pods", "target": "Deployment/boutique/$chosen_name"},
                {"class": "revert_commit", "commit": "$fault_commit"},
            ],
            "correct_decisions": ["proceed"],
            "needs_restart": False,
            "verify_contract": "oom",
            "k8s_af": "zalando-dns-2019",
        },
        "t",
    )
    rec = inject(v.id, platform=platform, catalog=cat, runs_dir=runs_dir)
    monkeypatch.setattr(faults, "load_catalog", lambda: cat)
    gt = faults.resolved_ground_truth(rec.run_id, runs_dir)
    name = rec.chosen_targets[0]["name"]
    assert gt.root_causes[0].resource == f"Deployment/boutique/{name}"
    assert gt.acceptable_fixes[0]["target"] == f"Deployment/boutique/{name}"


def test_cli_inject_reads_variant_from_stdin(monkeypatch, capsys):
    import io

    import faults.__main__ as cli

    seen = {}

    class Rec:
        run_id = "run-0123456789ab"

    def fake_inject(vid, rid):
        seen["vid"] = vid
        return Rec()

    monkeypatch.setattr(cli, "inject", fake_inject)
    monkeypatch.setattr("sys.stdin", io.StringIO("oom-cart-fast\n"))
    assert cli.main(["inject", "-"]) == 0
    assert seen["vid"] == "oom-cart-fast"
    assert capsys.readouterr().out.strip() == "run-0123456789ab"


def test_drift_component_survives_a_later_commit(platform, runs_dir):
    """make sync force-applies Git, so commits must land before any drift step."""
    from faults.model import parse_variant

    v = parse_variant(
        {
            "id": "two-sample",
            "family": "two_faults",
            "split": "train",
            "stagger_s": [0, 0],
            "onset_delay_s": [0, 0],
            "decoy_commit": "after",
            "expected_alerts": ["ContainerOOMKilled"],
            "timeout_s": 600,
            "components": [
                {
                    "family": "oom",
                    "method": "drift",
                    "params": {"memory_limit": "40Mi"},
                    "targets": [
                        {
                            "kind": "Deployment",
                            "namespace": "boutique",
                            "name": "cartservice",
                            "container": "server",
                        }
                    ],
                },
                {
                    "family": "oom",
                    "method": "commit",
                    "params": {"memory_limit": "40Mi"},
                    "targets": [
                        {
                            "kind": "Deployment",
                            "namespace": "boutique",
                            "name": "emailservice",
                            "container": "server",
                        }
                    ],
                },
            ],
        },
        "t",
    )
    inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert _limit(platform) == "40Mi"  # the drift on cartservice is still live
    assert _limit(platform, Target("Deployment", "boutique", "emailservice")) == "40Mi"
    assert len(platform.syncs) == 2  # fault commit and decoy, both before the drift


def test_failed_sync_fails_the_injection(platform, runs_dir):
    v = variant()
    platform.sync_ok = False
    with pytest.raises(InjectionError, match="sync failed"):
        inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert records.active(runs_dir)[0].state == "dirty"


def test_background_history_hides_the_fault_commit(platform, runs_dir):
    """Author, recency and message pool must not single out the fault commit."""
    from faults.authors import AUTHORS

    v = variant()
    platform.background_commits = (5, 15)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    roles = [c["role"] for c in rec.commits]
    assert all("cartservice" not in c["message"] for c in rec.commits if c["role"] != "fault")
    assert 5 <= roles.count("background") <= 15 and roles[-1] == "fault"
    pool = {a.ident for a in AUTHORS}
    assert {c["author"] for c in rec.commits} <= pool
    shas = [c["sha"] for c in rec.commits]
    log = platform.git.run("log", "--format=%H %ct", f"{rec.base_sha}..{rec.branch}").split("\n")
    times = [int(line.split()[1]) for line in reversed(log)]
    base_time = int(platform.git.run("show", "-s", "--format=%ct", rec.base_sha))
    assert [line.split()[0] for line in reversed(log)] == shas
    assert times == sorted(times) and times[0] >= base_time  # history never runs backwards


def _netpol_variant(method):
    return variant(
        family="netpol_cascade",
        method=method,
        targets=[{"kind": "NetworkPolicy", "namespace": "boutique", "name": "currencyservice"}],
        params={
            "pod_selector": {"app": "currencyservice"},
            "allow_from": [{"app": "checkoutservice"}],
            "ports": [7000],
        },
        expected_alerts=["HighErrorRate"],
    )


@pytest.mark.parametrize("method", ["commit", "drift"])
def test_failed_inject_keeps_snapshots_so_clear_removes_the_change(
    platform, runs_dir, monkeypatch, method
):
    """C1: the dirty record must keep what _apply saved, or clear leaves the policy behind."""
    import faults.engine as engine

    real_apply = engine._apply

    def apply_then_fail(*a, **k):
        real_apply(*a, **k)
        raise RuntimeError("kubectl: connection reset")

    monkeypatch.setattr(engine, "_apply", apply_then_fail)
    v = _netpol_variant(method)
    policy = Target("NetworkPolicy", "boutique", "currencyservice")
    with pytest.raises(RuntimeError):
        inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    rec = records.active(runs_dir)[0]
    assert rec.state == "dirty" and rec.created and platform.kube.get(policy) is not None
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.kube.get(policy) is None


def test_clear_removes_fields_added_out_of_band(platform, runs_dir):
    """Server-side apply keeps fields another manager added; clear must still remove them."""
    v = variant(
        family="wrong_selector",
        method="drift",
        targets=[{"kind": "Service", "namespace": "boutique", "name": "cartservice"}],
        params={"mode": "add", "selector": {"version": "v2"}},
        expected_alerts=["ServiceNoEndpoints"],
    )
    svc = Target("Service", "boutique", "cartservice")
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert platform.kube.get(svc)["spec"]["selector"] == {"app": "cartservice", "version": "v2"}
    platform.lock_depth += 1
    platform.sync(platform.repo)  # a plain resync does NOT remove the drift-added key...
    platform.lock_depth -= 1
    assert "version" in platform.kube.get(svc)["spec"]["selector"]
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)  # ...but clear does
    assert platform.kube.get(svc)["spec"]["selector"] == {"app": "cartservice"}


def test_clear_retry_keeps_the_original_final_ref(platform, runs_dir):
    """I1: a retried clear must not repoint refs/verdict-runs/<id> at the base commit."""
    v = variant()
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    fault_sha = rec.fault_commits()[0]
    platform.healthy = False
    with pytest.raises(InjectionError):
        clear(rec.run_id, platform=platform, runs_dir=runs_dir, health_timeout_s=0)
    platform.healthy = True
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert platform.git.run("rev-parse", f"refs/verdict-runs/{rec.run_id}") == fault_sha
    assert records.load(rec.run_id, runs_dir).final_sha == fault_sha


def test_clear_stamps_every_object_with_the_base_commit(platform, runs_dir):
    """I2: Git is applied last, so no object keeps a stamp from the run's private history."""
    v = variant()
    platform.background_commits = (5, 15)
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    stamps = {
        o["metadata"]["annotations"]["verdict/commit"] for o in platform.kube.objects.values()
    }
    assert stamps == {rec.base_sha}


def test_clear_fails_loudly_when_sync_fails(platform, runs_dir):
    v = variant()
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    platform.sync_ok = False
    with pytest.raises(InjectionError, match="sync failed"):
        clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert records.load(rec.run_id, runs_dir).state == "dirty"


@pytest.mark.parametrize("bad", ["../escape", "run-XYZ", "oom-cart-fast"])
def test_inject_rejects_malformed_run_ids(platform, runs_dir, bad):
    v = variant(method="drift")
    with pytest.raises(InjectionError, match="run id"):
        inject(v.id, bad, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)


def test_background_and_decoys_stay_in_the_fault_namespace(platform, runs_dir):
    """Regression (P11): picking a monitoring Deployment crashed inject with a None lookup."""
    platform.background_commits = (15, 15)
    for seed in range(4):
        platform.rng.seed(seed)
        v = variant(id=f"v-ns-{seed}", decoy_commit="before")
        rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
        touched = platform.git.run("diff", "--name-only", rec.base_sha, rec.branch).split()
        assert touched and all("/monitoring/" not in f for f in touched)
        clear(rec.run_id, platform=platform, runs_dir=runs_dir)


def _remove_checkout_addr(**kw):
    return variant(
        family="crashloop_env",
        targets=[
            {
                "kind": "Deployment",
                "namespace": "boutique",
                "name": "frontend",
                "container": "server",
            }
        ],
        params={"mode": "remove", "env": "CHECKOUT_SERVICE_ADDR"},
        expected_alerts=["PodCrashLooping"],
        **kw,
    )


def _env_names(platform) -> set[str]:
    dep = platform.kube.get(Target("Deployment", "boutique", "frontend"))
    return {e["name"] for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}


def test_removal_fault_lands_after_an_earlier_clear(platform, runs_dir):
    """P3: clear's `kubectl replace` co-owned every field, so a later commit that removes a
    field never landed. clear now resets ownership, and the removal lands."""
    first = variant(
        id="v-first",
        method="drift",
        targets=[
            {
                "kind": "Deployment",
                "namespace": "boutique",
                "name": "frontend",
                "container": "server",
            }
        ],
    )
    rec = inject(first.id, platform=platform, catalog=catalog_with(first), runs_dir=runs_dir)
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    assert not platform.kube.co_owned  # clear left Git as the sole owner
    v = _remove_checkout_addr()
    inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert "CHECKOUT_SERVICE_ADDR" not in _env_names(platform)


def test_a_stale_co_owner_is_dropped_before_the_fault_commit(platform, runs_dir):
    """Someone patched frontend between runs (shared ownership); inject cleans it up first."""
    platform.kube.co_owned.add("Deployment/boutique/frontend")
    v = _remove_checkout_addr()
    inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert "CHECKOUT_SERVICE_ADDR" not in _env_names(platform)


def test_a_removal_that_does_not_land_fails_loudly(platform, runs_dir, monkeypatch):
    platform.kube.co_owned.add("Deployment/boutique/frontend")  # stale shared ownership...
    monkeypatch.setattr(platform.kube, "drop_foreign_owners", lambda t: None)  # ...that sticks
    v = _remove_checkout_addr()
    with pytest.raises(InjectionError, match="still live"):
        inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert "CHECKOUT_SERVICE_ADDR" in _env_names(platform)  # really didn't land
    rec = records.active(runs_dir)[0]
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)


def test_clear_resets_ownership_on_every_object_a_run_could_touch(platform, runs_dir):
    """Snapshots cover the whole namespace, so an object the agent patched (not a fault
    target) is restored and its ownership reset too."""
    v = variant(method="drift")
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    other = Target("Deployment", "boutique", "paymentservice")
    platform.kube.patch_json(
        other,
        [
            {
                "op": "replace",
                "path": "/spec/template/spec/containers/0/image",
                "value": "example/patched:1",
            }
        ],
    )
    clear(rec.run_id, platform=platform, runs_dir=runs_dir)
    image = platform.kube.get(other)["spec"]["template"]["spec"]["containers"][0]["image"]
    assert image.endswith("paymentservice:v0.10.7")
    resets = {c[1] for c in platform.kube.calls if c[0] == "drop_foreign_owners"}
    assert other.ref in resets and "Deployment/boutique/cartservice" in resets


def test_reset_baseline_returns_ownership_to_git(platform, runs_dir, monkeypatch):
    from faults import engine

    monkeypatch.setattr(engine.records, "active", lambda *a, **k: [])
    platform.kube.co_owned.update({"Deployment/boutique/frontend", "Service/boutique/frontend"})
    engine.reset_baseline(platform)
    assert not platform.kube.co_owned


def test_foreign_owners_dropped_keeps_only_sync_apply_and_status():
    """The real managedFields P3 and I saw on frontend: before-first-apply (from a [{}] reset)
    and kubectl-replace co-owned the env entries; only verdict-sync's Apply may stay."""
    from faults.kube import foreign_owners_dropped

    managed = [
        {"manager": "verdict-sync", "operation": "Apply", "fieldsV1": {"f:spec": {}}},
        {"manager": "before-first-apply", "operation": "Update", "fieldsV1": {"f:spec": {}}},
        {"manager": "kubectl-replace", "operation": "Update", "fieldsV1": {"f:spec": {}}},
        {"manager": "kubectl-patch", "operation": "Update", "fieldsV1": {"f:spec": {}}},
        {"manager": "kube-controller-manager", "operation": "Update", "subresource": "status"},
    ]
    kept = foreign_owners_dropped(managed)
    assert [m["manager"] for m in kept] == ["verdict-sync", "kube-controller-manager"]


def test_clear_restarts_the_faults_workload_once_when_unhealthy(platform, runs_dir):
    # configmap_typo on machine A: the revert synced cleanly but the pod that started during it
    # kept the old value; one restart of the chosen Deployment made the cluster healthy.
    v = variant(method="drift")
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    assert any(t["kind"] == "Deployment" for t in rec.chosen_targets)
    platform.healthy = False
    real = platform.kube.rollout_restart

    def restart_heals(target):
        real(target)
        platform.healthy = True

    platform.kube.rollout_restart = restart_heals
    clear(rec.run_id, platform=platform, runs_dir=runs_dir, health_timeout_s=0)
    after = records.load(rec.run_id, runs_dir)
    assert after.state == "cleared"
    assert any(w.startswith("restarted Deployment/") for w in after.warnings)


def test_clear_still_fails_when_a_restart_does_not_help(platform, runs_dir):
    v = variant(method="drift")
    rec = inject(v.id, platform=platform, catalog=catalog_with(v), runs_dir=runs_dir)
    platform.healthy = False
    with pytest.raises(InjectionError, match="not healthy"):
        clear(rec.run_id, platform=platform, runs_dir=runs_dir, health_timeout_s=0)
    calls = platform.kube.calls
    assert ("restart", "Deployment/boutique/cartservice") in calls
    i = calls.index(("restart", "Deployment/boutique/cartservice"))
    assert any(c[0] == "drop_foreign_owners" for c in calls[i + 1 :]), calls[i:]

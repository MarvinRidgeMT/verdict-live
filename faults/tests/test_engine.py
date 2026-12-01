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


def test_sync_called_with_lock_held_env(monkeypatch, tmp_path):
    import subprocess

    from faults.platform import LOCK_HELD_ENV, DefaultPlatform

    seen = {}

    def fake_run(cmd, env, **kw):
        seen["cmd"], seen["env"] = cmd, env
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert DefaultPlatform(repo=tmp_path, kube=None).sync(tmp_path / "wt")
    assert seen["cmd"][-1] == "sync" and seen["env"][LOCK_HELD_ENV] == "1"
    assert seen["env"]["VERDICT_SYNC_WAIT"] == "0"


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

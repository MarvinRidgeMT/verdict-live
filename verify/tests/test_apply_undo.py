"""apply-and-check, undo and resync against a temp Git repo and an in-memory cluster.

Renders use the real `kubectl kustomize` (offline). Verify itself is stubbed: the runner
has its own tests; here we test what happens around a pass or a fail.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path

import pytest

from verdict_common.cluster import lock_path
from verdict_common.signing import verify_sig
from verify import apply as apply_mod
from verify import gitops, runner
from verify import rollback as undo_mod
from verify.fakes import (
    INCIDENT,
    FakeAlerts,
    FakeDrift,
    FakeFrontend,
    LiveCluster,
    healthy_prom,
)
from verify.runner import VerifyResult, validate_against
from verify.state import normalized

OTHER_INCIDENT = "inc-ffffffffffff"
CART = ("Deployment", "boutique", "cartservice")
CART_CM = ("ConfigMap", "boutique", "cartservice-config")

CART_YAML = """\
apiVersion: v1
kind: ConfigMap
metadata:
  name: cartservice-config
data:
  REDIS_ADDR: redis-cart:6379
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cartservice
spec:
  replicas: 1
  selector:
    matchLabels:
      app: cartservice
  template:
    metadata:
      labels:
        app: cartservice
    spec:
      containers:
        - name: server
          image: example/cartservice:v1
          env:
            - name: REDIS_ADDR
              valueFrom:
                configMapKeyRef:
                  name: cartservice-config
                  key: REDIS_ADDR
          resources:
            requests:
              cpu: 100m
              memory: 64Mi
            limits:
              cpu: 200m
              memory: 64Mi
---
apiVersion: v1
kind: Service
metadata:
  name: cartservice
spec:
  selector:
    app: cartservice
  ports:
    - port: 7070
      targetPort: 7070
"""

SECRET_YAML = """\
apiVersion: v1
kind: Secret
metadata:
  name: app-secret
stringData:
  token: placeholder
"""

PROM_YAML = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: prometheus
  namespace: monitoring
spec:
  selector:
    matchLabels: {app: prometheus}
  template:
    metadata:
      labels: {app: prometheus}
    spec:
      containers:
        - name: prometheus
          image: example/prometheus:v1
"""


UNREFERENCED_YAML = """\
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: not-rendered
  namespace: boutique
rules:
  - apiGroups: [""]
    resources: [pods]
    verbs: [get]
"""


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("VERDICT_RUNS_DIR", str(tmp_path / "runs"))
    # Pretend an ancestor holds the cluster lock, so unit tests never take the real one.
    monkeypatch.setenv("VERDICT_CLUSTER_LOCK_HELD", lock_path())
    root = tmp_path / "repo"
    m = root / "platform" / "manifests"
    (m / "boutique").mkdir(parents=True)
    (m / "monitoring").mkdir()
    (m / "kustomization.yaml").write_text("resources:\n  - boutique\n  - monitoring\n")
    (m / "boutique" / "kustomization.yaml").write_text(
        "namespace: boutique\nresources:\n  - cartservice.yaml\n  - secret.yaml\n"
    )
    (m / "boutique" / "cartservice.yaml").write_text(CART_YAML)
    (m / "boutique" / "secret.yaml").write_text(SECRET_YAML)
    (m / "monitoring" / "kustomization.yaml").write_text("resources:\n  - prometheus.yaml\n")
    (m / "monitoring" / "prometheus.yaml").write_text(PROM_YAML)
    (m / "unreferenced").mkdir()
    (m / "unreferenced" / "role.yaml").write_text(UNREFERENCED_YAML)
    (root / "README.md").write_text("repo\n")
    subprocess.run(["git", "init", "-q", "-b", "run/run-0123456789ab", str(root)], check=True)
    sh(root, "config", "user.name", "Test")
    sh(root, "config", "user.email", "test@example.com")
    sh(root, "add", "-A")
    sh(root, "commit", "-qm", "baseline manifests")
    return root


def synced_cluster(repo: Path, **kw) -> LiveCluster:
    return LiveCluster(gitops.render(repo, "HEAD").objects, **kw)


def env_for(repo: Path, live: LiveCluster) -> runner.ClusterEnv:
    return runner.ClusterEnv(
        kube=live,
        prom=healthy_prom(),
        alerts=FakeAlerts(),
        frontend=FakeFrontend(),
        drift=FakeDrift(),
        repo=repo,
        audit_dir=repo,
    )


def make_patch(repo: Path, edits: dict[str, str], tmp_path: Path) -> Path:
    """Edit files, capture `git diff` as the agent's patch, restore the tree."""
    for rel, (old, new) in edits.items():
        path = repo / rel
        text = path.read_text() if path.exists() else ""
        path.write_text(text.replace(old, new) if old else new)
    sh(repo, "add", "-N", ".")
    diff = sh(repo, "diff")
    sh(repo, "reset", "-q")
    sh(repo, "checkout", "-q", "--", ".")
    sh(repo, "clean", "-qfd")
    out = tmp_path / "fix.patch"
    out.write_text(diff)
    return out


def stub_verify(monkeypatch, passed: bool) -> list[dict]:
    calls: list[dict] = []

    def fake_run(contract, incident_id, targets=(), window_s=0, timeout_s=0, **kw):
        calls.append({"contract": contract, "targets": tuple(targets)})
        return VerifyResult(
            incident_id=incident_id,
            contract=contract,
            passed=passed,
            started="2026-12-01T12:00:00.000Z",
            ended="2026-12-01T12:02:00.000Z",
            checks=(
                {
                    "name": "no_oomkilled",
                    "pass": passed,
                    "observed": 0,
                    "threshold": 0,
                    "detail": "ok" if passed else "OOMKilled",
                },
            ),
            reason=None if passed else "timeout",
        )

    monkeypatch.setattr(runner, "run", fake_run)
    return calls


def go(repo, patch, live, **kw):
    return apply_mod.apply_and_check(
        patch,
        "oom",
        INCIDENT,
        kw.pop("identity", "patcher"),
        kw.pop("targets", ()),
        window_s=0,
        timeout_s=10,
        repo=repo,
        env=env_for(repo, live),
        applier=live,
        settle_window_s=0,
        settle_timeout_s=0,
        **kw,
    )


MEM = "platform/manifests/boutique/cartservice.yaml"
RAISE_MEMORY = {MEM: ("              memory: 64Mi\n---", "              memory: 256Mi\n---")}
RAISE_CPU = {MEM: ("              cpu: 200m", "              cpu: 500m")}


def limits(live: LiveCluster) -> dict:
    return live.objects[CART]["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]


# --- validation --------------------------------------------------------------------------


def test_rejects_patch_outside_platform_manifests(repo, tmp_path):
    patch = make_patch(repo, {"README.md": ("repo", "changed")}, tmp_path)
    plan = apply_mod.validate_patch(repo, patch)
    assert any("outside platform/manifests" in r for r in plan.refusals)


def test_rejects_patch_that_creates_an_object(repo, tmp_path):
    extra = (
        MEM,
        (
            "",
            CART_YAML + "---\napiVersion: v1\nkind: ConfigMap\nmetadata:\n"
            "  name: new-cm\ndata: {a: b}\n",
        ),
    )
    patch = make_patch(repo, {extra[0]: extra[1]}, tmp_path)
    plan = apply_mod.validate_patch(repo, patch)
    assert any("create" in r for r in plan.refusals)


def test_rejects_patch_touching_a_secret(repo, tmp_path):
    rel = "platform/manifests/boutique/secret.yaml"
    patch = make_patch(repo, {rel: ("placeholder", "changed")}, tmp_path)
    assert any("Secret" in r for r in apply_mod.validate_patch(repo, patch).refusals)


def test_rejects_patch_outside_the_app_namespace(repo, tmp_path):
    rel = "platform/manifests/monitoring/prometheus.yaml"
    patch = make_patch(repo, {rel: ("prometheus:v1", "prometheus:v2")}, tmp_path)
    assert any("monitoring" in r for r in apply_mod.validate_patch(repo, patch).refusals)


def test_rejected_patch_writes_apply_json_and_commits_nothing(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    live = synced_cluster(repo)
    head = gitops.head(repo)
    patch = make_patch(repo, {"README.md": ("repo", "x")}, tmp_path)
    result = go(repo, patch, live)
    assert result.outcome == "rejected" and not result.applied
    assert gitops.head(repo) == head and live.calls == []
    doc = json.loads(Path(result.path).read_text())
    validate_against(doc, apply_mod.APPLY_SCHEMA)
    assert verify_sig(doc) and doc["doc_type"] == "apply"  # ADD-06: signed, typed


def test_refuses_to_commit_outside_a_run_branch(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    sh(repo, "checkout", "-qb", "main")
    patch = make_patch(repo, RAISE_MEMORY, tmp_path)
    result = go(repo, patch, synced_cluster(repo))
    assert result.outcome == "rejected"
    assert any("run/" in r for r in result.refusals)


# --- good fix ----------------------------------------------------------------------------


def test_good_fix_is_committed_applied_as_patcher_and_verified(repo, tmp_path, monkeypatch):
    calls = stub_verify(monkeypatch, True)
    live = synced_cluster(repo)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)

    assert result.outcome == "verified" and result.applied and result.verified
    assert not result.reverted
    message = gitops.message_of(repo, result.commit)
    assert f"Verdict-Incident: {INCIDENT}" in message
    (kind, identity, key, patch) = live.calls[0]
    assert (kind, identity, key) == ("patch", "patcher", CART)
    assert patch["spec"]["template"]["spec"]["containers"] == [
        {"name": "server", "resources": {"limits": {"memory": "256Mi"}}}
    ]
    assert patch["metadata"]["annotations"]["verdict/commit"] == result.commit
    assert limits(live) == {"cpu": "200m", "memory": "256Mi"}
    assert calls == [{"contract": "oom", "targets": ("Deployment/boutique/cartservice",)}]
    doc = json.loads(Path(result.path).read_text())
    validate_against(doc, apply_mod.APPLY_SCHEMA)
    assert doc["verified"] is True and doc["reverted"] is False


def test_broken_runlog_does_not_stop_apply(repo, tmp_path, monkeypatch):
    """ADD-06 review: a hand-written or torn line in the run log must not leave a committed
    fix unapplied and unverified. append_runlog chains past it; audit flags the line."""
    stub_verify(monkeypatch, True)
    log = runner.runlog_path(INCIDENT)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('{"legacy": true}\n{"torn": ', encoding="utf-8")
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), synced_cluster(repo))
    assert result.outcome == "verified" and result.applied
    from verdict_common.audit import verify_chain

    assert verify_chain(log).line == 1  # the damaged line is still reported


def test_failure_logging_the_commit_still_rolls_back(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    real = runner.write_runlog

    def flaky(incident_id, tool, *a, **kw):
        if tool == "verify.commit":
            raise OSError("disk full")
        return real(incident_id, tool, *a, **kw)

    monkeypatch.setattr(runner, "write_runlog", flaky)
    live = synced_cluster(repo)
    head = gitops.head(repo)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome != "verified" and result.reverted
    assert any("disk full" in e for e in result.apply_errors) or result.refusals
    assert gitops.head(repo) != head  # the commit is reverted by a revert commit, not lost


def test_configmap_fix_restarts_readers_through_the_sync_config_hash(repo, tmp_path, monkeypatch):
    """Like `make sync`: Git gets only the ConfigMap edit; the reader's pod template gets a
    new verdict/config-hash in the applied delta, so its pods restart onto the new value."""
    stub_verify(monkeypatch, True)
    live = synced_cluster(repo)
    old_hash = live.objects[CART]["spec"]["template"]["metadata"]["annotations"][
        "verdict/config-hash"
    ]
    patch = make_patch(repo, {MEM: ("redis-cart:6379", "redis-cart:6380")}, tmp_path)
    result = go(repo, patch, live, targets=("ConfigMap/boutique/cartservice-config",))
    assert result.outcome == "verified"
    assert result.restart_bumped == ("cartservice",)
    assert gitops.files_changed(repo, result.commit) == [MEM]
    assert "verdict/config-hash" not in gitops.git(repo, "show", f"{result.commit}:{MEM}")
    new_hash = live.objects[CART]["spec"]["template"]["metadata"]["annotations"][
        "verdict/config-hash"
    ]
    assert len(new_hash) == 16 and new_hash != old_hash
    assert live.objects[CART_CM]["data"]["REDIS_ADDR"] == "redis-cart:6380"


# --- bad fix: revert, fault still there --------------------------------------------------


def test_bad_fix_is_reverted_and_drift_fault_is_left_exactly_in_place(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, False)
    live = synced_cluster(repo)
    # The fault: someone hot-patched the memory limit down (drift, no commit).
    live.objects[CART]["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"][
        "memory"
    ] = "32Mi"
    before = copy.deepcopy(live.objects)

    result = go(repo, make_patch(repo, RAISE_CPU, tmp_path), live)

    assert result.outcome == "reverted"
    assert result.applied and result.verified is False and result.reverted
    assert result.back_to_prefix_state is True
    assert limits(live) == {"cpu": "200m", "memory": "32Mi"}  # bad fix gone, fault still there
    for key, obj in before.items():
        assert normalized(live.objects[key]) == normalized(obj), key
    revert = result.revert_commit
    assert gitops.find_revert(repo, result.commit, INCIDENT) == revert
    assert f"Verdict-Incident: {INCIDENT}" in gitops.message_of(repo, revert)
    admin_calls = [c for c in live.calls if c[1] is None]
    assert admin_calls and all(c[0] == "patch" for c in admin_calls)
    doc = json.loads(Path(result.path).read_text())
    assert doc["back_to_prefix_state"] is True and doc["verified"] is False


def test_forbidden_apply_is_recorded_and_rolled_back(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    live = synced_cluster(repo, forbid=frozenset({"patcher"}))
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome == "apply_failed" and not result.applied
    assert "Forbidden" in result.apply_errors[0]
    assert result.reverted and result.back_to_prefix_state
    assert limits(live)["memory"] == "64Mi"


# --- undo guards and idempotency ---------------------------------------------------------


def fix_commit(repo: Path, incident: str) -> str:
    path = repo / MEM
    path.write_text(path.read_text().replace("cpu: 200m", "cpu: 300m"))
    return gitops.commit_all(repo, "tune cartservice cpu", incident)


def test_undo_refuses_a_commit_from_another_incident(repo):
    sha = fix_commit(repo, OTHER_INCIDENT)
    live = synced_cluster(repo)
    with pytest.raises(undo_mod.UndoRefused, match="not from incident"):
        undo_mod.undo(
            sha,
            INCIDENT,
            repo=repo,
            env=env_for(repo, live),
            applier=live,
            settle_window_s=0,
            settle_timeout_s=0,
        )
    assert gitops.find_revert(repo, sha, OTHER_INCIDENT) is None


def test_undo_refuses_a_commit_without_any_incident_trailer(repo):
    path = repo / MEM
    path.write_text(path.read_text().replace("cpu: 200m", "cpu: 300m"))
    sha = gitops.commit_all(repo, "tune", INCIDENT)
    sh(repo, "commit", "--amend", "-qm", f"tune (mentions {INCIDENT} but no trailer)")
    sha = gitops.head(repo)
    with pytest.raises(undo_mod.UndoRefused):
        undo_mod.undo(
            sha,
            INCIDENT,
            repo=repo,
            env=env_for(repo, synced_cluster(repo)),
            applier=synced_cluster(repo),
            settle_window_s=0,
            settle_timeout_s=0,
        )


def test_undo_twice_creates_one_revert(repo):
    sha = fix_commit(repo, INCIDENT)
    live = synced_cluster(repo)
    kw = dict(
        repo=repo, env=env_for(repo, live), applier=live, settle_window_s=0, settle_timeout_s=0
    )
    first = undo_mod.undo(sha, INCIDENT, **kw)
    second = undo_mod.undo(sha, INCIDENT, **kw)
    assert first.reverted and not first.already_reverted
    assert second.already_reverted and second.revert_commit == first.revert_commit
    log = sh(repo, "log", "--format=%s")
    assert log.count("Revert ") == 1
    assert limits(live)["cpu"] == "200m"
    assert first.back_to_prefix_state and second.back_to_prefix_state
    doc = json.loads(Path(second.path).read_text())
    validate_against(doc, undo_mod.UNDO_SCHEMA)
    assert verify_sig(doc) and doc["doc_type"] == "undo"  # ADD-06: signed, typed


def test_undo_does_not_require_baseline_health(repo, monkeypatch):
    """The original fault may still be there: undo checks state and 'no worse', never
    baseline_health."""
    sha = fix_commit(repo, INCIDENT)
    live = synced_cluster(repo)
    called = []
    monkeypatch.setattr(runner, "run", lambda *a, **k: called.append(a) or None)
    undo_mod.undo(
        sha,
        INCIDENT,
        repo=repo,
        env=env_for(repo, live),
        applier=live,
        settle_window_s=0,
        settle_timeout_s=0,
    )
    assert called == []


# --- resync ------------------------------------------------------------------------------


def test_resync_reapplies_git_head_over_drift_as_the_patcher(repo):
    live = synced_cluster(repo)
    live.objects[CART]["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"][
        "memory"
    ] = "32Mi"
    result = undo_mod.resync(
        INCIDENT, "patcher", ("cartservice",), repo=repo, env=env_for(repo, live), applier=live
    )
    assert limits(live)["memory"] == "64Mi"
    assert {c[:3] for c in live.calls} == {("apply", "patcher", CART)}
    assert result.applied == ("Deployment/boutique/cartservice",)
    doc = json.loads(Path(result.path).read_text())
    validate_against(doc, undo_mod.RESYNC_SCHEMA)
    assert verify_sig(doc) and doc["doc_type"] == "resync"  # ADD-06: signed, typed


# --- regression tests from code review ---------------------------------------------------


def _drift_memory(live: LiveCluster, value: str) -> None:
    live.objects[CART]["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"][
        "memory"
    ] = value


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"contract": "oom-typo"}, "unknown contract"),
        ({"targets": ("Pod/boutique/x",)}, "unsupported target kind"),
        ({"incident_id": "../../etc"}, "opaque"),
        ({"message": "ok\n\nVerdict-Incident: inc-ffffffffffff"}, "single line"),
        ({"identity": "admin"}, "identity"),
    ],
)
def test_bad_arguments_are_refused_before_anything_changes(
    repo, tmp_path, monkeypatch, kwargs, match
):
    stub_verify(monkeypatch, True)
    live = synced_cluster(repo)
    head = gitops.head(repo)
    patch = make_patch(repo, RAISE_MEMORY, tmp_path)
    args = {"contract": "oom", "incident_id": INCIDENT, "identity": "patcher", "targets": ()}
    args.update(kwargs)
    with pytest.raises(Exception, match=match):
        apply_mod.apply_and_check(
            patch,
            args["contract"],
            args["incident_id"],
            args["identity"],
            args["targets"],
            window_s=0,
            timeout_s=10,
            message=kwargs.get("message"),
            repo=repo,
            env=env_for(repo, live),
            applier=live,
        )
    assert gitops.head(repo) == head and live.calls == [] and gitops.is_clean(repo)


def test_an_exception_after_the_commit_rolls_the_fix_back(repo, tmp_path, monkeypatch):
    def explode(*a, **k):
        raise RuntimeError("verify blew up")

    monkeypatch.setattr(runner, "run", explode)
    live = synced_cluster(repo)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome == "apply_failed" and "verify blew up" in result.apply_errors[0]
    assert result.reverted and result.back_to_prefix_state
    assert limits(live)["memory"] == "64Mi"


def test_bad_fix_on_the_drifted_field_restores_the_drift_exactly(repo, tmp_path, monkeypatch):
    """Fault: memory hot-patched to 32Mi. Bad fix: Git 64Mi -> 80Mi (wrong magnitude).
    Undo must bring back 32Mi (the pre-fix state), not Git's 64Mi."""
    stub_verify(monkeypatch, False)
    live = synced_cluster(repo)
    _drift_memory(live, "32Mi")
    wrong = {MEM: ("              memory: 64Mi\n---", "              memory: 80Mi\n---")}
    result = go(repo, make_patch(repo, wrong, tmp_path), live)
    assert result.outcome == "reverted" and result.back_to_prefix_state is True
    assert limits(live)["memory"] == "32Mi"


def test_a_refused_apply_writes_nothing_on_undo(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    live = synced_cluster(repo, forbid=frozenset({"patcher"}))
    _drift_memory(live, "32Mi")
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome == "apply_failed" and result.back_to_prefix_state
    assert [c for c in live.calls if c[1] is None] == []  # no admin writes at all
    assert limits(live)["memory"] == "32Mi"


def test_repeat_undo_does_not_clobber_a_later_fix(repo):
    live = synced_cluster(repo)
    kw = dict(
        repo=repo, env=env_for(repo, live), applier=live, settle_window_s=0, settle_timeout_s=0
    )
    bad = fix_commit(repo, INCIDENT)  # cpu 300m
    live.patch(
        CART,
        {
            "spec": {
                "template": {
                    "spec": {
                        "containers": [{"name": "server", "resources": {"limits": {"cpu": "300m"}}}]
                    }
                }
            }
        },
        "patcher",
    )
    undo_mod.undo(bad, INCIDENT, **kw)
    assert limits(live)["cpu"] == "200m"
    path = repo / MEM
    path.write_text(path.read_text().replace("memory: 64Mi\n---", "memory: 512Mi\n---"))
    gitops.commit_all(repo, "raise cartservice memory", INCIDENT)
    live.patch(
        CART,
        {
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {"name": "server", "resources": {"limits": {"memory": "512Mi"}}}
                        ]
                    }
                }
            }
        },
        "patcher",
    )
    writes_before = len(live.calls)

    again = undo_mod.undo(bad, INCIDENT, **kw)

    assert again.already_reverted and again.skipped
    assert len(live.calls) == writes_before
    assert limits(live) == {"cpu": "200m", "memory": "512Mi"}


def test_rejects_an_edit_to_a_file_kustomize_does_not_render(repo, tmp_path):
    rel = "platform/manifests/unreferenced/role.yaml"
    edits = {**RAISE_MEMORY, rel: ("verbs: [get]", "verbs: [get, delete]")}
    plan = apply_mod.validate_patch(repo, make_patch(repo, edits, tmp_path))
    assert any(
        "not a kind a fix may change" in r or "not part of the rendered" in r for r in plan.refusals
    ), plan.refusals


def test_rejects_a_kustomization_change(repo, tmp_path):
    rel = "platform/manifests/boutique/kustomization.yaml"
    edits = {**RAISE_MEMORY, rel: ("  - secret.yaml\n", "")}
    plan = apply_mod.validate_patch(repo, make_patch(repo, edits, tmp_path))
    assert any("kustomization" in r for r in plan.refusals)


def test_commit_contains_only_the_patch_files(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), synced_cluster(repo))
    assert gitops.files_changed(repo, result.commit) == [MEM]


def test_trailer_must_be_unique_and_in_the_trailer_block(repo):
    path = repo / MEM
    path.write_text(path.read_text().replace("cpu: 200m", "cpu: 250m"))
    sh(
        repo,
        "commit",
        "-qam",
        f"tune\n\nVerdict-Incident: {INCIDENT}\nVerdict-Incident: {OTHER_INCIDENT}",
    )
    two = gitops.head(repo)
    assert not gitops.belongs_to_incident(repo, two, INCIDENT)
    assert not gitops.belongs_to_incident(repo, two, OTHER_INCIDENT)
    path.write_text(path.read_text().replace("cpu: 250m", "cpu: 260m"))
    sh(repo, "commit", "-qam", f"Verdict-Incident: {INCIDENT} in the subject only")
    assert not gitops.belongs_to_incident(repo, gitops.head(repo), INCIDENT)


def test_a_commit_that_only_mentions_a_revert_is_not_one(repo):
    sha = fix_commit(repo, INCIDENT)
    path = repo / MEM
    path.write_text(path.read_text().replace("memory: 64Mi\n---", "memory: 65Mi\n---"))
    sh(
        repo,
        "commit",
        "-qam",
        f"note\n\nThis reverts commit {sha}.\n\nVerdict-Incident: {INCIDENT}",
    )
    assert gitops.find_revert(repo, sha, INCIDENT) is None


def test_verify_targets_include_what_the_incident_is_about(repo, tmp_path, monkeypatch):
    calls = stub_verify(monkeypatch, True)
    incident = {
        "alerts": [
            {
                "labels": {
                    "alertname": "HighErrorRate",
                    "namespace": "boutique",
                    "service": "frontend",
                }
            }
        ],
        "pods": [
            {
                "namespace": "boutique",
                "name": "redis-cart-6b4-x",
                "owner": {"kind": "ReplicaSet", "name": "redis-cart-6b45f48f64"},
            }
        ],
    }
    rdir = Path(runner.config.run_dir(INCIDENT))
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "incident.json").write_text(json.dumps(incident))
    go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), synced_cluster(repo))
    assert set(calls[0]["targets"]) >= {
        "Deployment/boutique/frontend",
        "Deployment/boutique/redis-cart",
        "Deployment/boutique/cartservice",
    }


def test_drift_counts_live_objects_missing_from_git_but_not_system_ones(repo):
    from verify.drift import check_drift

    live = synced_cluster(repo)
    for name in ("hotfix-config", "kube-root-ca.crt"):
        live.objects[("ConfigMap", "boutique", name)] = {
            "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": "boutique"},
            "data": {"a": "b"},
        }
    reports = {
        r.key[2]: r
        for r in check_drift(
            [
                ("ConfigMap", "boutique", "hotfix-config"),
                ("ConfigMap", "boutique", "kube-root-ca.crt"),
                ("ConfigMap", "boutique", "never-existed"),
            ],
            repo,
            kube=live,
        )
    }
    assert reports["hotfix-config"].drifted
    assert not reports["kube-root-ca.crt"].drifted
    assert not reports["never-existed"].drifted


# --- Codex round 2 -----------------------------------------------------------------------


def test_resync_fails_when_a_target_is_not_in_git(repo):
    # #4: a live-only object (created by drift) cannot be re-synced from Git; silently
    # dropping it made resync report success after applying nothing.
    live = synced_cluster(repo)
    result = undo_mod.resync(
        INCIDENT,
        "patcher",
        ("NetworkPolicy/boutique/only-live",),
        repo=repo,
        env=env_for(repo, live),
        applier=live,
    )
    assert not result.passed
    assert result.applied == ()
    assert any("not in Git" in e for e in result.errors)
    assert live.calls == []


def test_resync_reports_mixed_targets(repo):
    live = synced_cluster(repo)
    result = undo_mod.resync(
        INCIDENT,
        "patcher",
        ("cartservice", "NetworkPolicy/boutique/only-live"),
        repo=repo,
        env=env_for(repo, live),
        applier=live,
    )
    assert result.applied == ("Deployment/boutique/cartservice",)
    assert not result.passed


@pytest.mark.parametrize("bad", ["run-0123456789ab", "inc-XYZ", "../../etc"])
def test_undo_and_resync_refuse_non_incident_ids_before_touching_anything(tmp_path, bad):
    # #14: only inc-<12 hex> is an incident id; refuse before any git or cluster access.
    with pytest.raises(ValueError, match="incident id"):
        undo_mod.undo("deadbeef", bad, repo=tmp_path)
    with pytest.raises(ValueError, match="incident id"):
        undo_mod.resync(bad, repo=tmp_path)


def test_a_failure_writing_the_prefix_after_the_commit_still_reverts(repo, tmp_path, monkeypatch):
    # #10: anything between the commit and the protected block must also roll back, or an
    # unverified fix stays in Git for the next sync to apply.
    stub_verify(monkeypatch, True)

    def disk_full(*a, **k):
        raise OSError("No space left on device")

    monkeypatch.setattr(apply_mod, "_save_prefix", disk_full)
    live = synced_cluster(repo)
    head_before = gitops.head(repo)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome == "apply_failed"
    assert "No space left" in result.apply_errors[0]
    assert result.reverted and result.revert_commit
    assert gitops.head(repo) != head_before  # the revert is a new commit
    assert sh(repo, "diff", head_before, "HEAD", "--", "platform").strip() == ""
    assert limits(live)["memory"] == "64Mi"


def test_revert_leaves_a_clean_repo_when_the_commit_step_fails(repo):
    # #9: a failing commit (hook, disk, identity) must not leave a half-done revert behind.
    sha = fix_commit(repo, INCIDENT)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(gitops.GitError):
        gitops.revert(repo, sha, INCIDENT)
    assert gitops.head(repo) == sha
    assert gitops.is_clean(repo)
    assert not (repo / ".git" / "REVERT_HEAD").exists()


def test_kube_errors_never_carry_patch_bodies():
    # #13: kubectl's patch payload holds ConfigMap and env values; it must not reach
    # apply_errors or run logs.
    from verify.kube import KubeError

    exc = KubeError(
        [
            "--context",
            "kind-verdict",
            "-n",
            "boutique",
            "patch",
            "configmap",
            "frontend-config",
            "--type",
            "strategic",
            "-p",
            '{"data":{"API_KEY":"s3cret"}}',
        ],
        1,
        'Error from server (Forbidden): configmaps "frontend-config" is forbidden',
    )
    assert "s3cret" not in str(exc)
    assert "<redacted>" in str(exc) and "forbidden" in str(exc)
    exc2 = KubeError(["patch", "deploy", "x", '--patch={"spec":{"a":"s3cret"}}'], 1, "boom")
    assert "s3cret" not in str(exc2)


def test_rejects_making_a_configmap_immutable(repo, tmp_path):
    # #1: immutable: true can never be undone, so it is refused before any commit.
    patch = make_patch(
        repo,
        {
            MEM: (
                "  name: cartservice-config\ndata:",
                "  name: cartservice-config\nimmutable: true\ndata:",
            )
        },
        tmp_path,
    )
    plan = apply_mod.validate_patch(repo, patch)
    assert any("immutable" in r for r in plan.refusals)


def _container_limits_patch(**limits_) -> dict:
    return {
        "spec": {
            "template": {
                "spec": {"containers": [{"name": "server", "resources": {"limits": limits_}}]}
            }
        }
    }


def test_retry_after_a_crash_between_revert_and_restore_keeps_later_changes(repo):
    # #6: undo committed the revert, then died before restoring the cluster. Meanwhile a
    # later fix changed another field of the same object. The retry must restore only what
    # the original fix touched (cpu), not the whole object from the prefix (memory).
    from verify.state import capture

    live = synced_cluster(repo)
    env = env_for(repo, live)
    prefix = {"objects": capture(env.kube, [CART]), "metrics": None}
    bad = fix_commit(repo, INCIDENT)  # cpu 200m -> 300m
    live.patch(CART, _container_limits_patch(cpu="300m"), "patcher")
    gitops.revert(repo, bad, INCIDENT)  # ...and the process dies here
    live.patch(CART, _container_limits_patch(memory="512Mi"), "patcher")  # a later change

    result = undo_mod.undo(
        bad,
        INCIDENT,
        prefix=prefix,
        repo=repo,
        env=env,
        applier=live,
        settle_window_s=0,
        settle_timeout_s=0,
    )

    assert result.already_reverted
    assert limits(live) == {"cpu": "200m", "memory": "512Mi"}


# --- Codex round 3 ------------------------------------------------------------------------


def test_a_failure_right_after_the_commit_is_created_leaves_git_as_it_was(
    repo, tmp_path, monkeypatch
):
    # The commit exists, then the process fails before _commit returns (e.g. `git rev-parse`
    # times out): the unverified fix must not stay in Git.
    stub_verify(monkeypatch, True)
    real_commit_files = gitops.commit_files

    def commit_then_fail(*a, **k):
        real_commit_files(*a, **k)
        raise gitops.GitError("rev-parse timed out")

    monkeypatch.setattr(gitops, "commit_files", commit_then_fail)
    live = synced_cluster(repo)
    before = gitops.head(repo)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome == "apply_failed" and not result.applied
    assert sh(repo, "diff", before, "HEAD", "--", "platform").strip() == ""
    assert live.calls == [] and gitops.is_clean(repo)
    validate_against(json.loads(Path(result.path).read_text()), apply_mod.APPLY_SCHEMA)


def test_undo_errors_of_any_kind_end_as_revert_failed_not_a_crash(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, False)
    live = synced_cluster(repo)
    real_patch = live.patch
    calls = {"n": 0}

    def flaky(key, patch, identity):
        calls["n"] += 1
        if calls["n"] > 1:  # the forward apply works; the undo write times out
            raise subprocess.TimeoutExpired(["kubectl", "patch"], 60)
        return real_patch(key, patch, identity)

    monkeypatch.setattr(live, "patch", flaky)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome == "revert_failed"
    doc = json.loads(Path(result.path).read_text())
    validate_against(doc, apply_mod.APPLY_SCHEMA)
    assert doc["undo"] is not None and doc["back_to_prefix_state"] is False


def test_revert_aborts_on_any_interruption(repo, monkeypatch):
    sha = fix_commit(repo, INCIDENT)
    real_git = gitops.git

    def interrupted(repo_, *args, **kw):
        if args and args[0] == "commit":
            raise KeyboardInterrupt
        return real_git(repo_, *args, **kw)

    monkeypatch.setattr(gitops, "git", interrupted)
    with pytest.raises(KeyboardInterrupt):
        gitops.revert(repo, sha, INCIDENT)
    monkeypatch.setattr(gitops, "git", real_git)
    assert gitops.head(repo) == sha and gitops.is_clean(repo)
    assert not (repo / ".git" / "REVERT_HEAD").exists()


def test_kubectl_timeouts_become_redacted_kube_errors(monkeypatch):
    from verify import kube as kube_mod

    def slow(*a, **k):
        raise subprocess.TimeoutExpired(a[0], 60)

    monkeypatch.setattr(kube_mod.subprocess, "run", slow)
    with pytest.raises(kube_mod.KubeError) as exc:
        kube_mod.Kube().run(["patch", "configmap", "x", "-p", '{"data":{"K":"s3cret"}}'])
    assert "s3cret" not in str(exc.value) and "timed out" in str(exc.value)


# --- independent review of the round-3 fixes ---------------------------------------------


def test_a_commit_that_cannot_be_reverted_is_reported_as_revert_failed(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    real_commit_files = gitops.commit_files

    def commit_then_fail(*a, **k):
        real_commit_files(*a, **k)
        raise gitops.GitError("rev-parse timed out")

    def revert_fails(*a, **k):
        raise gitops.GitError("pre-commit hook refused")

    monkeypatch.setattr(gitops, "commit_files", commit_then_fail)
    monkeypatch.setattr(gitops, "revert", revert_fails)
    live = synced_cluster(repo)
    before = gitops.head(repo)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome == "revert_failed"
    assert result.commit == gitops.head(repo) != before  # the surviving commit is named
    assert live.calls == []
    validate_against(json.loads(Path(result.path).read_text()), apply_mod.APPLY_SCHEMA)


def test_failures_before_the_commit_still_write_apply_json(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)

    def cluster_down(*a, **k):
        raise apply_mod.KubeError(["get", "deployment"], -1, "timed out after 60s")

    monkeypatch.setattr(apply_mod, "capture", cluster_down)
    live = synced_cluster(repo)
    head = gitops.head(repo)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), live)
    assert result.outcome == "apply_failed" and not result.applied
    assert gitops.head(repo) == head and live.calls == []
    assert Path(result.path).exists()


def test_ctrl_c_after_the_commit_writes_apply_json_then_reraises(repo, tmp_path, monkeypatch):
    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "run", interrupted)
    live = synced_cluster(repo)
    patch = make_patch(repo, RAISE_MEMORY, tmp_path)
    with pytest.raises(KeyboardInterrupt):
        go(repo, patch, live)
    doc = json.loads((Path(os.environ["VERDICT_RUNS_DIR"]) / INCIDENT / "apply.json").read_text())
    assert doc["reverted"] is True and doc["outcome"] == "apply_failed"
    assert limits(live)["memory"] == "64Mi"


# --- adopting a live-only object (approved by Anish, Dec 2) -------------------------------
# A drift fault can create an object that exists live but not in Git (the netpol cascade).
# The only GitOps fix is to commit the corrected object, i.e. adopt it into Git. That is
# allowed only narrowly: one object of an allowed kind in boutique, in one new file, plus
# one kustomization resources line; it must already exist live; it passes the field
# policy against the live object; and it is applied as a patch, never a create.

NETPOL = ("NetworkPolicy", "boutique", "productcatalogservice")
NP_FILE = "platform/manifests/boutique/productcatalogservice-netpol.yaml"
KUST = "platform/manifests/boutique/kustomization.yaml"


def _netpol(callers: list[str], port: int = 3550, **spec_extra) -> dict:
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "productcatalogservice", "namespace": "boutique"},
        "spec": {
            "podSelector": {"matchLabels": {"app": "productcatalogservice"}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [{"podSelector": {"matchLabels": {"app": c}}} for c in callers],
                    "ports": [{"protocol": "TCP", "port": port}],
                }
            ],
            **spec_extra,
        },
    }


def _adoption_patch(repo, tmp_path, doc: dict, kust_line: str | None = None) -> Path:
    import yaml as _yaml

    line = kust_line if kust_line is not None else "  - productcatalogservice-netpol.yaml\n"
    return make_patch(
        repo,
        {
            NP_FILE: ("", _yaml.safe_dump(doc, sort_keys=False)),
            KUST: ("  - secret.yaml\n", "  - secret.yaml\n" + line),
        },
        tmp_path,
    )


def _cluster_with_live_netpol(repo) -> LiveCluster:
    live = synced_cluster(repo)
    live.objects[NETPOL] = _netpol(["frontend"])  # the drift fault: checkout & recs left out
    return live


def test_adopting_a_live_only_netpol_patches_it_and_commits_it(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    live = _cluster_with_live_netpol(repo)
    fixed = _netpol(["frontend", "checkoutservice", "recommendationservice"])
    result = go(repo, _adoption_patch(repo, tmp_path, fixed), live)
    assert result.outcome == "verified", (result.refusals, result.apply_errors)
    assert result.adopted_objects == ("NetworkPolicy/boutique/productcatalogservice",)
    assert {(c[0], c[1], c[2]) for c in live.calls} == {("patch", "patcher", NETPOL)}
    callers = [
        p["podSelector"]["matchLabels"]["app"]
        for p in live.objects[NETPOL]["spec"]["ingress"][0]["from"]
    ]
    assert callers == ["frontend", "checkoutservice", "recommendationservice"]
    assert sorted(gitops.files_changed(repo, result.commit)) == sorted([KUST, NP_FILE])


def test_adoption_is_refused_when_the_object_does_not_exist_live(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, True)
    live = synced_cluster(repo)  # no live netpol: this would be a create
    head = gitops.head(repo)
    result = go(repo, _adoption_patch(repo, tmp_path, _netpol(["frontend"])), live)
    assert result.outcome == "rejected"
    assert any("would create" in r for r in result.refusals)
    assert gitops.head(repo) == head and live.calls == []


@pytest.mark.parametrize(
    "doc_change",
    [
        {"podSelector": {"matchLabels": {"app": "frontend"}}},  # re-targets the policy
        {"egress": [{}]},  # adds allow-all egress
        {"ingress": [{}]},  # allow-all ingress
    ],
)
def test_adoption_must_pass_the_field_policy_against_the_live_object(
    repo, tmp_path, monkeypatch, doc_change
):
    stub_verify(monkeypatch, True)
    live = _cluster_with_live_netpol(repo)
    doc = _netpol(["frontend", "checkoutservice"])
    doc["spec"] = {**doc["spec"], **doc_change}
    result = go(repo, _adoption_patch(repo, tmp_path, doc), live)
    assert result.outcome == "rejected" and live.calls == []


def test_adoption_refuses_any_other_kustomization_change(repo, tmp_path):
    patch = _adoption_patch(
        repo,
        tmp_path,
        _netpol(["frontend"]),
        kust_line="  - productcatalogservice-netpol.yaml\n  - extra.yaml\n",
    )
    plan = apply_mod.validate_patch(repo, patch)
    assert plan.refusals


def test_adoption_refuses_a_kind_outside_the_allowed_four(repo, tmp_path):
    role = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "Role",
        "metadata": {"name": "productcatalogservice", "namespace": "boutique"},
        "rules": [],
    }
    plan = apply_mod.validate_patch(repo, _adoption_patch(repo, tmp_path, role))
    assert any("would create" in r for r in plan.refusals)


def test_a_bad_adopted_fix_is_reverted_and_the_live_object_restored(repo, tmp_path, monkeypatch):
    stub_verify(monkeypatch, False)
    live = _cluster_with_live_netpol(repo)
    before = copy.deepcopy(live.objects[NETPOL])
    result = go(
        repo, _adoption_patch(repo, tmp_path, _netpol(["frontend", "checkoutservice"])), live
    )
    assert result.outcome == "reverted" and result.back_to_prefix_state is True
    assert normalized(live.objects[NETPOL]) == normalized(before)
    assert not (repo / NP_FILE).exists()  # the revert took the file back out of Git


# --- ADD-06 Codex review: the signing key is checked before anything changes ----------


@pytest.fixture
def no_signing_key(monkeypatch, tmp_path):
    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(tmp_path / "absent.key"))


def test_apply_without_signing_key_changes_nothing(repo, tmp_path, monkeypatch, no_signing_key):
    from verdict_common.signing import SigningKeyError

    stub_verify(monkeypatch, True)
    live = synced_cluster(repo)
    head = gitops.head(repo)
    patch = make_patch(repo, RAISE_MEMORY, tmp_path)
    with pytest.raises(SigningKeyError, match="make keys"):
        go(repo, patch, live)
    assert gitops.head(repo) == head and live.calls == []


def test_undo_without_signing_key_changes_nothing(repo, no_signing_key):
    from verdict_common.signing import SigningKeyError

    sha = fix_commit(repo, INCIDENT)
    live = synced_cluster(repo)
    head = gitops.head(repo)
    kw = dict(
        repo=repo, env=env_for(repo, live), applier=live, settle_window_s=0, settle_timeout_s=0
    )
    with pytest.raises(SigningKeyError, match="make keys"):
        undo_mod.undo(sha, INCIDENT, **kw)
    assert gitops.head(repo) == head and live.calls == []


def test_resync_without_signing_key_changes_nothing(repo, no_signing_key):
    from verdict_common.signing import SigningKeyError

    live = synced_cluster(repo)
    with pytest.raises(SigningKeyError, match="make keys"):
        undo_mod.resync(INCIDENT, repo=repo, env=env_for(repo, live), applier=live)
    assert live.calls == []


def test_key_removed_during_verify_still_signs_the_receipt(repo, tmp_path, monkeypatch):
    """Codex round 2: the key is checked before the commit; if it disappears during the
    verify window, the receipt is still signed with the key loaded at the start."""
    from verdict_common.signing import generate_key, verify_sig

    key = generate_key(tmp_path / "keys" / "verify.key")
    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(key))
    real = stub_verify(monkeypatch, True)
    fake_run = runner.run

    def run_and_lose_key(*a, **kw):
        key.unlink()
        return fake_run(*a, **kw)

    monkeypatch.setattr(runner, "run", run_and_lose_key)
    result = go(repo, make_patch(repo, RAISE_MEMORY, tmp_path), synced_cluster(repo))
    assert result.outcome == "verified" and real
    doc = json.loads(Path(result.path).read_text())
    assert verify_sig(doc)

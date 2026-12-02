"""Playbook x {matching fault, near miss, benign noise}: right fix, or step down to Tier 1."""

import copy
import json
import subprocess

import pytest
from test_run_oom import CONFIG, FakeHttp
from tier0_builders import (
    INC,
    RUN,
    alert,
    class_fact,
    commit,
    container,
    event,
    evidence,
    incident,
    log_fact,
    pod,
)

from agent.route import route
from agent.runlog import RunLogger
from agent.tier0.live import LiveReader
from agent.tier0.manifests import find_doc
from agent.tier0.prom import PromClient
from conftest import git
from conftest import run_at_head as run

ENV_BLOCK = """        - name: PAYMENT_SERVICE_ADDR
          valueFrom:
            configMapKeyRef:
              name: checkoutservice-config
              key: PAYMENT_SERVICE_ADDR
"""
CHK = "platform/manifests/boutique/checkoutservice.yaml"
CART = "platform/manifests/boutique/cartservice.yaml"


def changed(diff):
    return [ln for ln in diff.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]


def live_objects(repo, overrides=None):
    """Live = HEAD objects (only verdict-sync owns fields), keyed by (kind, name)."""
    objs = {}

    def get(kind, name):
        if (kind, name) not in objs:
            doc = find_doc(repo, kind, name)
            obj = copy.deepcopy(doc.obj)
            obj.setdefault("metadata", {})["managedFields"] = [
                {
                    "manager": "verdict-sync",
                    "operation": "Apply",
                    "time": "2026-12-02T09:00:00Z",
                    "fieldsV1": {},
                }
            ]
            if kind == "Deployment":
                obj["status"] = {"readyReplicas": 1}
            for fn in (overrides or {}).get((kind, name), []):
                fn(obj)
            objs[(kind, name)] = obj
        return objs[(kind, name)]

    def runner(args):
        if args[:2] == ["config", "current-context"]:
            return "verdict-reader\n"
        kind = {"deployment": "Deployment", "service": "Service"}[args[1]]
        return json.dumps(get(kind, args[2]))

    return runner


def go(repo, inc, ev, tmp_path, *, sie_on=True, overrides=None):
    log = RunLogger(tmp_path / "runlog.jsonl", run_id=RUN, incident_id=INC)
    d = route(inc, ev, config=CONFIG, sie_on=sie_on, run_log=log)
    if d.tier != "0":
        return d, None
    res = run(
        d,
        inc,
        ev,
        config=CONFIG,
        run_log=log,
        repo_root=repo,
        prom=PromClient(log, "http://p.invalid", http=FakeHttp({})),
        live=LiveReader(log, runner=live_objects(repo, overrides)),
    )
    return d, res


# --- missing env var -----------------------------------------------------------------------


def env_incident(sha, var="PAYMENT_SERVICE_ADDR"):
    p = pod(
        "checkoutservice",
        container(
            restarts=3, ready=False, waiting="CrashLoopBackOff", last_reason="Error", exit_code=2
        ),
    )
    inc = incident(
        pods=[p],
        alerts=[alert("PodCrashLooping", "checkoutservice"), alert("HighErrorRate", "frontend")],
        commits=[commit(sha, [CHK])],
    )
    ev = evidence(
        log_fact(p["name"], f'panic: environment variable "{var}" not set'),
        class_fact("checkoutservice", "missing_env_var", 0.93),
    )
    return inc, ev


def test_env_removed_by_commit_is_restored(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    sha = mk("chore: tidy env", {"checkoutservice.yaml": lambda t: t.replace(ENV_BLOCK, "", 1)})
    d, res = go(repo, *env_incident(sha), tmp_path)
    assert d.rule == "env_restore" and res.status == "proposal", res and res.step_down_reason
    assert changed(res.proposal.diff) == ["+" + ln for ln in ENV_BLOCK.rstrip("\n").split("\n")]
    assert res.proposal.verify_contract == "crashloop_env"
    (repo / "fix.patch").write_text(res.proposal.diff)
    subprocess.run(["git", "-C", str(repo), "apply", "--check", "fix.patch"], check=True)


def test_env_renamed_by_commit_is_restored(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    sha = mk(
        "chore: rename",
        {
            "checkoutservice.yaml": lambda t: t.replace(
                "        - name: PAYMENT_SERVICE_ADDR", "        - name: PAYMENT_ADDR", 1
            )
        },
    )
    _, res = go(repo, *env_incident(sha), tmp_path)
    assert changed(res.proposal.diff) == [
        "-        - name: PAYMENT_ADDR",
        "+        - name: PAYMENT_SERVICE_ADDR",
    ]


def test_env_commit_that_also_changed_resources_steps_down(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    sha = mk("chore: tidy", {"checkoutservice.yaml": lambda t: t.replace(ENV_BLOCK, "", 1)})
    mk(
        "chore: later cpu",
        {"checkoutservice.yaml": lambda t: t.replace("cpu: 200m", "cpu: 250m", 1)},
    )
    _, res = go(repo, *env_incident(sha), tmp_path)
    assert res.status == "step_down" and "restore_not_confined" in res.step_down_reason


def test_env_var_nobody_ever_had_steps_down(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    sha = mk("chore: tidy", {"checkoutservice.yaml": lambda t: t.replace(ENV_BLOCK, "", 1)})
    _, res = go(repo, *env_incident(sha, var="SOMETHING_ELSE_ADDR"), tmp_path)
    assert res.status == "step_down" and "env_source_missing" in res.step_down_reason


def test_env_var_present_live_steps_down(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    sha = mk("chore: tidy", {"checkoutservice.yaml": lambda t: t.replace(ENV_BLOCK, "", 1)})

    def add_var(obj):
        c = obj["spec"]["template"]["spec"]["containers"][0]
        c.setdefault("env", []).append({"name": "PAYMENT_SERVICE_ADDR", "value": "x:1"})

    _, res = go(
        repo, *env_incident(sha), tmp_path, overrides={("Deployment", "checkoutservice"): [add_var]}
    )
    assert res.step_down_reason in (
        "diagnose_failed:env_var_present_live",
        "live_differs_from_git:env",
    )


# --- probe ---------------------------------------------------------------------------------


def probe_case(manifest_repo, edit):
    repo, mk = manifest_repo
    sha = mk("chore: probe", {"checkoutservice.yaml": edit})
    p = pod("checkoutservice", container(ready=False))
    inc = incident(
        pods=[p],
        alerts=[alert("PodNotReady", "checkoutservice")],
        events=[event("Unhealthy", p["name"], count=9, message="Readiness probe failed")],
        commits=[commit(sha, [CHK])],
    )
    return repo, inc, evidence(class_fact("checkoutservice", "probe_misconfigured", 0.9))


def test_probe_port_changed_by_commit_is_restored(manifest_repo, tmp_path):
    repo, inc, ev = probe_case(
        manifest_repo,
        lambda t: t.replace(
            "        readinessProbe:\n          grpc:\n            port: 5050",
            "        readinessProbe:\n          grpc:\n            port: 5051",
            1,
        ),
    )
    d, res = go(repo, inc, ev, tmp_path)
    assert d.rule == "probe_restore" and res.status == "proposal"
    assert changed(res.proposal.diff) == ["-            port: 5051", "+            port: 5050"]


def test_probe_failures_without_a_probe_commit_step_down(manifest_repo, tmp_path):
    repo, inc, ev = probe_case(manifest_repo, lambda t: t.replace("cpu: 200m", "cpu: 210m", 1))
    _, res = go(repo, inc, ev, tmp_path)
    assert res.status == "step_down" and "no window commit changed probes" in res.step_down_reason


# --- service selector ----------------------------------------------------------------------

CART_SVC_SEL = "  selector:\n    app: cartservice\n  ports:"


def selector_case(manifest_repo, edit, files=(CART,)):
    repo, mk = manifest_repo
    sha = mk("chore: selector", {"cartservice.yaml": edit})
    inc = incident(
        pods=[pod("cartservice", container())],
        alerts=[alert("ServiceNoEndpoints", "cartservice"), alert("HighErrorRate", "frontend")],
        commits=[commit(sha, list(files))],
    )
    return (
        repo,
        inc,
        evidence(class_fact("cartservice", "service_selector_mismatch", 0.9, kind="Service")),
    )


def test_selector_narrowed_by_commit_is_restored(manifest_repo, tmp_path):
    repo, inc, ev = selector_case(
        manifest_repo, lambda t: t.replace(CART_SVC_SEL, "  selector:\n    app: cart\n  ports:", 1)
    )
    d, res = go(repo, inc, ev, tmp_path)
    assert d.rule == "selector_restore" and res.status == "proposal", res.step_down_reason
    assert changed(res.proposal.diff) == ["-    app: cart", "+    app: cartservice"]
    assert res.proposal.target == {
        "kind": "Service",
        "name": "cartservice",
        "namespace": "boutique",
    }


def test_selector_that_matches_the_pods_live_steps_down(manifest_repo, tmp_path):
    repo, inc, ev = selector_case(
        manifest_repo, lambda t: t.replace(CART_SVC_SEL, "  selector:\n    app: cart\n  ports:", 1)
    )

    def fix_live(obj):
        obj["spec"]["selector"] = {"app": "cartservice"}

    _, res = go(repo, inc, ev, tmp_path, overrides={("Service", "cartservice"): [fix_live]})
    assert res.step_down_reason in (
        "diagnose_failed:selector_matches_ready_pods",
        "live_differs_from_git:selector",
    )


# --- bad image tag -------------------------------------------------------------------------

CART_IMG = "cartservice:v0.10.7"
NOT_FOUND = (
    'Failed to pull image "x:v0.10.77": rpc error: code = NotFound desc = failed to '
    "resolve reference: not found"
)


def image_case(manifest_repo, edit):
    repo, mk = manifest_repo
    sha = mk("chore: bump", {"cartservice.yaml": edit})
    inc = incident(
        pods=[pod("cartservice", container(ready=False, waiting="ImagePullBackOff"))],
        alerts=[alert("ImagePullFailing", "cartservice")],
        events=[event("Failed", "cartservice-6b7d9c8f5-x2k4q", message=NOT_FOUND)],
        commits=[commit(sha, [CART])],
    )
    return repo, inc, evidence(class_fact("cartservice", "bad_image_tag", 0.9)), sha


def test_image_tag_commit_is_reverted_not_patched(manifest_repo, tmp_path):
    repo, inc, ev, sha = image_case(
        manifest_repo, lambda t: t.replace(CART_IMG, "cartservice:v0.10.77", 1)
    )
    d, res = go(repo, inc, ev, tmp_path)
    assert d.rule == "image_revert" and res.status == "proposal", res.step_down_reason
    p = res.proposal
    assert (p.action, p.diff, p.revert_sha) == ("revert", "", sha)
    assert p.verify_contract == "stuck_rollout"


def test_image_commit_that_changed_more_is_not_reverted(manifest_repo, tmp_path):
    repo, inc, ev, _ = image_case(
        manifest_repo,
        lambda t: t.replace(CART_IMG, "cartservice:v0.10.77", 1).replace(
            "cpu: 200m", "cpu: 300m", 1
        ),
    )
    _, res = go(repo, inc, ev, tmp_path)
    assert res.status == "step_down" and "revert_not_confined" in res.step_down_reason


def test_image_drift_is_never_resynced(manifest_repo, tmp_path):
    repo, inc, ev, _ = image_case(manifest_repo, lambda t: t.replace("cpu: 200m", "cpu: 201m", 1))

    def drift(obj):
        c = obj["spec"]["template"]["spec"]["containers"][0]
        c["image"] = c["image"].replace("v0.10.7", "v0.10.7-rc1")
        obj["metadata"]["managedFields"].append(
            {
                "manager": "kubectl-patch",
                "operation": "Update",
                "time": "2026-12-02T10:02:00Z",
                "fieldsV1": {
                    "f:spec": {
                        "f:template": {
                            "f:spec": {"f:containers": {'k:{"name":"server"}': {"f:image": {}}}}
                        }
                    }
                },
            }
        )

    _, res = go(repo, inc, ev, tmp_path, overrides={("Deployment", "cartservice"): [drift]})
    assert res.step_down_reason == "image_drift_needs_admin"


# --- benign noise --------------------------------------------------------------------------


def test_benign_noise_fires_nothing_and_changes_nothing(manifest_repo, tmp_path):
    repo, _ = manifest_repo
    before = git(repo, "rev-parse", "HEAD")
    inc = incident(
        pods=[pod("adservice", container())], alerts=[alert("HighLatencyP95", "adservice")]
    )
    d, res = go(repo, inc, evidence(class_fact("adservice", "benign_noise", 0.9)), tmp_path)
    assert d.tier == "1" and res is None
    assert git(repo, "rev-parse", "HEAD") == before
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("sie_on", [True, False])
def test_two_fault_commit_changing_cart_image_and_catalog_env_goes_to_tier1(
    manifest_repo, tmp_path, sie_on
):
    repo, mk = manifest_repo
    inc = incident(
        pods=[
            pod("cartservice", container(ready=False, waiting="ImagePullBackOff")),
            pod(
                "productcatalogservice",
                container(restarts=3, ready=False, waiting="CrashLoopBackOff"),
            ),
        ],
        alerts=[
            alert("ImagePullFailing", "cartservice"),
            alert("PodCrashLooping", "productcatalogservice"),
        ],
        events=[event("Failed", "cartservice-6b7d9c8f5-x2k4q", message=NOT_FOUND)],
    )
    d, res = go(
        repo,
        inc,
        evidence(class_fact("cartservice", "bad_image_tag", 0.99)),
        tmp_path,
        sie_on=sie_on,
    )
    assert d.tier == "1" and "multiple_candidates" in d.reasons


def test_env_commit_that_also_changed_another_var_steps_down(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    sha = mk(
        "chore: tidy env",
        {
            "checkoutservice.yaml": lambda t: t.replace(ENV_BLOCK, "", 1).replace(
                "key: EMAIL_SERVICE_ADDR", "key: EMAIL_ADDR", 1
            )
        },
    )
    _, res = go(repo, *env_incident(sha), tmp_path)
    assert res.status == "step_down" and "env_not_confined" in res.step_down_reason


def test_unexpected_error_steps_down_instead_of_crashing(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    sha = mk("chore: tidy env", {"checkoutservice.yaml": lambda t: t.replace(ENV_BLOCK, "", 1)})
    inc, ev = env_incident(sha)
    del inc["recent_commits"][0]["sha"]  # malformed incident: a commit without a sha
    _, res = go(repo, inc, ev, tmp_path)
    assert res.status == "step_down" and res.step_down_reason.startswith("internal_error:")


# --- regression tests from the adversarial review (Dec 1) ----------------------------------


def test_A_trace_symptom_alone_never_picks_a_target(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    sha = mk(
        "chore: probe period",
        {
            "checkoutservice.yaml": lambda t: t.replace(
                "        readinessProbe:\n          grpc:",
                "        readinessProbe:\n          periodSeconds: 5\n          grpc:",
                1,
            )
        },
    )
    p = pod("checkoutservice", container())
    inc = incident(
        pods=[p],
        alerts=[alert("HighErrorRate", "frontend")],
        events=[event("Unhealthy", p["name"], count=3)],
        commits=[commit(sha, [CHK])],
    )
    for sie_on in (True, False):
        d, res = go(
            repo,
            inc,
            evidence(class_fact("checkoutservice", "probe_misconfigured", 0.9)),
            tmp_path,
            sie_on=sie_on,
        )
        assert d.tier == "1" and res is None


def test_A2_plain_crash_loop_with_readiness_failures_is_not_a_probe_fault(manifest_repo, tmp_path):
    repo, inc, ev = probe_case(
        manifest_repo,
        lambda t: t.replace(
            "        livenessProbe:", "        livenessProbe:\n          periodSeconds: 20", 1
        ),
    )
    crash = pod(
        "checkoutservice",
        container(
            restarts=4, ready=False, waiting="CrashLoopBackOff", last_reason="Error", exit_code=1
        ),
    )
    inc = {
        **inc,
        "pods": [crash],
        "alerts": [alert("PodCrashLooping", "checkoutservice")],
        "events": [
            event(
                "Unhealthy",
                crash["name"],
                count=4,
                message="Readiness probe failed: connection refused",
            )
        ],
    }
    d, _ = go(repo, inc, ev, tmp_path, sie_on=False)
    assert d.tier == "1" and d.rule != "probe_restore"


def test_A2_liveness_kills_in_a_crash_loop_are_a_probe_fault(manifest_repo, tmp_path):
    repo, inc, ev = probe_case(
        manifest_repo,
        lambda t: t.replace(
            "        livenessProbe:", "        livenessProbe:\n          timeoutSeconds: 1", 1
        ),
    )
    crash = pod(
        "checkoutservice",
        container(
            restarts=4, ready=False, waiting="CrashLoopBackOff", last_reason="Error", exit_code=137
        ),
    )
    inc = {
        **inc,
        "pods": [crash],
        "alerts": [alert("PodCrashLooping", "checkoutservice")],
        "events": [
            event("Unhealthy", crash["name"], count=6, message="Liveness probe failed: timeout")
        ],
    }
    d, res = go(repo, inc, ev, tmp_path, sie_on=False)
    assert d.rule == "probe_restore" and res.status == "proposal"


def test_C_two_commits_changing_the_probe_step_down(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    first = mk(
        "p1",
        {
            "checkoutservice.yaml": lambda t: t.replace(
                "        readinessProbe:\n          grpc:\n            port: 5050",
                "        readinessProbe:\n          grpc:\n            port: 5051",
                1,
            )
        },
    )
    second = mk(
        "p2",
        {
            "checkoutservice.yaml": lambda t: t.replace(
                "        livenessProbe:", "        livenessProbe:\n          periodSeconds: 20", 1
            )
        },
    )
    _, inc, ev = probe_case(manifest_repo, lambda t: t + "\n")
    inc = {
        **inc,
        "recent_commits": [commit(first, [CHK]), commit(second, [CHK], ts="2026-12-02T10:04:00Z")],
    }
    _, res = go(repo, inc, ev, tmp_path)
    assert res.status == "step_down" and "multiple_field_changes" in res.step_down_reason


def test_D_registry_outage_is_not_a_bad_tag(manifest_repo, tmp_path):
    repo, inc, ev, _ = image_case(
        manifest_repo, lambda t: t.replace(CART_IMG, "cartservice:v0.10.8", 1)
    )
    inc["events"] = [
        event(
            "Failed",
            inc["pods"][0]["name"],
            message="Failed to pull image: dial tcp 1.2.3.4:443: i/o timeout",
        )
    ]
    d, res = go(repo, inc, ev, tmp_path)
    assert d.tier == "1" and res is None


def test_E_revert_checks_the_commit_files_in_git_not_the_incident(manifest_repo, tmp_path):
    repo, mk = manifest_repo

    def both(text):
        return text

    target = repo / "platform" / "manifests" / "boutique"
    (target / "cartservice.yaml").write_text(
        (target / "cartservice.yaml").read_text().replace(CART_IMG, "cartservice:v0.10.77", 1)
    )
    (target / "checkoutservice.yaml").write_text(
        (target / "checkoutservice.yaml").read_text().replace("cpu: 200m", "cpu: 300m", 1)
    )
    git(repo, "commit", "-qam", "two files")
    sha = git(repo, "rev-parse", "HEAD")
    p = pod("cartservice", container(ready=False, waiting="ImagePullBackOff"))
    inc = incident(
        pods=[p],
        alerts=[alert("ImagePullFailing", "cartservice")],
        events=[event("Failed", p["name"], message=NOT_FOUND)],
        commits=[commit(sha, [CART])],
    )  # the incident lies about the files
    _, res = go(repo, inc, evidence(class_fact("cartservice", "bad_image_tag", 0.9)), tmp_path)
    assert res.status == "step_down" and "revert_not_confined" in res.step_down_reason


def test_commit_after_the_alert_is_never_undone(manifest_repo, tmp_path):
    # An operator's probe fix landing after the alert must not be mistaken for the break.
    repo, inc, ev = probe_case(
        manifest_repo,
        lambda t: t.replace(
            "        readinessProbe:\n          grpc:\n            port: 5050",
            "        readinessProbe:\n          grpc:\n            port: 5051",
            1,
        ),
    )
    inc["recent_commits"][0]["ts"] = "2026-12-02T10:09:00Z"  # first alert is 10:06
    _, res = go(repo, inc, ev, tmp_path)
    assert res.status == "step_down" and "field_changed_after_alert" in res.step_down_reason


def test_probe_commit_touching_a_probe_that_is_not_failing_steps_down(manifest_repo, tmp_path):
    repo, inc, ev = probe_case(
        manifest_repo,
        lambda t: t.replace(
            "        livenessProbe:", "        livenessProbe:\n          periodSeconds: 20", 1
        ),
    )
    # Events say readiness fails; the commit only changed liveness.
    _, res = go(repo, inc, ev, tmp_path)
    assert res.status == "step_down" and "probe_not_confined" in res.step_down_reason


def test_commit_not_in_the_clusters_history_is_ignored(manifest_repo, tmp_path):
    repo, mk = manifest_repo
    base = git(repo, "rev-parse", "HEAD")
    side = mk(
        "side branch probe edit",
        {
            "checkoutservice.yaml": lambda t: t.replace(
                "            port: 5050", "            port: 5051", 1
            )
        },
    )
    git(repo, "reset", "-q", "--hard", base)  # cluster runs base; `side` isn't an ancestor
    _, inc, ev = probe_case(manifest_repo, lambda t: t.replace("cpu: 200m", "cpu: 201m", 1))
    inc = {**inc, "recent_commits": [commit(side, [CHK])]}
    _, res = go(repo, inc, ev, tmp_path)
    assert res.status == "step_down" and "no window commit changed probes" in res.step_down_reason

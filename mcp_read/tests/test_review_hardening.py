"""Fixes from the Codex review of PR #12 (round 1), one test per finding."""

import pytest

from mcp_read.gitread import GitReader, PathDenied, normalize_path

# -- Git path guards -----------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["platform/manifests/..%2f..%2ffaults", "%2e%2e%2ffaults%2f"])
def test_percent_encoding_is_refused(path):
    with pytest.raises(PathDenied):
        normalize_path(path)


@pytest.mark.parametrize("path", ["Platform/manifests", "PLATFORM/manifests/boutique"])
def test_allowlist_is_case_sensitive(git_repo, path):
    with pytest.raises(PathDenied):
        GitReader(git_repo.path).check_path(path)


@pytest.mark.parametrize("path", ["Faults/x", "FAULTS/ground_truth"])
def test_denylist_stays_case_insensitive(git_repo, path):
    with pytest.raises(PathDenied):
        GitReader(git_repo.path).check_path(path)


@pytest.mark.parametrize(
    "name",
    [
        "platform/audit/naïve.log",
        "platform/audit/tab\there.log",
        "platform/audit/new\nline.log",
        'platform/audit/quote"d.log',
    ],
)
def test_ignored_files_with_awkward_names_stay_hidden(git_repo, name):
    reader = GitReader(git_repo.path)
    assert reader.allowed_files([name, "platform/manifests/kustomization.yaml"]) == [
        "platform/manifests/kustomization.yaml"
    ]


def test_log_and_show_list_odd_file_names_exactly(tmp_path):
    from fakes import _git

    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text("platform/audit/*.log\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ignore rules")
    (repo / "platform/manifests").mkdir(parents=True)
    (repo / "platform/manifests/tab\tname.yaml").write_text("a: 1\n")
    (repo / "platform/manifests/naïve.yaml").write_text("b: 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "odd names")
    reader = GitReader(repo)
    (commit,) = reader.log("platform/manifests")
    assert sorted(commit["files"]) == [
        "platform/manifests/naïve.yaml",
        "platform/manifests/tab\tname.yaml",
    ]
    assert commit["message"] == "odd names"
    out = reader.show(commit["sha"])
    assert "a: 1" in out and "b: 2" in out


# -- self-check: rules review and refresh --------------------------------------------------------

from test_tools import READER_RULES, FakeRunner  # noqa: E402

from mcp_read.selfcheck import UnsafeConfiguration, rule_problems, self_check  # noqa: E402


def test_reader_rules_from_the_live_cluster_pass():
    assert rule_problems(READER_RULES) == []


@pytest.mark.parametrize(
    "row",
    [
        "jobs.batch   []   []   [create]",
        "pods   []   []   [get list watch update]",
        "statefulsets.apps   []   []   [patch]",
        "secrets   []   []   [watch]",
        "*.*   []   []   [get list watch]",
        "*   []   []   [get]",
        "pods/exec   []   []   [get]",
        "pods/portforward   []   []   [get]",
        "services/proxy   []   []   [get]",
        "serviceaccounts/token   []   []   [get]",
        "users   []   []   [impersonate]",
        "roles.rbac.authorization.k8s.io   []   []   [escalate]",
        "deployments.apps   []   []   [*]",
        "     [/logs/*]   []   [post]",
        "something we cannot parse",
    ],
)
def test_rules_review_refuses_anything_beyond_reads(row):
    assert rule_problems(READER_RULES + row + "\n")


def test_rules_review_refuses_garbage_output():
    assert rule_problems("error: the server doesn't have a resource type\n")


def test_self_check_uses_rules_review_in_every_visible_namespace(tmp_path):
    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")
    runner = FakeRunner(rules=READER_RULES + "jobs.batch   []   []   [create]\n")
    with pytest.raises(UnsafeConfiguration, match="jobs.batch"):
        self_check(cfg, runner)
    listed = sorted(c[-1] for c in runner.cmds if "--list" in c)
    assert listed == ["boutique", "default", "kube-system"]


def test_refreshed_kubeconfig_is_verified_before_use(tmp_path, monkeypatch):
    import os

    from mcp_read import kube

    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")
    verified = []

    def verify(path):
        verified.append(path)
        if len(verified) > 1:
            raise UnsafeConfiguration("can patch deployments.apps in namespace boutique")

    monkeypatch.setattr(
        kube, "reader_from_kubeconfig", lambda p, t: kube.KubeReader("https://k", object())
    )
    reader = kube.RefreshingKubeReader(cfg, verify=verify)
    assert verified == [cfg] and reader.http is not None
    os.utime(cfg, (1, 1))  # make kubeconfigs rewrote the file
    with pytest.raises(UnsafeConfiguration):
        reader.get_json("/api/v1/namespaces/boutique/pods")
    assert reader.http is None  # old credentials dropped, not kept as a fallback
    with pytest.raises(UnsafeConfiguration):
        reader.get_json("/api/v1/namespaces/boutique/pods")


# -- metadata scrubbing (fault-ish keys, secret env values) --------------------------------------

from mcp_read.sanitize import REDACTED, scrub, scrub_group_key  # noqa: E402

TAINTED_DEPLOYMENT = {
    "kind": "Deployment",
    "metadata": {
        "name": "cartservice",
        "labels": {"app": "cartservice", "verdict/fault-id": "oom-cart-a", "family": "oom"},
        "annotations": {"chaos.io/variant": "oom-cart-a", "deployment.kubernetes.io/revision": "3"},
    },
    "spec": {
        "template": {
            "metadata": {"labels": {"app": "cartservice", "injected-by": "faults"}},
            "spec": {
                "containers": [
                    {
                        "name": "server",
                        "env": [
                            {"name": "REDIS_ADDR", "value": "redis-cart:6379"},
                            {"name": "DB_PASSWORD", "value": "hunter2"},
                            {"name": "API_TOKEN", "valueFrom": {"secretKeyRef": {"name": "x"}}},
                        ],
                    }
                ]
            },
        }
    },
}


def test_scrub_drops_fault_keys_and_redacts_secret_env():
    out = scrub(TAINTED_DEPLOYMENT)
    text = repr(out)
    for leak in ("oom-cart-a", "verdict/fault-id", "family", "chaos.io", "injected-by", "hunter2"):
        assert leak not in text
    assert out["metadata"]["labels"] == {"app": "cartservice"}
    assert out["metadata"]["annotations"] == {"deployment.kubernetes.io/revision": "3"}
    env = out["spec"]["template"]["spec"]["containers"][0]["env"]
    assert env[0]["value"] == "redis-cart:6379" and env[1]["value"] == REDACTED
    assert "valueFrom" in env[2]
    assert TAINTED_DEPLOYMENT["metadata"]["labels"]["family"] == "oom"  # input not mutated


def test_scrub_group_key():
    key = '{}:{alertname="PodOOM", namespace="boutique", fault_variant="oom-cart-a"}'
    assert scrub_group_key(key) == (
        '{}:{alertname="PodOOM", namespace="boutique", fault_variant="[redacted]"}'
    )


def test_get_resource_scrubs_metadata(backends, monkeypatch):
    from mcp_read import tools as t

    monkeypatch.setattr(backends.kube, "get_object", lambda *a, **k: TAINTED_DEPLOYMENT)
    out = t.get_resource(backends, "Deployment", "cartservice", "boutique")
    assert "oom-cart-a" not in out and "hunter2" not in out and "app: cartservice" in out


def test_incident_alerts_and_raw_payload_are_scrubbed():
    from incident.grouping import normalize_alert

    alert = normalize_alert(
        {
            "status": "firing",
            "labels": {"alertname": "PodOOM", "variant_id": "oom-cart-a", "severity": "warning"},
            "annotations": {"summary": "OOM", "fault-family": "oom"},
            "startsAt": "2026-11-30T12:00:00Z",
            "fingerprint": "a1b2c3d4e5f60718",
        }
    )
    assert alert["labels"] == {"alertname": "PodOOM", "severity": "warning"}
    assert alert["annotations"] == {"summary": "OOM"}


def test_raw_payload_copy_is_scrubbed(tmp_path):
    import json

    from incident import store

    payload = {
        "groupKey": '{}:{alertname="PodOOM", variant="oom-cart-a"}',
        "commonLabels": {"alertname": "PodOOM", "fault": "oom-cart-a"},
        "alerts": [{"labels": {"alertname": "PodOOM", "family": "oom"}, "annotations": {}}],
    }
    text = store.save_raw(tmp_path, "inc-0123456789ab", payload).read_text()
    assert "oom-cart-a" not in text and '"family"' not in text and "PodOOM" in text
    assert json.loads(text)["commonLabels"] == {"alertname": "PodOOM"}

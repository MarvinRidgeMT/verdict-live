"""Fixes from the Codex review of PR #12 (round 1), one test per finding."""

import subprocess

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

from test_tools import READER_RULES, FakeRunner, call  # noqa: E402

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
    assert listed == ["boutique", "kube-system"]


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
    assert len(verified) == 1 and reader.http is not None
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


# -- bounded reads -------------------------------------------------------------------------------

from fakes import FakeHttp, FakeResponse  # noqa: E402

from mcp_read.httpread import ResponseTooLarge, bounded_get  # noqa: E402


def test_bounded_get_refuses_declared_oversize_without_reading():
    resp = FakeResponse(200, text_body="x" * 10, headers={"Content-Length": "999999999"})
    http = FakeHttp({"/big": resp})
    with pytest.raises(ResponseTooLarge, match="narrow the query"):
        bounded_get(http, "https://k/big", None, 5, max_bytes=4096)
    assert resp.closed


def test_bounded_get_stops_reading_at_the_budget():
    resp = FakeResponse(200, text_body="y" * 100_000)
    with pytest.raises(ResponseTooLarge):
        bounded_get(FakeHttp({"/big": resp}), "https://k/big", None, 5, max_bytes=4096)
    assert resp.closed


def test_clients_read_through_the_budget(backends, monkeypatch):
    from mcp_read import tools as t

    monkeypatch.setenv("VERDICT_READ_MAX_RESPONSE_BYTES", "2048")
    out = call(backends, "list_pods", namespace="boutique")
    assert "error: backend answer exceeds 2048 bytes" in out
    monkeypatch.setenv("VERDICT_READ_MAX_RESPONSE_BYTES", str(8 * 1024 * 1024))
    assert t.list_pods(backends, "boutique").startswith("4 pods")


def test_git_output_is_bounded(git_repo, monkeypatch):
    from mcp_read import gitread

    monkeypatch.setattr(gitread, "GIT_MAX_BYTES", 64)
    with pytest.raises(gitread.GitError, match="narrow"):
        gitread.GitReader(git_repo.path).show(git_repo.shas["initial"])


def test_git_runner_times_out(monkeypatch):
    import os
    import subprocess

    from mcp_read import gitread

    monkeypatch.setattr(gitread, "GIT_TIMEOUT_S", 0.3)
    with pytest.raises(subprocess.TimeoutExpired):
        gitread._run_bounded(["sleep", "5"], dict(os.environ))


# -- run log: no evidence id without a recorded line ---------------------------------------------


def test_tool_result_withheld_when_run_log_cannot_be_written(monkeypatch, isolated_runs):
    from mcp_read import calllog
    from mcp_read.server import EXPECTED_ERRORS

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(calllog, "append_runlog", broken)
    out = calllog.logged_call("list_pods", {}, "h", lambda: "SECRET RESULT", EXPECTED_ERRORS)
    assert out.startswith("error: ") and "run log" in out
    assert "SECRET RESULT" not in out and "evidence_id" not in out


# -- git_diff_live: API-server defaults of strict keys are not drift (seen live) -----------------


def test_default_replicas_is_not_drift_but_a_scale_down_is():
    from mcp_read.tools import _project

    git = {"spec": {"selector": {"matchLabels": {"app": "cart"}}}}
    live = {"spec": {"replicas": 1, "selector": {"matchLabels": {"app": "cart"}}}}
    assert _project(git, live) == git
    scaled = {"spec": {"replicas": 0, "selector": {"matchLabels": {"app": "cart"}}}}
    assert _project(git, scaled)["spec"]["replicas"] == 0


# == independent re-review of the round-1 fixes (N1-N9) =========================================


def test_prometheus_labels_are_scrubbed():
    from mcp_read.prom import _labels

    out = _labels({"__name__": "ALERTS", "alertname": "PodOOM", "fault": "x", "label_variant": "y"})
    assert out == 'ALERTS{alertname="PodOOM"}'


@pytest.mark.parametrize(
    "key",
    [
        "kubectl.kubernetes.io/default-container",
        "storageclass.kubernetes.io/is-default-class",
        "defaultMode",
        "app.kubernetes.io/part-of",
    ],
)
def test_scrub_keeps_ordinary_keys_that_contain_fault_as_a_substring(key):
    from mcp_read.sanitize import scrub_map

    assert scrub_map({key: "v"}) == {key: "v"}


@pytest.mark.parametrize(
    "key", ["fault", "Faults", "verdict/fault-id", "fault_variant", "x.family", "injected-by"]
)
def test_scrub_still_drops_fault_keys(key):
    from mcp_read.sanitize import scrub_map

    assert scrub_map({key: "v"}) == {}


@pytest.mark.parametrize(
    "name",
    [
        "DATABASE_URL",
        "MONGO_URI",
        "SENTRY_DSN",
        "JWT_SECRET",
        "AWS_ACCESS_KEY_ID",
        "SESSION_KEY",
        "AUTH_HEADER",
    ],
)
def test_more_secret_env_names_are_redacted(name):
    from mcp_read.sanitize import REDACTED, scrub

    assert scrub({"name": name, "value": "v"}) == {"name": name, "value": REDACTED}


def test_failed_verify_is_cached_until_the_file_changes(tmp_path, monkeypatch):
    import os

    from mcp_read import kube

    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")
    calls = []

    def verify(path):
        calls.append(path)
        if len(calls) > 1:
            raise UnsafeConfiguration("can patch deployments.apps")

    monkeypatch.setattr(
        kube, "reader_from_kubeconfig", lambda p, t: kube.KubeReader("https://k", object())
    )
    reader = kube.RefreshingKubeReader(cfg, verify=verify)
    os.utime(cfg, (1, 1))  # rewritten with unsafe credentials
    for _ in range(3):
        with pytest.raises(UnsafeConfiguration):
            reader.get_json("/api")
    assert len(calls) == 2  # verified once for the new file, not on every call
    os.utime(cfg, (2, 2))
    with pytest.raises(UnsafeConfiguration):
        reader.get_json("/api")
    assert len(calls) == 3


def test_the_verified_copy_is_the_one_loaded(tmp_path, monkeypatch):
    from mcp_read import kube

    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("safe")
    loaded = []

    def verify(path):
        assert path != cfg  # a private snapshot, not the live file
        cfg.write_text("swapped-after-verify")

    def load(path, timeout):
        loaded.append(path.read_text())
        return kube.KubeReader("https://k", object())

    monkeypatch.setattr(kube, "reader_from_kubeconfig", load)
    kube.RefreshingKubeReader(cfg, verify=verify)
    assert loaded == ["safe"]


def test_git_pathspecs_are_literal(tmp_path):
    from fakes import _git

    repo = tmp_path / "r"
    (repo / "platform/manifests").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text("platform/manifests/xsecret\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ignore")
    (repo / "platform/manifests/x*").write_text("star\n")
    (repo / "platform/manifests/xsecret").write_text("hidden\n")
    _git(repo, "add", "-f", "-A")
    _git(repo, "commit", "-q", "-m", "both")
    sha = _git(repo, "rev-parse", "HEAD")
    out = GitReader(repo).show(sha)
    # glob-like names are dropped by allowed_files, and pathspecs are literal anyway
    assert out is None or "hidden" not in out
    assert "hidden" not in repr(GitReader(repo).log("platform/manifests"))


def test_commit_messages_with_separator_bytes_parse(tmp_path):
    from fakes import _git

    repo = tmp_path / "r"
    (repo / "platform/manifests").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "platform/manifests/a.yaml").write_text("a: 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "odd \x1e record \x1f field bytes")
    (commit,) = GitReader(repo).log("platform/manifests")
    assert "record" in commit["message"] and commit["files"] == ["platform/manifests/a.yaml"]


def test_manifest_objects_with_newline_file_names(tmp_path):
    from fakes import _git

    repo = tmp_path / "r"
    (repo / "platform/manifests").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "platform/manifests/ok.yaml").write_text("kind: ConfigMap\nmetadata: {name: ok}\n")
    (repo / "platform/manifests/new\nline.yaml").write_text(
        "kind: ConfigMap\nmetadata: {name: nl}\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "m")
    names = {o["metadata"]["name"] for o in GitReader(repo).manifest_objects()}
    assert "ok" in names


def test_bounded_get_has_a_total_deadline(monkeypatch):
    import mcp_read.httpread as h

    class Trickle(FakeResponse):
        def iter_content(self, chunk_size):
            while True:
                yield b"x"

    clock = iter(range(0, 10_000, 7))
    monkeypatch.setattr(h.time, "monotonic", lambda: next(clock))
    with pytest.raises(h.ResponseTooLarge, match="too long"):
        bounded_get(FakeHttp({"/t": Trickle(200)}), "https://k/t", None, 5)


@pytest.mark.parametrize("name", ["REDIS_ADDR", "BYPASS_CACHE", "PASSTHRU", "AUTHOR", "PORT"])
def test_ordinary_env_names_are_not_redacted(name):
    from mcp_read.sanitize import scrub

    assert scrub({"name": name, "value": "v"}) == {"name": name, "value": "v"}


# == Codex round 2 ===============================================================================


def test_sensitive_keys_dropped_at_every_level():
    from mcp_read.sanitize import scrub

    payload = {
        "variant_id": "x",
        "alerts": [{"status": "firing", "fault": "y", "labels": {"alertname": "A"}}],
        "nested": {"ground_truth": {"cause": "z"}, "ok": 1},
    }
    assert scrub(payload) == {
        "alerts": [{"status": "firing", "labels": {"alertname": "A"}}],
        "nested": {"ok": 1},
    }


def test_namespace_listing_failure_refuses(tmp_path):
    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")

    class NoNamespaces(FakeRunner):
        def __call__(self, cmd):
            if cmd[3:5] == ["get", "namespaces"]:
                self.cmds.append(cmd)
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="forbidden")
            return super().__call__(cmd)

    with pytest.raises(UnsafeConfiguration, match="cannot list namespaces"):
        self_check(cfg, NoNamespaces())


@pytest.mark.parametrize(
    "exc", [FileNotFoundError("kubectl"), subprocess.TimeoutExpired(["kubectl"], 20)]
)
def test_runner_crashes_become_a_refusal(tmp_path, exc):
    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")

    def runner(cmd):
        raise exc

    with pytest.raises(UnsafeConfiguration, match="kubectl"):
        self_check(cfg, runner)


@pytest.mark.parametrize(
    "promql",
    [
        '{job="x", __name__ # hide\n =~".*"}',
        "up # comment",
        "sum(rate(x[5m])) # [7d]",
    ],
)
def test_promql_comments_are_refused(promql):
    from mcp_read.prom import PromQLRejected, guard_promql

    with pytest.raises(PromQLRejected, match="comment"):
        guard_promql(promql, 30)


def test_hash_inside_a_string_is_not_a_comment():
    from mcp_read.prom import guard_promql

    guard_promql('up{job="a#b"}', 30)


def test_missing_kubeconfig_without_verifier_is_a_kube_error(tmp_path):
    from mcp_read import kube

    with pytest.raises(kube.KubeError, match="not found"):
        kube.RefreshingKubeReader(tmp_path / "missing")

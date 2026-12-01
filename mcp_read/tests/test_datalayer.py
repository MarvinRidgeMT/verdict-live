import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import (
    CART_POD,
    TERMINATION_LOG_TEXT,
    FakeHttp,
    cluster_objects,
    jaeger_v3_routes,
    ok,
)

from mcp_read import kube as k
from mcp_read.gitread import WITHHELD, PathDenied, normalize_path
from mcp_read.jaeger import JaegerClient, span_tree, trace_summary
from mcp_read.prom import MAX_POINTS, PromClient, PromQLRejected, guard_promql
from mcp_read.timeutil import parse_ts

# -- kube ----------------------------------------------------------------------------------------


def test_pod_owner_walks_replicaset_to_deployment():
    objs = cluster_objects()
    owners = k.replicaset_owners(objs["replicasets"])
    cart = next(p for p in objs["pods"] if p["metadata"]["name"] == CART_POD)
    assert k.pod_owner(cart, owners) == {"kind": "Deployment", "name": "cartservice"}


def test_bare_pod_has_no_owner():
    assert k.pod_owner({"metadata": {"name": "x"}}, {}) is None


def test_container_state_keeps_oom_and_drops_termination_message():
    cart = next(p for p in cluster_objects()["pods"] if p["metadata"]["name"] == CART_POD)
    (container,) = k.pod_containers(cart)
    term = container["last_state"]["terminated"]
    assert term["reason"] == "OOMKilled" and term["exitCode"] == 137
    assert "message" not in term
    assert TERMINATION_LOG_TEXT not in str(container)
    assert container["state"]["waiting"]["reason"] == "CrashLoopBackOff"
    assert container["resources"]["limits"]["memory"] == "64Mi"
    assert container["restart_count"] == 3


def test_normalize_events_dedups_sorts_and_windows():
    events = cluster_objects()["events"]
    since = datetime.now(UTC) - timedelta(minutes=30)
    out = k.normalize_events(events, since=since)
    backoff = [e for e in out if e["reason"] == "BackOff"]
    assert len(backoff) == 1 and backoff[0]["count"] == 5
    assert all(e["reason"] != "Pulled" for e in out)  # 2h old, outside the window
    assert [e["ts"] for e in out] == sorted(e["ts"] for e in out)


def test_normalize_events_involved_object_filter():
    events = cluster_objects()["events"]
    only = k.normalize_events(events, involved_object=f"Pod/{CART_POD}")
    assert {e["object"]["name"] for e in only} == {CART_POD}
    assert k.normalize_events(events, involved_object="checkout")[0]["reason"] == (
        "FailedScheduling"
    )


@pytest.mark.parametrize("bad", ["../secrets", "a/b", "UPPER", "", "x" * 300, "name;rm"])
def test_resource_path_rejects_bad_names(bad):
    with pytest.raises(ValueError):
        k.resource_path("Pod", "boutique", bad)


def test_resource_path_ok_and_cluster_scoped():
    assert k.resource_path("Deployment", "boutique", "frontend") == (
        "/apis/apps/v1/namespaces/boutique/deployments/frontend"
    )
    assert k.resource_path("Node", None, "n1") == "/api/v1/nodes/n1"


def test_kube_reader_only_issues_get_and_raises_on_403():
    http = FakeHttp({"/api/v1/namespaces/boutique/pods": k_forbidden()})
    reader = k.KubeReader("https://k8s.test", http)
    with pytest.raises(k.KubeError) as exc:
        reader.list_objects("Pod", "boutique")
    assert exc.value.status == 403 and "forbidden" in exc.value.message


def k_forbidden():
    from fakes import FakeResponse

    return FakeResponse(403, {"kind": "Status", "message": "pods is forbidden", "code": 403})


def test_parse_ts_handles_nanoseconds_and_zero_time():
    assert parse_ts("2026-11-30T10:00:00.123456789Z").microsecond == 123456
    assert parse_ts("0001-01-01T00:00:00Z") is None


# -- prom ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query,minutes",
    [
        ('{__name__=~".+"}', 30),
        ('count({__name__!~"x"})', 30),
        ("rate(http_requests_total[7h])", 30),
        ("max_over_time(up[1d:5m])", 30),
        ('{job=~".*"}', 30),
        ("{}", 30),
        ("up", 361),
        ("up", 0),
        ("", 30),
        ("a" * 2001, 30),
    ],
)
def test_guard_rejects(query, minutes):
    with pytest.raises(PromQLRejected):
        guard_promql(query, minutes)


@pytest.mark.parametrize(
    "query",
    [
        'sum by (service_name) (rate(calls_total{status_code="STATUS_CODE_ERROR"}[5m]))',
        'kube_pod_container_status_restarts_total{namespace="boutique"}',
        "histogram_quantile(0.95, sum by (le) (rate(x_bucket[5m])))",
        "up[6h]",
    ],
)
def test_guard_accepts_normal(query):
    guard_promql(query, 360)


def test_range_step_raised_to_point_cap():
    http = FakeHttp({"/api/v1/query_range": ok({"status": "success", "data": {"result": []}})})
    PromClient("http://p", http).range_query("up", minutes=360, step_s=1)
    _, params = http.calls[-1]
    assert int(params["step"]) >= 360 * 60 / MAX_POINTS
    assert params["timeout"] == "10s"


def test_prometheus_error_surfaces():
    http = FakeHttp(
        {"/api/v1/query": ok({"status": "error", "errorType": "bad_data", "error": "parse error"})}
    )
    with pytest.raises(RuntimeError, match="parse error"):
        PromClient("http://p", http).instant_query("up(")


# -- jaeger --------------------------------------------------------------------------------------


def test_v3_search_converts_otlp_and_filters_errors():
    now = datetime.now(UTC)
    client = JaegerClient("http://j", FakeHttp(jaeger_v3_routes(now)))
    assert client.services() == ["cartservice", "checkoutservice", "frontend"]
    traces = client.search(
        "frontend", now.timestamp() - 1800, now.timestamp(), 10, errors_only=True
    )
    assert len(traces) == 10
    summary = trace_summary(traces[0])
    assert summary["error_spans"] == 1 and summary["root"] == "frontend:GET /cart"
    assert summary["services"] == ["cartservice", "frontend"]
    assert summary["first_error"] == "otel.status_description=connection refused"


def test_v3_no_traces_404_is_empty_list():
    now = datetime.now(UTC)
    client = JaegerClient("http://j", FakeHttp(jaeger_v3_routes(now)))
    assert client.search("checkoutservice", now.timestamp() - 60, now.timestamp(), 5) == []


def test_legacy_fallback_when_v3_missing():
    http = FakeHttp({"/api/services": ok({"data": ["frontend"]}), "/api/traces": ok({"data": []})})
    client = JaegerClient("http://j", http)
    assert client.services() == ["frontend"]
    client.search("frontend", 0, 1, 5, errors_only=True)
    path, params = http.calls[-1]
    assert path == "/api/traces" and params["tags"] == '{"error": "true"}'
    assert params["start"] == "0" and params["end"] == "1000000"  # microseconds


def test_trace_tree_and_invalid_id():
    now = datetime.now(UTC)
    client = JaegerClient("http://j", FakeHttp(jaeger_v3_routes(now)))
    tree = span_tree(client.trace(f"{1:032x}"))
    assert tree[0].startswith("- frontend GET /cart")
    assert tree[1].startswith("  - cartservice") and "ERROR" in tree[1]
    with pytest.raises(ValueError):
        client.trace("../../api/services")


def test_callers_from_dependencies_and_static_fallback():
    now = datetime.now(UTC)
    client = JaegerClient("http://j", FakeHttp(jaeger_v3_routes(now)))
    assert client.callers("cartservice", now.timestamp(), 600) == ["checkoutservice", "frontend"]
    empty = JaegerClient("http://j", FakeHttp({}))
    assert empty.callers("productcatalogservice", now.timestamp(), 600) == [
        "checkoutservice",
        "frontend",
        "recommendationservice",
    ]


# -- git -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "faults",
        "faults/x",
        "platform/../faults/x",
        "./faults/../faults/x",
        "FAULTS/x",
        ".secrets/reader.kubeconfig",
        "runs/inc-1/incident.json",
        "verdict_eval/x",
        "data/history",
        "results/summary.md",
        ".worktrees/run/platform",
        ".git/config",
        "platform/audit/api.log",
    ],
)
def test_git_denylist(backends, path):
    with pytest.raises(PathDenied):
        backends.git.check_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "../outside",
        ":/faults",
        ":(top)faults",
        "platform/*",
        "~/x",
        "platform/../../x",
    ],
)
def test_normalize_rejects_magic_and_traversal(path):
    with pytest.raises(PathDenied):
        normalize_path(path)


def test_git_allowed_path_positive(backends):
    assert backends.git.check_path("platform/manifests/") == "platform/manifests"


def test_git_log_lists_manifest_commits_and_withholds_mixed(backends, git_repo):
    commits = backends.git.log("platform/manifests", ref=git_repo.shas["decoy"])
    by_sha = {c["sha"]: c for c in commits}
    assert git_repo.shas["faults_only"] not in by_sha
    mixed = by_sha[git_repo.shas["mixed"]]
    assert mixed["message"] == WITHHELD and mixed["files"] == [
        "platform/manifests/boutique/frontend.yaml"
    ]
    decoy = by_sha[git_repo.shas["decoy"]]
    assert decoy["message"] == "bump frontend replicas for the weekend"
    assert decoy["author"] == "Priya Natarajan"
    assert "oom-cart-a" not in str(commits)


def test_git_log_since_filters(backends, git_repo):
    since = datetime.now(UTC) - timedelta(minutes=30)
    commits = backends.git.log("platform/manifests", since=since, ref=git_repo.shas["decoy"])
    assert [c["sha"] for c in commits] == [git_repo.shas["decoy"]]


def test_git_show_denied_only_commit_is_none(backends, git_repo):
    assert backends.git.show(git_repo.shas["faults_only"]) is None


def test_git_show_mixed_commit_shows_only_allowed(backends, git_repo):
    out = backends.git.show(git_repo.shas["mixed"])
    assert "platform/manifests/boutique/frontend.yaml" in out
    assert "faults/" not in out and "oom-cart-a" not in out and WITHHELD in out


@pytest.mark.parametrize(
    "rev", ["HEAD:faults/suite/train/oom-cart-a.yaml", "HEAD", "main", "--output=/tmp/x", "abc"]
)
def test_git_show_rejects_non_sha_revisions(backends, rev):
    with pytest.raises(ValueError):
        backends.git.show(rev)


def test_resolve_ref_prefers_deployed_sha(backends, git_repo):
    assert backends.git.resolve_ref(git_repo.shas["mixed"]) == git_repo.shas["mixed"]
    assert backends.git.resolve_ref("deadbeef" * 5) == git_repo.shas["decoy"]  # unknown -> HEAD


def test_manifest_objects_reads_only_manifests(backends):
    kinds = {(o["kind"], o["metadata"]["name"]) for o in backends.git.manifest_objects()}
    assert kinds == {("Deployment", "cartservice"), ("Service", "cartservice")}


@pytest.mark.parametrize(
    "path", ["eval/verdict_eval", "eval", "docs/specs", "incident/tests", "README.md", "mcp_read"]
)
def test_git_tools_only_allow_platform(backends, path):
    """Allowlist, not just a denylist: the agent's Git view is platform/ only."""
    with pytest.raises(PathDenied):
        backends.git.check_path(path)


def test_allowed_files_filters_outside_platform(backends):
    files = [
        "platform/manifests/a.yaml",
        "eval/verdict_eval/x.py",
        "docs/specs/P2.md",
        "faults/x.yaml",
        "platform/audit/api.log",
    ]
    assert backends.git.allowed_files(files) == ["platform/manifests/a.yaml"]


def test_check_ignore_failure_fails_closed(backends, monkeypatch):
    from mcp_read.gitread import GitError

    monkeypatch.setattr(backends.git, "repo_root", backends.git.repo_root / "missing")
    with pytest.raises(GitError):
        backends.git.ignored(["platform/manifests/a.yaml"])


@pytest.mark.parametrize(
    "query",
    [
        "rate(x[1w1s])",
        "x[50000000ms]",  # 13.9h
        "rate(x[6h1m])",
        "max_over_time(x[6h:1ms])",
        "max_over_time(x[1h:100ms])",
        '{__name__!=""}',
        '{job!=""}',
        '{job=~"..*"}',
        '{job=~".*", namespace!=""}',
        'sum({job!~"x"})',
    ],
)
def test_guard_rejects_reviewer_bypasses(query):
    with pytest.raises(PromQLRejected):
        guard_promql(query, 30)


@pytest.mark.parametrize(
    "query",
    [
        "rate(x[5m30s])",
        "max_over_time(up[1h:1m])",
        'up{job!=""}',
        'sum by (pod) (kube_pod_container_status_restarts_total{namespace=~"boutique|monitoring"})',
        'avg_over_time(x{job="a"}[90s])',
    ],
)
def test_guard_still_accepts_normal(query):
    guard_promql(query, 30)


def test_refreshing_reader_reloads_when_kubeconfig_changes(tmp_path, monkeypatch):
    from mcp_read import kube

    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("v1")
    built = []

    def fake_reader(path, timeout_s=10.0):
        built.append(Path(path).read_text())
        return k.KubeReader("https://k", FakeHttp({"/api/v1/nodes/n1": ok({"kind": "Node"})}))

    monkeypatch.setattr(kube, "reader_from_kubeconfig", fake_reader)
    reader = kube.RefreshingKubeReader(cfg)
    reader.get_object("Node", "n1", None)
    reader.get_object("Node", "n1", None)
    cfg.write_text("v2")
    os.utime(cfg, (cfg.stat().st_mtime + 5, cfg.stat().st_mtime + 5))
    reader.get_object("Node", "n1", None)
    assert built == ["v1", "v2"]


@pytest.mark.parametrize(
    "query",
    [
        'rate(x{pod=~"cartservice-[a-z0-9]+"}[5m])',
        'x{instance=~"10.0.0.[0-9]+:8080"}',
        "sum({job='kube-state-metrics'})",
        "sum({job=`kube-state-metrics`})",
    ],
)
def test_guard_ignores_brackets_inside_strings_and_accepts_all_quote_styles(query):
    guard_promql(query, 30)


def test_guard_still_checks_ranges_after_strings():
    with pytest.raises(PromQLRejected):
        guard_promql('rate(x{pod=~"a-[0-9]"}[7h])', 30)


def test_check_ignore_handles_non_ascii_paths(backends):
    (backends.git.repo_root / "platform" / "audit").mkdir(parents=True, exist_ok=True)
    assert backends.git.ignored(["platform/audit/ünïcode.log"]) == {"platform/audit/ünïcode.log"}

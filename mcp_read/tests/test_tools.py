import json
import re
import subprocess
from pathlib import Path

import pytest
from fakes import CART_POD, CHECKOUT_POD

from mcp_read import tools as t
from mcp_read.calllog import cap, logged_call, runlog_path
from mcp_read.server import (
    EXPECTED_ERRORS,
    FORBIDDEN_CHECKS,
    UnsafeConfiguration,
    build_server,
    self_check,
)

REPO = Path(__file__).resolve().parents[2]
EV_RE = re.compile(r"^evidence_id: ev-[0-9a-f]{12}\n")


def call(backends, tool, **kwargs):
    """Call a tool through the FastMCP wrapper exactly as the agent would."""
    server = build_server(backends)
    fn = server._tool_manager.get_tool(tool).fn
    return fn(**kwargs)


# -- each tool -----------------------------------------------------------------------------------


def test_list_pods(backends):
    out = t.list_pods(backends, "boutique")
    assert out.startswith("4 pods in boutique; 2 not Running+Ready")
    cart = next(line for line in out.splitlines() if line.startswith(CART_POD))
    assert "Deployment/cartservice" in cart and "CrashLoopBackOff" in cart and " 3 " in cart
    assert "Pending" in next(line for line in out.splitlines() if line.startswith(CHECKOUT_POD))


def test_get_resource_strips_noise_and_injector_manager(backends):
    out = t.get_resource(backends, "deploy", "cartservice", "boutique")
    assert out.startswith("Deployment/cartservice in boutique")
    for gone in (
        "managedFields",
        "resourceVersion",
        "uid:",
        "last-applied-configuration",
        "fault-injector",
    ):
        assert gone not in out
    assert "verdict/commit" in out and "64Mi" in out


def test_get_resource_node_ignores_namespace(backends):
    assert "allocatable" in t.get_resource(backends, "Node", "verdict-control-plane", "x")


@pytest.mark.parametrize("kind", ["Secret", "secret", "secrets"])
def test_secret_refused_everywhere(backends, kind):
    with pytest.raises(PermissionError):
        t.get_resource(backends, kind, "redis-password", "boutique")
    with pytest.raises(PermissionError):
        t.git_diff_live(backends, kind, "redis-password", "boutique")
    out = call(backends, "get_resource", kind=kind, name="redis-password")
    assert "Secrets are not available" in out and "c2VjcmV0" not in out


def test_get_resource_unknown_kind(backends):
    with pytest.raises(ValueError, match="not allowed"):
        t.get_resource(backends, "ClusterRole", "admin", "boutique")


def test_get_events(backends):
    out = t.get_events(backends, "boutique", 30, None)
    assert "BackOff" in out and "x5" in out and "Pulled" not in out
    assert "FailedScheduling" not in t.get_events(backends, "boutique", 30, "cartservice")


def test_get_logs_current_previous_and_grep(backends):
    cur = t.get_logs(backends, CART_POD, None, 15, 5, False, None, "boutique")
    assert "current instance" in cur and cur.strip().endswith("ERROR boom")
    assert len(cur.splitlines()) == 6
    prev = t.get_logs(backends, CART_POD, "server", 15, 200, True, None, "boutique")
    assert "previous instance" in prev and "GC overhead" in prev
    grep = t.get_logs(backends, CART_POD, None, 15, 200, False, "warn|ERROR", "boutique")
    assert grep.count("\n") == 2 and "redis slow" in grep


def test_get_logs_grep_is_literal_not_regex(backends):
    # A catastrophic-backtracking regex is just a literal string here: returns fast, no match.
    out = t.get_logs(backends, CART_POD, None, 15, 200, False, "(a+)+$", "boutique")
    assert "(no matching lines)" in out


def test_get_logs_unknown_container(backends):
    with pytest.raises(ValueError, match="containers"):
        t.get_logs(backends, CART_POD, "sidecar", 15, 10, False, None, "boutique")


def test_prom_query_summary(backends):
    out = t.prom_query(backends, "sum by (service_name) (rate(x[5m]))", 30, 30)
    assert "2 series" in out and 'service_name="frontend"' in out
    assert re.search(r"min=10 max=\S+ last=\S+", out) and "series=[" in out


def test_prom_instant(backends):
    assert 'up{job="kube-state-metrics"} = 1' in t.prom_instant(backends, "up")


def test_jaeger_search_and_trace(backends):
    out = t.jaeger_search(backends, "frontend", True, 30, 3)
    assert out.startswith("3 error traces for frontend")
    trace_id = re.search(r"- ([0-9a-f]{32}) ", out).group(1)
    assert "connection refused" in out
    tree = t.jaeger_trace(backends, f"{1:032x}")
    assert "frontend GET /cart" in tree and "ERROR" in tree
    assert trace_id


def test_jaeger_unknown_service_lists_known(backends):
    with pytest.raises(ValueError, match="cartservice, checkoutservice, frontend"):
        t.jaeger_search(backends, "nope", True, 30, 3)


def test_jaeger_legacy_api(git_repo):
    from fakes import make_backends

    b = make_backends(git_repo, legacy_jaeger=True)
    assert "error traces for frontend" in t.jaeger_search(b, "frontend", True, 30, 3)


def test_git_log_and_show_tools(backends, git_repo):
    out = t.git_log(backends, "platform/manifests", 120, 20)
    assert git_repo.shas["decoy"] in out and git_repo.shas["faults_only"] not in out
    assert "oom-cart-a" not in out
    shown = t.git_show(backends, git_repo.shas["decoy"], None)
    assert "frontend v3 replicas tweak" in shown
    assert "not available" in t.git_show(backends, git_repo.shas["faults_only"], None)


def test_git_diff_live_reports_drift(backends):
    out = t.git_diff_live(backends, "Deployment", "cartservice", "boutique")
    assert "DRIFT" in out
    assert "-            memory: 128Mi" in out and "+            memory: 64Mi" in out
    for noise in (
        "imagePullPolicy",
        "terminationMessagePath",
        "dnsPolicy",
        "verdict/commit",
        "revisionHistoryLimit",
        "fault-injector",
    ):
        assert noise not in out


def test_git_diff_live_no_drift(backends):
    out = t.git_diff_live(backends, "Service", "cartservice", "boutique")
    assert "no drift" in out


def test_git_diff_live_out_of_band_object(backends):
    out = t.git_diff_live(backends, "Deployment", "frontend", "boutique")
    assert "NOT declared in Git" in out


# -- safety --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["platform/../faults/x", "faults/ground_truth", ".secrets", ":/faults", "runs"]
)
def test_git_denylist_tricks_through_tools(backends, path):
    out = call(backends, "git_log", path=path)
    assert "error: path" in out and "oom-cart-a" not in out


def test_git_show_rev_path_syntax_through_tool(backends):
    out = call(backends, "git_show", sha="HEAD:faults/suite/train/oom-cart-a.yaml")
    assert out.splitlines()[1].startswith("error: unknown commit")
    assert "family" not in out


def test_promql_guard_via_tool(backends):
    out = call(backends, "prom_query", promql='{__name__=~".+"}')
    assert "error: regex matchers on __name__" in out
    assert backends.prom.http.calls == []  # never reached Prometheus


def test_truncation_notice(monkeypatch):
    monkeypatch.setenv("VERDICT_READ_MAX_CHARS", "1000")
    text, truncated = cap("x" * 5000, "lower tail")
    assert truncated and len(text) <= 1000
    assert "showing the first" in text and "of 5000 characters" in text and "lower tail" in text
    assert cap("short", "h") == ("short", False)


def test_tool_output_capped_end_to_end(backends, monkeypatch):
    monkeypatch.setenv("VERDICT_READ_MAX_CHARS", "600")
    out = call(backends, "get_resource", kind="Deployment", name="cartservice")
    assert len(out) <= 600 + len("evidence_id: ev-000000000000\n")
    assert "narrow the query" in out


def test_every_call_logged_with_evidence_id(backends, monkeypatch, isolated_runs):
    monkeypatch.setenv("RUN_ID", "run-0123456789ab")
    monkeypatch.setenv("INCIDENT_ID", "inc-0123456789ab")
    out = call(backends, "list_pods")
    bad = call(backends, "get_resource", kind="Secret", name="x")
    assert EV_RE.match(out) and EV_RE.match(bad)
    lines = [
        json.loads(x)
        for x in (isolated_runs / "inc-0123456789ab" / "runlog.jsonl").read_text().splitlines()
    ]
    assert [line["tool"] for line in lines] == ["list_pods", "get_resource"]
    assert lines[0]["evidence_id"] == out.split()[1] and lines[0]["ok"] is True
    assert lines[1]["ok"] is False and lines[1]["component"] == "mcp_read"
    assert lines[0]["run_id"] == "run-0123456789ab" and len(lines[0]["args_digest"]) == 16
    assert len(lines[0]["result_summary"]) <= 300


def test_runlog_adhoc_when_env_missing(isolated_runs):
    assert runlog_path() == isolated_runs / "adhoc" / "runlog.jsonl"


@pytest.mark.parametrize("value", ["..", "../../etc", "a/b", ".hidden", "x..y", "", "é"])
def test_runlog_path_rejects_traversal(monkeypatch, isolated_runs, value):
    monkeypatch.setenv("INCIDENT_ID", value)
    assert runlog_path() == isolated_runs / "adhoc" / "runlog.jsonl"


def test_internal_errors_do_not_crash(monkeypatch):
    def boom():
        raise ZeroDivisionError("x")

    out = logged_call("list_pods", {}, "h", boom, EXPECTED_ERRORS)
    assert "internal failure in list_pods" in out


# `kubectl auth can-i --list` for verdict-reader, as the live cluster printed it (trimmed).
READER_RULES = """\
Resources                                       Non-Resource URLs  Resource Names  Verbs
selfsubjectaccessreviews.authorization.k8s.io   []                 []              [create]
selfsubjectrulesreviews.authorization.k8s.io    []                 []              [create]
configmaps                                      []                 []              [get list watch]
pods/log                                        []                 []              [get list watch]
pods                                            []                 []              [get list watch]
deployments.apps                                []                 []              [get list watch]
                                                [/api/*]           []              [get]
                                                [/healthz]         []              [get]
"""


def listing_or_namespaces(cmd, rules=READER_RULES):
    """Answer the rules-review commands; None for a plain can-i probe."""
    if "--list" in cmd:
        return subprocess.CompletedProcess(cmd, 0, stdout=rules, stderr="")
    if cmd[3:5] == ["get", "namespaces"]:
        out = "namespace/boutique\nnamespace/kube-system\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
    return None


def probes(cmds):
    return [c for c in cmds if "--list" not in c and c[3:5] != ["get", "namespaces"]]


class FakeRunner:
    def __init__(self, yes: set[str] = frozenset(), rc: int | None = None, rules=READER_RULES):
        self.yes, self.rc, self.rules, self.cmds = yes, rc, rules, []

    def __call__(self, cmd):
        self.cmds.append(cmd)
        listed = listing_or_namespaces(cmd, self.rules)
        if listed is not None:
            return listed
        verb, resource = cmd[5], cmd[6]
        allowed = f"{verb} {resource}" in self.yes
        rc = self.rc if self.rc is not None else (0 if allowed else 1)
        out = "" if self.rc not in (None, 0, 1) else ("yes" if allowed else "no")
        return subprocess.CompletedProcess(cmd, rc, stdout=out + "\n", stderr="boom")


def test_self_check_refuses_missing_kubeconfig(tmp_path):
    with pytest.raises(UnsafeConfiguration, match="make kubeconfigs"):
        self_check(tmp_path / "nope.kubeconfig", FakeRunner())


@pytest.mark.parametrize(
    "granted", ["delete pods", "delete *.*", "get secrets", "patch deployments.apps"]
)
def test_self_check_refuses_when_account_can_write(tmp_path, granted):
    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")
    with pytest.raises(UnsafeConfiguration, match="not read-only"):
        self_check(cfg, FakeRunner({granted}))


def test_self_check_refuses_when_kubectl_fails(tmp_path):
    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")
    with pytest.raises(UnsafeConfiguration, match="self-check failed"):
        self_check(cfg, FakeRunner(rc=2))


def test_self_check_passes_when_all_denied(tmp_path):
    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")
    runner = FakeRunner()
    self_check(cfg, runner)
    assert len(probes(runner.cmds)) == 2 * len(FORBIDDEN_CHECKS)  # cluster-wide + boutique
    assert all(str(cfg) in c for c in runner.cmds)


WRITE_PATTERNS = re.compile(
    r"\.(post|put|patch|delete)\(|requests\.(post|put|patch|delete)|create_namespaced|"
    r"patch_namespaced|delete_namespaced|replace_namespaced|\"(POST|PUT|PATCH|DELETE)\"|"
    r"\[\s*\"kubectl\".*\"(apply|create|delete|patch|edit|scale|annotate|label|replace)\""
)


def test_no_write_calls_in_source():
    """Read-only guarantee: no write verbs in mcp_read or the incident collectors.
    incident/notify.py is the one allowed POST (to subscribers, never the cluster)."""
    offenders = []
    for path in list((REPO / "mcp_read").glob("*.py")) + list((REPO / "incident").glob("*.py")):
        if path.name == "notify.py":
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if line.strip().startswith("@app."):  # inbound FastAPI routes, not outbound writes
                continue
            if WRITE_PATTERNS.search(line):
                offenders.append(f"{path.name}:{n}: {line.strip()}")
    assert offenders == []


def test_http_sessions_only_used_with_get():
    """Every backend client reads through httpread.bounded_get, whose one call is http.get."""
    calls = {
        name: re.findall(r"\bhttp\.(\w+)\(", (REPO / "mcp_read" / name).read_text())
        for name in ("kube.py", "prom.py", "jaeger.py", "httpread.py")
    }
    assert calls == {"kube.py": [], "prom.py": [], "jaeger.py": [], "httpread.py": ["get"]}


class NamespacedRunner:
    """Denies everything cluster-wide but allows `grant` inside one namespace (RoleBinding)."""

    def __init__(self, grant: str, namespace: str = "boutique"):
        self.grant, self.namespace, self.cmds = grant, namespace, []

    def __call__(self, cmd):
        self.cmds.append(cmd)
        listed = listing_or_namespaces(cmd)
        if listed is not None:
            return listed
        in_ns = "-n" in cmd and cmd[cmd.index("-n") + 1] == self.namespace
        allowed = in_ns and f"{cmd[5]} {cmd[6]}" == self.grant
        return subprocess.CompletedProcess(
            cmd, 0 if allowed else 1, stdout="yes\n" if allowed else "no\n", stderr=""
        )


@pytest.mark.parametrize("grant", ["patch deployments.apps", "get secrets", "delete pods"])
def test_self_check_catches_namespaced_grants(tmp_path, grant):
    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")
    with pytest.raises(UnsafeConfiguration, match="in namespace boutique"):
        self_check(cfg, NamespacedRunner(grant), namespaces=("boutique",))


def test_self_check_asks_cluster_wide_and_per_namespace(tmp_path):
    cfg = tmp_path / "reader.kubeconfig"
    cfg.write_text("x")
    runner = FakeRunner()
    self_check(cfg, runner, namespaces=("boutique",))
    assert sum("--all-namespaces" in c for c in runner.cmds) == len(FORBIDDEN_CHECKS)
    assert sum("-n" in c for c in probes(runner.cmds)) == len(FORBIDDEN_CHECKS)


def test_git_tools_follow_the_deployed_stamp_not_head(git_repo):
    """The cluster runs `initial` (stamp) while the checkout's HEAD is `decoy`."""
    from fakes import make_backends

    b = make_backends(git_repo, deployed="initial")
    log = t.git_log(b, "platform/manifests", 600, 20)
    assert f"deployed ref {git_repo.shas['initial'][:12]}" in log
    assert git_repo.shas["decoy"] not in log
    diff = t.git_diff_live(b, "Deployment", "cartservice", "boutique")
    assert f"Git at {git_repo.shas['initial'][:12]}" in diff

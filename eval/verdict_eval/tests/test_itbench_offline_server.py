import ast
import json
from pathlib import Path

import anyio
import pytest
from itbench_fixtures import CANARY, CART_POD, NS, TRACE_1, TRACE_2
from verdict_eval.itbench.offline_jaeger import NoGit, SnapshotJaeger
from verdict_eval.itbench.offline_server import build_offline_server, offline_backends
from verdict_eval.itbench.snapshot import Snapshot

from mcp_read import tools as t
from mcp_read.timeutil import frozen_clock

LIVE_TOOL_NAMES = {
    "list_pods", "get_resource", "get_events", "get_logs", "prom_query", "prom_instant",
    "jaeger_search", "jaeger_trace", "git_log", "git_show", "git_diff_live",
}  # fmt: skip
ITBENCH_DIR = Path(__file__).resolve().parents[1] / "itbench"


@pytest.fixture
def snap(itbench_scenario, tmp_path):
    """The snapshot, with the clock frozen at its end as every real caller does."""
    s = Snapshot.open(itbench_scenario, tmp_path / "cache")
    with frozen_clock(s.end):
        yield s


@pytest.fixture(autouse=True)
def isolated_runlog(tmp_path, monkeypatch):
    monkeypatch.setenv("VERDICT_RUNLOG", str(tmp_path / "runlog.jsonl"))


def test_services(snap):
    assert SnapshotJaeger(snap).services() == ["cart", "frontend"]


def test_search_errors_only(snap):
    j = SnapshotJaeger(snap)
    end = snap.end.timestamp()
    errors = j.search("frontend", end - 600, end, 10, errors_only=True)
    assert [tr["traceID"] for tr in errors] == [TRACE_1]
    every = j.search("frontend", end - 600, end, 10, errors_only=False)
    assert {tr["traceID"] for tr in every} == {TRACE_1, TRACE_2}
    assert j.search("cart", end - 30, end, 10) == []  # the cart span is at 21:38:00, now 21:39


def test_trace_tree_through_tool(snap):
    b = offline_backends(snap)
    out = t.jaeger_trace(b, TRACE_1)
    assert "spans=3 error_spans=3" in out
    assert "\n- frontend GET /cart 50.0ms ERROR" in out
    assert "\n  - frontend /oteldemo.CartService/GetCart 40.0ms ERROR" in out
    assert "\n    - cart GetCart 30.0ms ERROR (otel.status_description=redis down)" in out


def test_unknown_trace(snap):
    with pytest.raises(LookupError):
        SnapshotJaeger(snap).trace("c" * 32)
    with pytest.raises(ValueError):
        SnapshotJaeger(snap).trace("not-hex!")


def test_callers_from_spans(snap):
    assert SnapshotJaeger(snap).callers("cart", snap.end.timestamp(), 3600) == ["frontend"]


def test_git_tools_say_unavailable(snap):
    with pytest.raises(RuntimeError, match="no GitOps history"):
        NoGit().log("platform/manifests", since=None, limit=5, ref=None)


def _call_all(server) -> dict[str, str]:
    args = {
        "list_pods": {},
        "get_resource": {"kind": "Pod", "name": CART_POD},
        "get_events": {"since_minutes": 360},
        "get_logs": {"pod": CART_POD, "since_minutes": 360},
        "prom_query": {"promql": "container_memory_working_set_bytes", "minutes": 60},
        "prom_instant": {"promql": "traces_span_metrics_calls_total"},
        "jaeger_search": {"service": "frontend", "errors_only": False, "lookback_minutes": 360},
        "jaeger_trace": {"trace_id": TRACE_1},
        "git_log": {},
        "git_show": {"sha": "abc123"},
        "git_diff_live": {"kind": "Deployment", "name": "cart"},
    }

    async def run() -> dict[str, str]:
        out = {}
        for name, a in args.items():
            result = await server.call_tool(name, a)
            blocks = result[0] if isinstance(result, tuple) else result
            out[name] = "\n".join(getattr(b, "text", "") for b in blocks)
        return out

    return anyio.run(run)


def test_same_tool_names_as_live_server(snap):
    tools = anyio.run(build_offline_server(snap).list_tools)
    assert {tool.name for tool in tools} == LIVE_TOOL_NAMES


def test_every_tool_answers_and_never_leaks_ground_truth(snap):
    with frozen_clock(snap.end):
        outputs = _call_all(build_offline_server(snap))
    assert set(outputs) == LIVE_TOOL_NAMES
    for name, text in outputs.items():
        assert CANARY not in text, name
        assert text.startswith("evidence_id: ev-") or "ev-" in text.splitlines()[0], name
    assert "CrashLoopBackOff" in outputs["list_pods"]
    assert "cart line 8" in outputs["get_logs"]
    assert "BackOff" in outputs["get_events"]
    assert "series" in outputs["prom_query"]
    assert TRACE_1 in outputs["jaeger_search"]
    assert "no GitOps history" in outputs["git_log"]
    assert "no GitOps history" in outputs["git_diff_live"]


def test_default_namespace_is_snapshot_namespace(snap):
    assert offline_backends(snap).default_namespace == NS


def test_agent_reachable_modules_do_not_touch_ground_truth():
    for name in ("snapshot.py", "normalize.py", "offline_kube.py", "offline_prom.py",
                 "offline_jaeger.py", "offline_server.py", "adapter.py"):  # fmt: skip
        path = ITBENCH_DIR / name
        if not path.exists():
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = {a.name for a in node.names}
                assert not names & {"verdict_eval.itbench.gt", "verdict_eval.itbench.scorer"}, name
            if isinstance(node, ast.ImportFrom):
                assert node.module not in (
                    "verdict_eval.itbench.gt",
                    "verdict_eval.itbench.scorer",
                ), name
                assert not (node.module == "verdict_eval.itbench" and
                            {a.name for a in node.names} & {"gt", "scorer"}), name  # fmt: skip
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "ground_truth/" not in node.value, name


def test_jaeger_search_refuses_an_unfrozen_clock(itbench_scenario, tmp_path):
    jaeger = SnapshotJaeger(Snapshot.open(itbench_scenario, tmp_path / "cache"))
    with pytest.raises(RuntimeError, match="frozen_clock"):
        jaeger.search("frontend", 0, 1e10, 5)
    with pytest.raises(RuntimeError, match="frozen_clock"):
        jaeger.callers("cart", 1e10, 3600)


def test_agent_visible_text_does_not_name_the_benchmark(snap):
    # A public, possibly memorized benchmark: its name is a recall cue.
    from verdict_eval.itbench.adapter import build_itbench_incident

    outputs = _call_all(build_offline_server(snap))
    incident, _ = build_itbench_incident(snap, "inc-0123456789ab")
    for text in [*outputs.values(), json.dumps(incident)]:
        assert "itbench" not in text.lower()
    with pytest.raises(RuntimeError) as err:
        offline_backends(snap).kube.pod_logs(NS, CART_POD, None, 60, 5, True, 1000)
    assert "itbench" not in str(err.value).lower()

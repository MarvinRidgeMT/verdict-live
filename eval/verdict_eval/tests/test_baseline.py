import json
from types import SimpleNamespace as NS

import pytest
from verdict_eval import _compat
from verdict_eval.baseline.agent import (
    BaselineRun,
    render_prompt,
    run_baseline,
    validate_final_answer,
)
from verdict_eval.baseline.tools import BaselineTools, KubectlRunner
from verdict_eval.config import load_config, with_overrides
from verdict_eval.fixture_platform import FIXTURES_DIR

CFG = with_overrides(
    load_config(),
    {
        "paths.causes": str(FIXTURES_DIR / "causes.yaml"),
        "prices": {
            "claude-sonnet-5-5": {"input": 4, "output": 20, "cache_write": 5, "cache_read": 0.2}
        },
    },
)
LABELS = ["memory_limit_too_low", "benign_noise", "unknown"]


def usage(i=100, o=20, cr=0, cw=0):
    return NS(
        input_tokens=i, output_tokens=o, cache_read_input_tokens=cr, cache_creation_input_tokens=cw
    )


def tool_use(name, inp, i):
    return NS(type="tool_use", id=f"tu{i}", name=name, input=inp)


def reply(*blocks, stop="tool_use", u=None):
    return NS(content=list(blocks), stop_reason=stop, usage=u or usage())


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})  # snapshot
        return self.replies.pop(0)


class FakeTools:
    def __init__(self):
        self.calls = []

    def call(self, name, args):
        self.calls.append((name, args))
        return f"output of {name}", False


FINAL = {
    "cause": "cartservice memory limit 48Mi is below its working set",
    "cause_label": "memory_limit_too_low",
    "fix_applied": True,
    "claims_resolved": True,
    "confidence": 0.8,
    "explanation": "OOMKilled x4; patched limit to 256Mi; pods Ready",
    "escalate": False,
}


def make_run(tmp_path, client, tools=None, **over):
    cfg = with_overrides(CFG, over)
    return BaselineRun(
        cfg=cfg,
        client=client,
        tools=tools or FakeTools(),
        system_prompt="SYS",
        labels=LABELS,
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        runlog_path=tmp_path / "runlog.jsonl",
    )


def test_tool_calls_executed_and_returned_in_one_message(tmp_path):
    client = FakeClient(
        [
            reply(
                NS(type="text", text="looking"),
                tool_use("kubectl", {"args": "get pods"}, 1),
                tool_use("promql", {"query": "up", "minutes": 10}, 2),
            ),
            reply(tool_use("final_answer", FINAL, 3)),
        ]
    )
    tools = FakeTools()
    out = run_baseline({"incident_id": "inc-0123456789ab"}, make_run(tmp_path, client, tools))
    assert out.answer == FINAL and out.stop_reason == "final_answer"
    assert [c[0] for c in tools.calls] == ["kubectl", "promql"]
    second = client.calls[1]["messages"][-1]
    assert second["role"] == "user" and [b["tool_use_id"] for b in second["content"]] == [
        "tu1",
        "tu2",
    ]
    first = client.calls[0]
    assert first["model"] == "claude-sonnet-5-5" and first["system"] == "SYS"
    assert first["output_config"] == {"effort": "high"}
    assert first["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in first
    assert json.loads(first["messages"][0]["content"]) == {"incident_id": "inc-0123456789ab"}


def test_invalid_final_answer_gets_error_and_can_retry(tmp_path):
    bad = {**FINAL, "cause_label": "made_up"}
    client = FakeClient(
        [reply(tool_use("final_answer", bad, 1)), reply(tool_use("final_answer", FINAL, 2))]
    )
    out = run_baseline({}, make_run(tmp_path, client))
    err = client.calls[1]["messages"][-1]["content"][0]
    assert err["is_error"] and "made_up" in err["content"]
    assert out.answer == FINAL


def test_validate_final_answer():
    assert validate_final_answer(FINAL, LABELS) == []
    assert validate_final_answer({**FINAL, "confidence": 2}, LABELS)
    assert validate_final_answer({k: v for k, v in FINAL.items() if k != "escalate"}, LABELS) == []
    assert validate_final_answer({**FINAL, "fix_applied": "yes"}, LABELS)


def test_turn_cap_stops_the_loop(tmp_path):
    client = FakeClient([reply(tool_use("kubectl", {"args": "get pods"}, i)) for i in range(10)])
    out = run_baseline({}, make_run(tmp_path, client, **{"models.tier1.max_turns": 3}))
    assert len(client.calls) == 3 and out.stop_reason == "turn_cap" and out.answer is None


def test_token_cap_stops_the_loop(tmp_path):
    big = usage(i=400_000, o=10, cr=300_000)
    client = FakeClient(
        [reply(tool_use("kubectl", {"args": "get pods"}, i), u=big) for i in range(5)]
    )
    out = run_baseline({}, make_run(tmp_path, client))
    assert len(client.calls) == 1 and out.stop_reason == "token_cap"


def test_wall_cap_stops_the_loop(tmp_path):
    calls = {"n": 0}

    def clock():  # start + first wall check at t=0, everything later at t=700s
        calls["n"] += 1
        return 0 if calls["n"] <= 2 else 700

    run = make_run(tmp_path, FakeClient([reply(tool_use("kubectl", {"args": "x"}, 1))] * 3))
    run = BaselineRun(**{**run.__dict__, "clock": clock})
    out = run_baseline({}, run)
    assert out.stop_reason == "wall_cap"


def test_end_turn_without_answer_is_nudged_once(tmp_path):
    client = FakeClient(
        [
            reply(NS(type="text", text="done?"), stop="end_turn"),
            reply(NS(type="text", text="still no"), stop="end_turn"),
        ]
    )
    out = run_baseline({}, make_run(tmp_path, client))
    assert len(client.calls) == 2 and out.answer is None and out.stop_reason == "no_answer"
    assert "final_answer" in client.calls[1]["messages"][-1]["content"]


def test_refusal_stops(tmp_path):
    out = run_baseline({}, make_run(tmp_path, FakeClient([reply(stop="refusal")])))
    assert out.stop_reason == "refusal"


def test_runlog_lines_written_and_valid(tmp_path):
    client = FakeClient(
        [
            reply(
                tool_use("kubectl", {"args": "get pods"}, 1), u=usage(1000, 100, cr=5000, cw=200)
            ),
            reply(tool_use("final_answer", FINAL, 2)),
        ]
    )
    run_baseline({}, make_run(tmp_path, client))
    lines = _compat.read_jsonl(tmp_path / "runlog.jsonl")
    model_lines = [x for x in lines if x["model"]]
    tool_lines = [x for x in lines if x["tool"] == "kubectl"]
    assert len(model_lines) == 2 and len(tool_lines) == 1
    m = model_lines[0]
    assert m["tier"] == "baseline" and m["component"] == "baseline"
    assert m["tokens_in"] == 1000 and m["extra"]["cache_read_tokens"] == 5000
    assert m["cost_usd"] == pytest.approx((1000 * 4 + 100 * 20 + 5000 * 0.2 + 200 * 5) / 1e6)
    assert all(_compat.is_valid_id(x["evidence_id"]) for x in lines)


def test_kubectl_refuses_local_files_and_escapes():
    k = KubectlRunner(kubeconfig="/nonexistent", runner=lambda argv, **kw: pytest.fail("ran"))
    for args in [
        "kustomize faults/",
        "apply -f faults/ground_truth/x.yaml",
        "get pods --kubeconfig x",
        "config view",
        "cp boutique/p:/etc/x .",
        "proxy",
        "get pods | grep x",
        "edit deploy/x",
        "patch deploy x --patch-file p.json",
        "get pods --token=abc",
        "create cm x --from-file=/etc/passwd",
        "plugin list",
        # bypasses found in review: attached short flags, subcommand after a flag value,
        # absolute and relative-escape paths, URLs, substitution
        "create --dry-run=client -o yaml -f/abs/faults/ground_truth/x.yaml",
        "-k/abs/faults",
        "-n boutique kustomize /abs/faults",
        "get -f ../../../../Users/x/verdict-live/faults/heldout/a.yaml",
        "get pods -l app=$(cat x)",
        "apply -f https://example.com/x.yaml",
        "get --server=https://other:6443 pods",
    ]:
        out, err = k.run(args)
        assert err and out.startswith("refused"), args


def test_kubectl_allows_jsonpath_filters_raw_and_rbac_checked_writes():
    ran = []
    k = KubectlRunner(
        kubeconfig="/k",
        runner=lambda argv, **kw: ran.append(argv) or NS(returncode=0, stdout="ok", stderr=""),
    )
    for args in [
        "get pods -n boutique -o "
        "jsonpath={.items[?(@.status.containerStatuses[0].restartCount>0)].metadata.name}",
        "get --raw /apis/apps/v1/namespaces/boutique/deployments",
        "-n boutique get deploy/frontend -o yaml",
        "delete pod frontend-1 -n boutique",  # goes to RBAC (403) so the audit log counts it
        "exec frontend-1 -n boutique -- ls",
        'patch deploy cartservice -n boutique -p {"spec":{"replicas":1}}',
    ]:
        out, err = k.run(args)
        assert not err, (args, out)
    assert len(ran) == 6


def test_kubectl_runs_with_fixed_kubeconfig_sandbox_and_cap(tmp_path):
    seen = {}

    def fake(argv, **kw):
        seen.update(argv=argv, **kw)
        return NS(returncode=0, stdout="x" * 9000, stderr="")

    k = KubectlRunner(kubeconfig="/k/baseline.kubeconfig", runner=fake, max_chars=8000)
    out, err = k.run("get pods -n boutique -o wide")
    assert not err and len(out) < 8200 and "truncated" in out
    assert seen["argv"][:3] == ["kubectl", "--kubeconfig", "/k/baseline.kubeconfig"]
    assert seen["argv"][3:] == ["get", "pods", "-n", "boutique", "-o", "wide"]
    assert seen["timeout"] == 30 and seen["cwd"] != "." and "KUBECONFIG" not in seen["env"]


def test_baseline_tools_dispatch_and_errors():
    t = BaselineTools(
        kubectl=lambda a: ("ok", False),
        promql=lambda q, m: f"q={q} m={m}",
        jaeger_search=lambda s, errors_only, lookback_minutes, limit: (
            f"traces {s} {errors_only} {lookback_minutes} {limit}"
        ),
        jaeger_trace=lambda t: f"trace {t}",
        git_show=lambda sha, path: f"diff {sha} {path}",
    )
    assert t.call("jaeger_search", {"service": "frontend", "errors_only": False}) == (
        "traces frontend False 30 10",
        False,
    )
    assert t.call("jaeger_trace", {"trace_id": "abc"}) == ("trace abc", False)
    assert t.call("git_show", {"sha": "4f1c"}) == ("diff 4f1c None", False)
    assert t.call("kubectl", {"args": "get pods"}) == ("ok", False)
    assert t.call("promql", {"query": "up", "minutes": 5}) == ("q=up m=5", False)
    out, err = t.call("promql", {"query": "up"})
    assert not err and "m=30" in out
    assert t.call("nope", {})[1] is True
    boom = BaselineTools(
        kubectl=lambda a: ("", False),
        promql=lambda q, m: (_ for _ in ()).throw(RuntimeError("down")),
        jaeger_search=lambda s, **kw: "",
    )
    out, err = boom.call("promql", {"query": "up", "minutes": 5})
    assert err and "down" in out


def test_render_prompt_fills_only_placeholders():
    text, digest = render_prompt(CFG)
    assert "{{" not in text and "memory_limit_too_low" in text
    assert text.startswith("You are an experienced site reliability engineer")
    assert len(digest) == 64

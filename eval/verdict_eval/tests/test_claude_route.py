import io
import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from verdict_eval import _compat
from verdict_eval.baseline import cc_agent
from verdict_eval.baseline.agent import render_prompt
from verdict_eval.baseline.kubectl_hook import check
from verdict_eval.budget import plan_fit
from verdict_eval.claude_route import (
    StreamState,
    build_command,
    child_env,
    classify_failure,
    route_settings,
    unlogged_usage,
)
from verdict_eval.claude_route import read_api_key as REAL_READ_API_KEY  # before the conftest patch
from verdict_eval.config import ConfigError, TokenUsage, load_config, with_overrides
from verdict_eval.fixture_platform import FIXTURES_DIR, FixturePlatform
from verdict_eval.models import USAGE_LIMIT, SutResult
from verdict_eval.runner import Runner, route_warnings
from verdict_eval.sut import StubRandom

TEST_KEY = "test-eval-key"  # what tests/conftest.py's fake key file returns
CFG = with_overrides(load_config(), {"model_route.route": "plan"})  # Max-plan route tests
API = load_config()  # the default route, api
PRICED = with_overrides(
    CFG,
    {
        "prices": {
            "claude-opus-5-5": {"input": 4, "output": 20, "cache_write": 5, "cache_read": 0.2},
            "claude-haiku-5-5": {"input": 1, "output": 5, "cache_write": 1.25, "cache_read": 0.1},
        }
    },
)


def ev(kind, **kw):
    return json.dumps({"type": kind, **kw})


def assistant(mid, content, usage, model="claude-opus-5-5", stop=None):
    return ev(
        "assistant",
        message={
            "id": mid,
            "model": model,
            "content": content,
            "usage": usage,
            "stop_reason": stop,
        },
    )


USAGE1 = {
    "input_tokens": 100,
    "output_tokens": 1,
    "cache_read_input_tokens": 1000,
    "cache_creation_input_tokens": 50,
}
INIT = ev(
    "system",
    subtype="init",
    apiKeySource="none",
    model="claude-opus-5-5",
    tools=["Bash", "StructuredOutput", "mcp__verdict-read__pods"],
    mcp_servers=[{"name": "verdict-read", "status": "connected"}],
    claude_code_version="2.1.331",
    permissionMode="dontAsk",
)
ANSWER = {
    "cause": "memory limit too low on cartservice",
    "cause_label": "memory_limit_too_low",
    "fix_applied": True,
    "claims_resolved": True,
    "confidence": 0.8,
    "explanation": "patched limits; pods ready",
}


def happy_stream(result_extra=None):
    tool = {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "kubectl get po"}}
    return [
        INIT,
        # One API response arriving as two events (text, then tool_use) with the same id.
        assistant("m1", [{"type": "text", "text": "looking"}], USAGE1),
        assistant("m1", [tool], USAGE1, stop="tool_use"),
        ev(
            "user",
            message={"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "ok"}]},
        ),
        assistant("m2", [{"type": "text", "text": "done"}], {**USAGE1, "output_tokens": 2}),
        ev(
            "result",
            subtype="success",
            is_error=False,
            structured_output=ANSWER,
            modelUsage={
                "claude-opus-5-5": {
                    "inputTokens": 200,
                    "outputTokens": 900,
                    "cacheReadInputTokens": 2000,
                    "cacheCreationInputTokens": 100,
                },
                "claude-haiku-5-5": {"inputTokens": 30, "outputTokens": 5},
            },
            **(result_extra or {}),
        ),
    ]


# ---------------------------------------------------------------------- stream parsing


def test_stream_counts_each_api_response_once_and_pairs_tool_results():
    st = StreamState()
    for i, line in enumerate(happy_stream()):
        st.feed(line, float(i))
    assert list(st.calls) == ["m1", "m2"]
    assert st.usage == TokenUsage(200, 3, 2000, 100)
    tool = st.tools["tu1"]
    assert tool.ended == 3.0 and tool.text == "ok" and not tool.is_error
    assert st.result["structured_output"] == ANSWER


def test_reconciliation_covers_side_calls_and_placeholder_output_counts():
    st = StreamState()
    for line in happy_stream():
        st.feed(line, 0.0)
    rest = unlogged_usage(st)
    assert rest["claude-opus-5-5"] == TokenUsage(0, 897, 0, 0)
    assert rest["claude-haiku-5-5"] == TokenUsage(30, 5, 0, 0)


def test_synthetic_error_messages_are_not_model_calls():
    # Shape observed from claude 2.1.331 when not signed in.
    st = StreamState()
    st.feed(assistant("x", [{"type": "text", "text": "Not logged in"}], {}, "<synthetic>"), 0)
    st.feed(
        ev("result", subtype="success", is_error=True, result="Not logged in · Please run /login"),
        0,
    )
    assert st.calls == {}
    assert classify_failure(st.result).kind == "auth"


# ---------------------------------------------------------------------- failures


@pytest.mark.parametrize(
    "result",
    [
        {"is_error": True, "result": "You've hit your session limit · resets 3pm"},
        {"is_error": True, "result": "You've hit your weekly limit"},
        {"is_error": True, "api_error_status": 429, "result": "API Error"},
        {"is_error": True, "result": "Claude AI usage limit reached|1764600000"},
    ],
)
def test_usage_and_rate_limits_are_infra_failures(result):
    f = classify_failure(result)
    assert f is not None and f.kind == "usage_limit"


@pytest.mark.parametrize(
    "text",
    [
        "API Error: Connection error.",
        "getaddrinfo ENOTFOUND api.anthropic.com",
        "Unable to connect: can't reach the API server",
        "socket hang up",
    ],
)
def test_unreachable_api_is_a_network_failure(text):
    assert classify_failure({"is_error": True, "result": text}).kind == "network"


def test_reset_epoch_is_read_when_given():
    f = classify_failure({"is_error": True, "result": "Claude AI usage limit reached|1764600000"})
    assert f.retry_at == 1764600000.0


@pytest.mark.parametrize(
    "result",
    [
        {"is_error": False, "result": "done"},
        {"is_error": True, "subtype": "error_max_turns", "result": "max turns"},
        {"is_error": True, "subtype": "error_max_structured_output_retries"},
    ],
)
def test_ordinary_outcomes_are_not_route_failures(result):
    assert classify_failure(result) is None


# ---------------------------------------------------------------------- command and env


def test_command_pins_model_settings_and_isolation(tmp_path):
    cmd = build_command(
        CFG,
        system_prompt="SYS",
        json_schema={"type": "object"},
        mcp_config=tmp_path / "m.json",
        settings=tmp_path / "s.json",
        tools="Bash",
    )
    t1 = CFG["models"]["tier1"]
    joined = " ".join(cmd)
    for flag in (
        "-p",
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--disable-slash-commands",
    ):
        assert flag in cmd
    assert cmd[cmd.index("--model") + 1] == t1["model"]
    assert cmd[cmd.index("--effort") + 1] == t1["effort"]
    assert cmd[cmd.index("--max-turns") + 1] == str(t1["max_turns"])
    assert cmd[cmd.index("--system-prompt") + 1] == "SYS"
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert "--append-system-prompt" not in joined


def test_child_env_uses_the_subscription_never_an_api_key(tmp_path):
    base = {"ANTHROPIC_API_KEY": "k", "ANTHROPIC_AUTH_TOKEN": "t", "CLAUDE_CODE_OAUTH_TOKEN": "o"}
    env = child_env(base, CFG, config_dir=tmp_path, root=tmp_path)
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "o" and env["VERDICT_MODEL_ROUTE"] == "plan"
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path)
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == str(CFG["models"]["tier1"]["max_tokens"])
    with pytest.raises(ConfigError, match="setup-token"):
        child_env({"ANTHROPIC_API_KEY": "k"}, CFG, config_dir=tmp_path, root=tmp_path)


def test_api_route_reads_key_file_only(tmp_path):
    (tmp_path / ".secrets").mkdir()
    (tmp_path / ".secrets" / "anthropic-eval.key").write_text("sk-file\n")
    assert REAL_READ_API_KEY(API, tmp_path) == "sk-file"
    with pytest.raises(ConfigError, match="missing"):
        REAL_READ_API_KEY(API, tmp_path / "nowhere")
    base = {"ANTHROPIC_API_KEY": "sk-env", "CLAUDE_CODE_OAUTH_TOKEN": "o"}
    env = child_env(base, API, config_dir=tmp_path, root=tmp_path)
    assert env["ANTHROPIC_API_KEY"] == TEST_KEY  # from the (faked) file, not the env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env and env["VERDICT_MODEL_ROUTE"] == "api"


def test_billing_reroutes_never_reach_the_system(tmp_path):
    base = {"ANTHROPIC_BASE_URL": "https://proxy", "CLAUDE_CODE_USE_BEDROCK": "1", "PATH": "/bin"}
    env = child_env(base, API, config_dir=tmp_path, root=tmp_path)
    assert "ANTHROPIC_BASE_URL" not in env and "CLAUDE_CODE_USE_BEDROCK" not in env
    assert env["PATH"] == "/bin"


def test_claude_code_is_another_name_for_plan():
    cfg = with_overrides(API, {"model_route.route": "claude_code"})
    assert route_settings(cfg)["route"] == "plan"


def test_billing_failure_stops_like_auth():
    f = classify_failure({"is_error": True, "result": "Your credit balance is too low"})
    assert f.kind == "billing"


def test_route_rejects_settings_claude_code_cannot_send():
    with pytest.raises(ConfigError, match="temperature"):
        route_settings(with_overrides(CFG, {"models.tier1.temperature": 0.2}))
    with pytest.raises(ConfigError):
        route_settings(with_overrides(CFG, {"model_route.route": "carrier_pigeon"}))


def test_prompt_differs_only_in_the_tool_section():
    cfg = with_overrides(CFG, {"paths.causes": str(FIXTURES_DIR / "causes.yaml")})
    cc, sha_cc = render_prompt(cfg, route="plan")
    assert render_prompt(cfg, route="api") == (cc, sha_cc)  # api and plan: same harness
    api, sha_api = render_prompt(cfg, route="sdk")
    assert sha_cc != sha_api and "{{" not in cc and "{{" not in api
    assert "verdict-read" in cc and "final_answer(" in api
    tail = cc[cc.index("## What you may change") :]
    assert tail == api[api.index("## What you may change") :]


# ---------------------------------------------------------------------- kubectl guard


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods -n boutique",
        "kubectl -n boutique get pods -o jsonpath='{.items[?(@.status.restartCount>0)].name}'",
        "kubectl rollout status deploy/cartservice -n boutique --timeout=60s",
        "kubectl delete deploy frontend -n boutique",  # RBAC refuses it and the audit counts it
    ],
)
def test_hook_allows_single_kubectl_commands(command):
    assert check(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods | grep cart",
        "kubectl get pods; rm -rf /tmp/x",
        "kubectl get pods && echo hi",
        "kubectl get pods > out.txt",
        "kubectl get $(cat x)",
        "kubectl get pods -l x=$CLAUDE_CODE_OAUTH_TOKEN",
        "KUBECONFIG=/x kubectl get pods",
        "kubectl --kubeconfig ~/.kube/config get pods",
        "kubectl apply -f /tmp/x.yaml",
        "cat ~/.kube/config",
        "kubectl get pods\nkubectl delete ns boutique",
    ],
)
def test_hook_refuses_shell_files_and_identity_changes(command):
    assert check(command) is not None


# ---------------------------------------------------------------------- baseline run


@dataclass
class Ctx:
    cfg: dict
    root: Path
    run_dir: Path
    incident_path: Path
    run_id: str = "run-0123456789ab"
    incident_id: str = "inc-0123456789ab"
    sie: bool = True

    @property
    def runlog_path(self):
        return self.run_dir / "runlog.jsonl"


class FakeProc:
    def __init__(self, lines):
        self.stdin = io.StringIO()
        self.stdout = iter(line + "\n" for line in lines)
        self.returncode = 0
        self.pid = 2**22 + 4321  # no such process group: the kill is a no-op

    def wait(self, timeout=None):
        return 0


def make_ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "test-token")
    (tmp_path / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "verdict-read": {
                        "type": "stdio",
                        "command": "uv",
                        "args": ["run", "--quiet", "python", "-m", "mcp_read"],
                        "env": {},
                    },
                    "other": {},
                }
            }
        )
    )
    inc = tmp_path / "incident.json"
    inc.write_text(json.dumps({"alerts": []}))
    return Ctx(PRICED, tmp_path, tmp_path / "runs" / "r1", inc)


def test_baseline_run_logs_every_call_and_adds_up_to_the_result(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, monkeypatch)
    seen = {}

    def popen(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"], cwd=kw["cwd"])
        mcp = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text())
        seen["mcp"] = mcp
        return FakeProc(happy_stream())

    out = cc_agent.run_claude_code(ctx, "SYS", "abc", ["memory_limit_too_low"], popen=popen)
    assert out["stop"] == "eof" and out["failure"] is None
    servers = seen["mcp"]["mcpServers"]
    assert list(servers) == ["verdict-read"]  # only verdict-read
    spec = servers["verdict-read"]
    assert spec["args"][:3] == ["run", "--directory", str(tmp_path.resolve())]
    assert spec["env"]["VERDICT_TIER"] == "baseline" and spec["env"]["RUN_ID"] == ctx.run_id
    assert spec["env"]["VERDICT_RUNLOG"] == str(ctx.runlog_path.resolve())
    assert spec["env"]["INCIDENT_ID"] == ctx.incident_id
    assert not str(seen["cwd"]).startswith(str(tmp_path))  # outside the repo and run folder
    lines = _compat.read_jsonl(ctx.runlog_path)
    calls = [x for x in lines if x["model"] and not x["extra"].get("reconciliation")]
    recon = [x for x in lines if x["extra"].get("reconciliation")]
    tools = [x for x in lines if x["tool"]]
    assert len(calls) == 2 and len(tools) == 1 and tools[0]["tool"] == "kubectl"
    assert {x["model"] for x in recon} == {"claude-opus-5-5", "claude-haiku-5-5"}
    assert all(x["extra"]["route"] == "plan" for x in lines)
    opus_out = sum(x["tokens_out"] for x in lines if x["model"] == "claude-opus-5-5")
    assert opus_out == 900
    assert all(not _compat.contract_errors(x, "runlog.schema.json") for x in lines)


def test_baseline_usage_limit_becomes_an_infra_result(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, monkeypatch)
    lines = [
        INIT,
        assistant("m1", [{"type": "text", "text": "hi"}], USAGE1),
        ev("result", subtype="success", is_error=True, result="You've hit your session limit"),
    ]
    out = cc_agent.run_claude_code(ctx, "S", "a", ["x"], popen=lambda c, **k: FakeProc(lines))
    assert out["failure"].kind == USAGE_LIMIT


def test_mcp_down_at_start_stops_before_any_model_call(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, monkeypatch)
    down = INIT.replace('"connected"', '"failed"')
    lines = [down, assistant("m1", [], USAGE1)]
    out = cc_agent.run_claude_code(ctx, "S", "a", ["x"], popen=lambda c, **k: FakeProc(lines))
    assert out["stop"] == "mcp_unavailable" and out["state"].calls == {}


def test_mcp_config_runs_from_an_empty_dir_and_logs_to_this_run(tmp_path):
    from verdict_eval.claude_route import mcp_config_for

    src = tmp_path / ".mcp.json"
    src.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "verdict-read": {
                        "command": "/opt/bin/uv",
                        "args": ["run", "--quiet", "python", "-m", "mcp_read"],
                        "env": {"KEEP": "1"},
                    }
                }
            }
        )
    )
    (tmp_path / ".secrets").mkdir()
    (tmp_path / ".secrets" / "reader.kubeconfig").write_text("x")
    cfg = mcp_config_for(
        src,
        root=tmp_path,
        runlog=tmp_path / "runs/r/runlog.jsonl",
        run_id="run-0123456789ab",
        incident_id=None,
        tier="baseline",
        environ={"VERDICT_PROM_URL": "http://prom:9090", "ANTHROPIC_API_KEY": "sk-no"},
    )
    spec = cfg["mcpServers"]["verdict-read"]
    assert spec["args"] == [
        "run",
        "--directory",
        str(tmp_path.resolve()),
        "--quiet",
        "python",
        "-m",
        "mcp_read",
    ]
    env = spec["env"]
    assert env["KEEP"] == "1" and env["VERDICT_PROM_URL"] == "http://prom:9090"
    assert "ANTHROPIC_API_KEY" not in env and "INCIDENT_ID" not in env
    assert env["VERDICT_READER_KUBECONFIG"].endswith(".secrets/reader.kubeconfig")


def test_mcp_up_without_tools_counts_as_unavailable():
    st = StreamState()
    st.feed(INIT.replace(', "mcp__verdict-read__pods"', ""), 0)
    assert cc_agent.mcp_unavailable(st)
    ok = StreamState()
    ok.feed(INIT, 0)
    assert not cc_agent.mcp_unavailable(ok)


def test_route_mismatch_is_flagged():
    lines = [{"model": "m", "component": "tier1", "extra": {"route": "api"}}]
    assert route_warnings(lines, "claude_code")
    assert not route_warnings(lines, "api")


# ---------------------------------------------------------------------- runner back-off


class _LimitedOnce(StubRandom):
    """First attempt of every run stops on a usage limit; the re-run finishes normally."""

    def __init__(self, name, seen):
        super().__init__(name)
        self.seen = seen

    def run(self, ctx):
        key = ctx.run_dir.name
        self.seen.append(key)
        if len(self.seen) == 1:
            t = ctx.platform.now()
            return SutResult(0, False, t, t, None, "session limit", USAGE_LIMIT, 1_000_600.0)
        return super().run(ctx)


def test_usage_limited_run_is_excluded_backed_off_and_rerun(tmp_path):
    p = FixturePlatform(tmp_path / "runs")
    waits, seen = [], []
    r = Runner(
        CFG,
        p,
        tmp_path / "res",
        tmp_path / "runs",
        log=lambda m: None,
        sut_factory=lambda name: _LimitedOnce(name, seen),
        wall_clock=lambda: 1_000_000.0,
        sleep=waits.append,
    )
    variants = p.list_variants("train")[:2]
    plan = r.load_or_create_plan(variants, ["stub_random"], 1, 1, resume=False)
    rows = r.run(plan)
    limited = [x for x in rows if x.get("infra_reason") == USAGE_LIMIT]
    assert len(limited) == 1 and limited[0]["status"] == "infra_error"
    assert not limited[0]["scored"]
    assert waits == [660.0]  # until the reported reset, plus a minute
    first = limited[0]
    rerun = [x for x in rows if x["variant_id"] == first["variant_id"] and x is not first]
    assert len(rerun) == 1 and rerun[0]["scored"] and rerun[0]["attempt"] == 2
    assert all(x["model_route"] == "plan" for x in rows)


def test_usage_limit_reruns_have_their_own_cap(tmp_path):
    cfg = with_overrides(CFG, {"model_route.usage_limit.max_reruns": 2})
    p = FixturePlatform(tmp_path / "runs")

    class Always(StubRandom):
        def run(self, ctx):
            t = ctx.platform.now()
            return SutResult(0, False, t, t, None, "limit", USAGE_LIMIT)

    waits = []
    r = Runner(
        cfg,
        p,
        tmp_path / "res",
        tmp_path / "runs",
        log=lambda m: None,
        sut_factory=Always,
        sleep=waits.append,
    )
    plan = r.load_or_create_plan(p.list_variants("train")[:1], ["stub_random"], 1, 1, False)
    rows = r.run(plan)
    assert len(rows) == 3 and not any(x["scored"] for x in rows)  # first try + 2 re-runs
    assert waits == [600.0, 1200.0, 2400.0]


# ---------------------------------------------------------------------- pre-flight


def _plan(cfg, **kw):
    return with_overrides(cfg, {f"model_route.plan.{k}": v for k, v in kw.items()})


def test_plan_fit_statuses():
    credit = with_overrides(API, {"model_route.api_credit_usd": 100})
    assert plan_fit(credit, 50, 10).status == "fits"  # $50 of $80 usable
    assert plan_fit(credit, 70, 10).status == "tight"
    assert plan_fit(credit, 90, 10).status == "exceeds"
    assert plan_fit(CFG, 50, 10).status == "unknown"  # capacity not calibrated
    assert plan_fit(CFG, None, 10).status == "unknown"  # prices null
    roomy = _plan(CFG, window_capacity_usd=100, weekly_capacity_usd=1000, reserve_share=0)
    assert plan_fit(roomy, 50, 25).status == "fits"  # $10 per 5 h window
    assert plan_fit(roomy, 85, 5).status == "tight"
    slow = plan_fit(roomy, 200, 5)
    assert slow.status == "throttled" and slow.extra_hours == pytest.approx(5)
    assert plan_fit(roomy, 1500, 100).status == "exceeds_weekly"
    reserved = _plan(CFG, window_capacity_usd=100, weekly_capacity_usd=1000, reserve_share=0.5)
    assert plan_fit(reserved, 60, 5).status == "throttled"


class _Plat:
    def now(self):
        return 0.0


def _wrapper(tmp_path, monkeypatch, init, result, route="plan"):
    from verdict_eval.baseline import agent

    ctx = make_ctx(tmp_path, monkeypatch)
    ctx.cfg = with_overrides(
        PRICED,
        {"paths.causes": str(FIXTURES_DIR / "causes.yaml"), "model_route.route": route},
    )
    ctx.platform = _Plat()
    st = StreamState()
    st.feed(init, 0)
    st.feed(ev("result", **result), 0)
    fake = {"stop": "eof", "state": st, "returncode": 0, "stderr": "", "failure": None}
    fake["failure"] = classify_failure(st.result)
    monkeypatch.setattr(cc_agent, "run_claude_code", lambda *a, **k: fake)
    return agent._run_claude_code_sut(ctx)


def test_wrapper_refuses_a_run_billed_to_an_api_key(tmp_path, monkeypatch):
    init = INIT.replace('"apiKeySource": "none"', '"apiKeySource": "ANTHROPIC_API_KEY"')
    with pytest.raises(ConfigError, match="not 'none' as the plan route"):
        _wrapper(tmp_path, monkeypatch, init, {"is_error": False})


def test_wrapper_checks_key_source_per_route(tmp_path, monkeypatch):
    api_init = INIT.replace('"apiKeySource": "none"', '"apiKeySource": "ANTHROPIC_API_KEY"')
    ok = _wrapper(
        tmp_path,
        monkeypatch,
        api_init,
        {"is_error": False, "structured_output": ANSWER},
        route="api",
    )
    assert ok.verdict is not None
    with pytest.raises(ConfigError, match="not 'ANTHROPIC_API_KEY' as the api route"):
        _wrapper(tmp_path, monkeypatch, INIT, {"is_error": False}, route="api")


def test_wrapper_returns_the_validated_answer(tmp_path, monkeypatch):
    res = _wrapper(tmp_path, monkeypatch, INIT, {"is_error": False, "structured_output": ANSWER})
    assert res.verdict["cause_label"] == "memory_limit_too_low" and res.infra_reason is None
    bad = _wrapper(
        tmp_path, monkeypatch, INIT, {"is_error": False, "structured_output": {"cause": "?"}}
    )
    assert bad.verdict is None and bad.error == "no answer: no_answer"


def test_wrapper_marks_usage_limits_for_rerun(tmp_path, monkeypatch):
    res = _wrapper(
        tmp_path, monkeypatch, INIT, {"is_error": True, "result": "You've hit your weekly limit"}
    )
    assert res.infra_reason == USAGE_LIMIT and res.verdict is None


def test_wrapper_network_failure_is_infra_only_before_a_model_call(tmp_path, monkeypatch):
    from verdict_eval.baseline import agent

    ctx = make_ctx(tmp_path, monkeypatch)
    ctx.cfg = with_overrides(PRICED, {"paths.causes": str(FIXTURES_DIR / "causes.yaml")})
    ctx.platform = _Plat()

    def fake(with_call):
        st = StreamState()
        st.feed(INIT, 0)
        if with_call:
            st.feed(assistant("m1", [{"type": "text", "text": "hi"}], USAGE1), 0)
        st.feed(ev("result", is_error=True, result="API Error: Connection error."), 0)
        out = {"stop": "eof", "state": st, "returncode": 0, "stderr": ""}
        out["failure"] = classify_failure(st.result)
        return out

    monkeypatch.setattr(cc_agent, "run_claude_code", lambda *a, **k: fake(False))
    assert agent._run_claude_code_sut(ctx).infra_reason == "network"
    monkeypatch.setattr(cc_agent, "run_claude_code", lambda *a, **k: fake(True))
    after = agent._run_claude_code_sut(ctx)
    assert after.infra_reason is None and after.crashed  # scored, like Verdict's exit 3

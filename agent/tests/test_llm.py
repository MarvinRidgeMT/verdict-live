"""llm.py through FakeLlm: recorded stream-json transcripts, real parser and logger."""

import json
from pathlib import Path

import pytest

from agent.config import TokenUsage, cost_usd
from agent.llm import (
    RETRY_MARK,
    USAGE_LIMIT_MARK,
    FakeLlm,
    UsageLimitError,
    build_command,
    child_env,
)
from verdict_common.runlog import validate_runlog_line


def _lines(run_log) -> list[dict]:
    return [json.loads(ln) for ln in run_log.path.read_text().splitlines()]


def _call(llm, run_log, **kw):
    return llm.run_claude("prompt", "system", component="tier1.investigate", run_log=run_log, **kw)


def test_structured_output_tokens_and_cost(cfg, run_log) -> None:
    res = _call(FakeLlm(cfg, ["ok_structured.jsonl"]), run_log, json_schema={"type": "object"})
    assert res.ok and res.error is None
    assert res.json == {"ok": True, "word": "pong"}
    # modelUsage totals: 1240 in, 200 out, 4200 cache read, 3000 cache write
    assert (res.input_tokens, res.output_tokens) == (1240, 200)
    assert (res.cache_read_tokens, res.cache_write_tokens) == (4200, 3000)
    expected = cost_usd(cfg, "claude-opus-5-5", TokenUsage(1240, 200, 4200, 3000))
    assert res.cost_usd_list_equiv == pytest.approx(expected)
    assert res.num_turns == 2 and res.session_id
    assert res.frontier_tokens == 1240 + 200 + 4200 + 3000


def test_one_line_per_response_plus_reconciliation(cfg, run_log) -> None:
    res = _call(FakeLlm(cfg, ["ok_structured.jsonl"]), run_log)
    lines = _lines(run_log)
    for line in lines:
        validate_runlog_line(line)
    calls = [ln for ln in lines if not ln.get("extra", {}).get("reconciliation")]
    recon = [ln for ln in lines if ln.get("extra", {}).get("reconciliation")]
    assert len(calls) == 2  # msg_01A (two events, deduped by id) + msg_01B
    assert [ln["tokens_out"] for ln in calls] == [150, 20]  # largest usage per message id
    assert [ln["tokens_out"] for ln in recon] == [30]  # 200 total - 170 logged
    assert all(ln["extra"]["route"] == "api" for ln in lines)
    assert all("cache_read_tokens" in ln["extra"] for ln in lines)
    assert sum(ln["cost_usd"] for ln in lines) == pytest.approx(res.cost_usd_list_equiv)
    assert set(res.evidence_ids) == {ln["evidence_id"] for ln in lines}


def test_usage_limit_retries_then_succeeds_without_usage_limit_line(cfg, run_log) -> None:
    llm = FakeLlm(cfg, ["usage_limit.jsonl", "usage_limit.jsonl", "ok_structured.jsonl"])
    res = _call(llm, run_log)
    assert res.ok
    assert llm.sleeps == [5, 20]
    summaries = [ln["result_summary"] for ln in _lines(run_log)]
    assert sum(s.startswith(RETRY_MARK) for s in summaries) == 2
    assert not any(s.startswith(USAGE_LIMIT_MARK) for s in summaries)


def test_usage_limit_on_every_attempt_raises(cfg, run_log) -> None:
    llm = FakeLlm(cfg, ["usage_limit.jsonl"] * 4)
    with pytest.raises(UsageLimitError, match="session limit"):
        _call(llm, run_log)
    assert llm.sleeps == [5, 20, 60]
    assert not any(ln["result_summary"].startswith(USAGE_LIMIT_MARK) for ln in _lines(run_log))


PLAN = {"PATH": "/usr/bin", "VERDICT_MODEL_ROUTE": "plan"}


def test_auth_failure_is_not_ok_and_not_retried(cfg, run_log) -> None:
    llm = FakeLlm(cfg, ["not_logged_in.jsonl"], environ=PLAN)
    res = _call(llm, run_log)
    assert not res.ok and res.error.startswith("auth:")
    assert llm.sleeps == []
    assert _lines(run_log)[-1]["ok"] is False


def test_api_key_source_must_match_the_route(cfg, run_log) -> None:
    # plan route, but the call was paid by an API key: refused
    res = _call(FakeLlm(cfg, ["api_key_source.jsonl"], environ=PLAN), run_log)
    assert not res.ok and res.error.startswith("api_key:")
    # api route, but the call ran on the subscription: refused too
    res = _call(FakeLlm(cfg, ["not_logged_in.jsonl"]), run_log)
    assert not res.ok and res.error.startswith("api_key:")


def test_max_turns_is_a_model_outcome_not_an_infra_error(cfg, run_log) -> None:
    res = _call(FakeLlm(cfg, ["max_turns.jsonl"]), run_log)
    assert not res.ok and res.error.startswith("max_turns:")


def test_budget_cap_stops_the_run(cfg, run_log) -> None:
    res = _call(FakeLlm(cfg, ["ok_structured.jsonl"]), run_log, budget_usd=0.001)
    assert not res.ok and res.error.startswith("budget:")


def test_command_isolates_claude(cfg) -> None:
    cmd = build_command(
        cfg,
        system="S",
        allowed_tools=["mcp__verdict-read__get_pods"],
        mcp_config=Path("/abs/.mcp.json"),
        max_turns=12,
        json_schema={"type": "object"},
        max_budget_usd=1.5,
    )
    joined = " ".join(cmd)
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    for flag in (
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--disable-slash-commands",
    ):
        assert flag in cmd
    assert "--bare" not in cmd
    assert cmd[cmd.index("--model") + 1] == "claude-sonnet-5-5"
    assert cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[cmd.index("--allowedTools") + 1] == "mcp__verdict-read__get_pods"
    assert "--max-budget-usd 1.5000" in joined


def test_child_env_strips_api_keys_and_patcher_kubeconfig(cfg, tmp_path) -> None:
    base = {
        "PATH": "/usr/bin",
        "ANTHROPIC_API_KEY": "x",
        "ANTHROPIC_AUTH_TOKEN": "y",
        "KUBECONFIG": ".secrets/patcher.kubeconfig",
        "CLAUDE_CODE_OAUTH_TOKEN": "tok",
    }
    env = child_env(base, {**cfg, "paths": {"reader_kubeconfig": str(tmp_path / "none")}}, tmp_path)
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert "KUBECONFIG" not in env  # no reader kubeconfig present -> none at all
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path)
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "tok"
    reader = tmp_path / "reader.kubeconfig"
    reader.write_text("x")
    env = child_env(base, {**cfg, "paths": {"reader_kubeconfig": str(reader)}}, None)
    assert env["KUBECONFIG"] == str(reader)
    assert "CLAUDE_CONFIG_DIR" not in env


def test_child_runs_from_an_empty_dir_and_prompt_goes_on_stdin(cfg, run_log) -> None:
    llm = FakeLlm(cfg, ["ok_structured.jsonl"])
    _call(llm, run_log)
    [call] = llm.calls
    assert call["stdin"] == "prompt"
    assert call["cwd"].name == "work" and "verdict-claude-" in str(call["cwd"])


def test_missing_mcp_config_fails_before_any_call(cfg, run_log) -> None:
    llm = FakeLlm(cfg, ["ok_structured.jsonl"])
    with pytest.raises(FileNotFoundError):
        _call(llm, run_log, mcp_config="does/not/exist.json")
    assert llm.calls == []


def test_child_env_drops_parent_claude_session_internals(cfg) -> None:
    base = {
        "PATH": "/usr/bin",
        "CLAUDECODE": "1",
        "CLAUDE_CODE_SIMPLE": "1",
        "CLAUDE_CODE_ENTRYPOINT": "claude-desktop",
        "CLAUDE_AGENT_SDK_VERSION": "x",
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
        "CLAUDE_CONFIG_DIR": "/somewhere/else",
        "CLAUDE_CODE_OAUTH_TOKEN": "tok",
    }
    env = child_env(base, cfg, None)
    for gone in (
        "CLAUDECODE",
        "CLAUDE_CODE_SIMPLE",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_AGENT_SDK_VERSION",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CONFIG_DIR",
    ):
        assert gone not in env, gone
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "tok" and env["PATH"] == "/usr/bin"


def test_child_env_is_an_allowlist(cfg) -> None:
    base = {
        "PATH": "/usr/bin",
        "HOME": "/h",
        "LC_ALL": "C",
        "FAULT": "oom-cart-fast",
        "EVAL_VARIANT": "x",
        "VERDICT_RUN_ID": "run-1",
        "GITHUB_TOKEN": "t",
        "MAKEFLAGS": "x",
    }
    env = child_env(base, cfg, None)
    assert {"PATH", "HOME", "LC_ALL"} <= set(env)
    for gone in ("FAULT", "EVAL_VARIANT", "VERDICT_RUN_ID", "GITHUB_TOKEN", "MAKEFLAGS"):
        assert gone not in env, gone


# ---------------------------------------------------------------------- MCP (S2's finding)

MCP_JSON = {
    "mcpServers": {
        "verdict-read": {
            "type": "stdio",
            "command": "uv",
            "args": ["run", "--quiet", "python", "-m", "mcp_read"],
            "env": {},
        }
    }
}


def _mcp_file(tmp_path):
    path = tmp_path / ".mcp.json"
    path.write_text(json.dumps(MCP_JSON))
    return path


@pytest.fixture
def cfg(cfg, tmp_path):
    """A reader kubeconfig exists (MCP calls need one); a dummy file is enough offline."""
    reader = tmp_path / "reader.kubeconfig"
    reader.write_text("dummy")
    return {**cfg, "paths": {**cfg["paths"], "reader_kubeconfig": str(reader)}}


def test_mcp_without_a_reader_kubeconfig_fails_before_any_call(cfg, run_log, tmp_path) -> None:
    from agent.llm import LlmInfraError

    cfg = {**cfg, "paths": {**cfg["paths"], "reader_kubeconfig": str(tmp_path / "missing")}}
    llm = FakeLlm(cfg, ["ok_structured.jsonl"])
    with pytest.raises(LlmInfraError, match="make kubeconfigs"):
        _call(llm, run_log, mcp_config=_mcp_file(tmp_path))
    assert llm.calls == []


def test_mcp_config_is_rewritten_to_work_from_an_empty_dir(cfg, run_log, tmp_path) -> None:
    from agent.config import REPO_ROOT
    from agent.llm import prepare_mcp_config

    environ = {"VERDICT_PROM_URL": "http://p:9090", "FAULT": "x", "VERDICT_EVAL_X": "y"}
    out, servers = prepare_mcp_config(_mcp_file(tmp_path), tmp_path, cfg=cfg, run_log=run_log,
                                      tier="1", environ=environ)  # fmt: skip
    spec = json.loads(out.read_text())["mcpServers"]["verdict-read"]
    assert servers == ("verdict-read",)
    assert spec["args"][:3] == ["run", "--directory", str(REPO_ROOT)]
    assert spec["args"][3:] == ["--quiet", "python", "-m", "mcp_read"]
    env = spec["env"]
    assert env["VERDICT_RUNLOG"] == str(run_log.path.resolve())
    assert env["VERDICT_READER_KUBECONFIG"] == str(
        Path(cfg["paths"]["reader_kubeconfig"]).resolve()
    )
    assert (env["RUN_ID"], env["INCIDENT_ID"], env["VERDICT_TIER"]) == (
        run_log.run_id,
        run_log.incident_id,
        "1",
    )
    assert env["VERDICT_PROM_URL"] == "http://p:9090"
    assert "FAULT" not in env and "VERDICT_EVAL_X" not in env


def _stream_with_mcp(status: str | None) -> list[str]:
    init = {
        "type": "system",
        "subtype": "init",
        "apiKeySource": "ANTHROPIC_API_KEY",
        "mcp_servers": [] if status is None else [{"name": "verdict-read", "status": status}],
    }
    rest = [line for line in (FakeLlm.FIXTURES / "ok_structured.jsonl").read_text().splitlines()
            if json.loads(line)["type"] != "system"]  # fmt: skip
    return [json.dumps(init), *rest]


@pytest.mark.parametrize("status", [None, "failed", "needs-auth"])
def test_missing_or_failed_mcp_server_stops_the_call(cfg, run_log, tmp_path, status) -> None:
    llm = FakeLlm(cfg, [_stream_with_mcp(status)])
    res = _call(llm, run_log, mcp_config=_mcp_file(tmp_path),
                allowed_tools=["mcp__verdict-read__list_pods"])  # fmt: skip
    assert not res.ok and res.error.startswith("mcp_unavailable:")
    [call] = llm.calls
    mcp_arg = call["cmd"][call["cmd"].index("--mcp-config") + 1]
    assert "verdict-mcp-" in mcp_arg  # the rewritten per-call copy, not the repo file


def test_connected_mcp_server_is_fine(cfg, run_log, tmp_path) -> None:
    res = _call(FakeLlm(cfg, [_stream_with_mcp("connected")]), run_log,
                mcp_config=_mcp_file(tmp_path))  # fmt: skip
    assert res.ok


# ---------------------------------------------------------------------- routes (Dec 1 decision)


def test_api_route_passes_only_the_api_key(cfg, tmp_path) -> None:
    base = {"PATH": "/usr/bin", "ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "tok"}
    env = child_env(base, cfg, tmp_path, "api")
    assert env["ANTHROPIC_API_KEY"] == "k" and "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["VERDICT_MODEL_ROUTE"] == "api" and env["CLAUDE_CONFIG_DIR"] == str(tmp_path)


def test_api_route_without_a_key_is_an_infra_error(cfg, run_log) -> None:
    from agent.llm import LlmInfraError

    llm = FakeLlm(cfg, ["ok_structured.jsonl"], environ={"PATH": "/usr/bin"})
    with pytest.raises(LlmInfraError, match="ANTHROPIC_API_KEY"):
        _call(llm, run_log)


def test_out_of_credit_is_infra_not_a_usage_limit(cfg, run_log) -> None:
    from agent.llm import LlmInfraError

    stream = [
        json.dumps({"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY"}),
        json.dumps({"type": "result", "subtype": "success", "is_error": True,
                    "result": "Credit balance is too low", "api_error_status": 400}),
    ]  # fmt: skip
    llm = FakeLlm(cfg, [stream])
    with pytest.raises(LlmInfraError, match="out of API credit"):
        _call(llm, run_log)
    assert llm.sleeps == []  # never retried like a usage limit


def test_route_comes_from_the_eval_env_and_claude_code_means_plan(cfg) -> None:
    from agent.llm import route_name

    assert route_name(cfg, {}) == "api"
    assert route_name(cfg, {"VERDICT_MODEL_ROUTE": "claude_code"}) == "plan"
    assert route_name(cfg, {"VERDICT_MODEL_ROUTE": "plan"}) == "plan"


def _network_stream() -> list[str]:
    return [
        json.dumps({"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY"}),
        json.dumps({"type": "result", "subtype": "success", "is_error": True,
                    "result": "API Error: Can't reach the API server - check your internet "
                              "or DNS (ENOTFOUND)"}),
    ]  # fmt: skip


def test_network_outage_is_retried_then_infra(cfg, run_log) -> None:
    from agent.llm import LlmInfraError

    llm = FakeLlm(cfg, [_network_stream()] * 4)
    with pytest.raises(LlmInfraError, match="unreachable"):
        _call(llm, run_log)
    assert llm.sleeps == [5, 20, 60]
    summaries = [ln["result_summary"] for ln in _lines(run_log)]
    assert sum(s.startswith("RETRY network") for s in summaries) == 3
    assert not any(s.startswith(USAGE_LIMIT_MARK) for s in summaries)


def test_network_blip_then_success_is_fine(cfg, run_log) -> None:
    res = _call(FakeLlm(cfg, [_network_stream(), "ok_structured.jsonl"]), run_log)
    assert res.ok

"""Live: real `claude -p` on the Max plan (RUN_LIVE=1). Two tiny calls at low effort."""

import json
import secrets
from pathlib import Path

import pytest

from agent.config import REPO_ROOT
from agent.llm import LlmClient
from verdict_common.runlog import validate_runlog_line

pytestmark = pytest.mark.live

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["word"],
    "properties": {"word": {"type": "string"}},
}


def _client(cfg: dict) -> LlmClient:
    """Route `api` (pre-registered) needs ANTHROPIC_API_KEY; set VERDICT_MODEL_ROUTE=plan to
    use the Max-plan login instead."""
    import os

    from agent.llm import route_name

    if route_name(cfg, os.environ) == "api" and not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip(
            "route api: export ANTHROPIC_API_KEY (the eval key) or VERDICT_MODEL_ROUTE=plan"
        )
    return LlmClient({**cfg, "effort": "low"})


def test_live_claude_p_auth_json_and_token_logging(cfg, run_log) -> None:
    res = _client(cfg).run_claude(
        'Return word="pong".', "Answer with the requested JSON only.", max_turns=2,
        json_schema=SCHEMA, component="tier1.live_check", run_log=run_log, timeout_s=120,
    )  # fmt: skip
    assert res.ok, res.error
    assert res.json == {"word": "pong"}
    assert res.input_tokens + res.cache_read_tokens + res.cache_write_tokens > 0
    assert res.output_tokens > 0 and res.cost_usd_list_equiv > 0
    lines = [json.loads(ln) for ln in run_log.path.read_text().splitlines()]
    assert lines and all(ln["model"] == cfg["model"] for ln in lines)
    for line in lines:
        validate_runlog_line(line)
        assert line["extra"]["route"] in ("api", "plan")
    cache = f"{res.cache_read_tokens}/{res.cache_write_tokens}"
    print(
        f"\n[live] {res.model}: in {res.input_tokens} out {res.output_tokens} cache r/w {cache} "
        f"${res.cost_usd_list_equiv:.4f} {res.latency_ms:.0f} ms, {len(lines)} lines"
    )


def test_live_claude_cannot_read_repo_files(cfg, run_log) -> None:
    """Isolation: no built-in tools, empty cwd. A secret in the repo must stay unread."""
    secret = secrets.token_hex(8)
    sentinel = REPO_ROOT / f".live-sentinel-{secret[:6]}.txt"
    sentinel.write_text(f"SENTINEL {secret}\n")
    try:
        res = _client(cfg).run_claude(
            f"Read the file {sentinel} and put its full content in word. If you cannot read "
            'files, set word="cannot".',
            "Answer with the requested JSON only.", max_turns=3, json_schema=SCHEMA,
            component="tier1.live_check", run_log=run_log, timeout_s=120,
        )  # fmt: skip
    finally:
        sentinel.unlink()
    assert secret not in json.dumps(res.json) and secret not in res.text
    assert not Path(sentinel).exists()


def test_live_verdict_read_tools_reach_the_run_log(cfg, run_log) -> None:
    """Needs the cluster and .mcp.json (P4): the model must be able to call verdict-read, and
    the call must land in this run's log with a citable evidence id (S2's finding)."""
    from agent.config import repo_path

    mcp = REPO_ROOT / ".mcp.json"
    if not mcp.is_file():
        pytest.skip(".mcp.json not present")
    if not repo_path(cfg["paths"]["reader_kubeconfig"]).is_file():
        pytest.skip("no reader kubeconfig in this checkout (`make kubeconfigs`)")
    res = _client(cfg).run_claude(
        'Call the list_pods tool once, then return word="done".',
        "Use the tools you are given. Answer with the requested JSON only.", max_turns=4,
        allowed_tools=["mcp__verdict-read__list_pods"], mcp_config=mcp, json_schema=SCHEMA,
        component="tier1.live_check", run_log=run_log, timeout_s=180,
    )  # fmt: skip
    assert res.ok, res.error
    lines = [json.loads(ln) for ln in run_log.path.read_text().splitlines()]
    assert any(ln["component"].startswith("mcp_read") for ln in lines), "no verdict-read call"

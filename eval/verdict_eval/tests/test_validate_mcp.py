"""validate's MCP check calls mcp_config_for the way a run does (it used to crash)."""

import json

from verdict_eval import __main__ as cli


def _cfg(tmp_path, route, mcp_text):
    mcp = tmp_path / ".mcp.json"
    mcp.write_text(mcp_text)
    return {"paths": {"mcp_config": str(mcp)}, "model_route": {"route": route}}


def test_claude_code_route_with_server_entry_has_no_problems(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "route_settings", lambda cfg: {"route": "claude_code"})
    spec = {
        "mcpServers": {
            "verdict-read": {"command": "uv", "args": ["run", "python", "-m", "mcp_read"]}
        }
    }
    cfg = _cfg(tmp_path, "claude_code", json.dumps(spec))
    assert cli._mcp_problems(cfg) == []


def test_missing_server_entry_is_reported_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "route_settings", lambda cfg: {"route": "claude_code"})
    cfg = _cfg(tmp_path, "claude_code", json.dumps({"mcpServers": {}}))
    problems = cli._mcp_problems(cfg)
    assert len(problems) == 1 and "verdict-read" in problems[0]

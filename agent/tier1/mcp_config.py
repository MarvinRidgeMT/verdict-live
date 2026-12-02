"""A per-run MCP config for verdict-read that works from `claude -p`'s empty working dir.

S0 runs every `claude -p` call from a fresh empty temp dir (isolation). The repo's `.mcp.json`
starts verdict-read with `uv run python -m mcp_read`, which only works from the repo, so in the
live gate (2026-12-02) the server never started and the model investigated without tools.
This writes `<run dir>/tier1-mcp.json`: the same servers, with `uv run --directory <repo>` and
an explicit env (absolute reader kubeconfig; the run's log, run id and incident id, so every
tool call lands in this run's log as citable evidence).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

FILENAME = "tier1-mcp.json"


def _server(spec: Mapping[str, Any], repo_root: Path, env: dict[str, str]) -> dict[str, Any]:
    out = dict(spec)
    args = list(spec.get("args") or [])
    if Path(str(spec.get("command", ""))).name == "uv" and args[:1] == ["run"]:
        args = ["run", "--directory", str(repo_root), *args[1:]]
    out["args"] = args
    out["env"] = {**dict(spec.get("env") or {}), **env}
    return out


def write_run_mcp_config(
    source: Path,
    repo_root: Path,
    run_dir: Path,
    *,
    runlog: Path,
    run_id: str,
    incident_id: str,
    reader_kubeconfig: Path,
) -> Path:
    doc = json.loads(source.read_text(encoding="utf-8"))
    env = {
        "VERDICT_READER_KUBECONFIG": str(reader_kubeconfig.absolute()),
        "VERDICT_RUNLOG": str(runlog.absolute()),
        "RUN_ID": run_id,
        "INCIDENT_ID": incident_id,
        "VERDICT_TIER": "1",
    }
    servers = {
        name: _server(spec, repo_root.absolute(), env)
        for name, spec in (doc.get("mcpServers") or {}).items()
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / FILENAME
    path.write_text(json.dumps({"mcpServers": servers}, indent=1) + "\n", encoding="utf-8")
    return path


def reader_kubeconfig(config: Mapping[str, Any], repo_root: Path) -> Path:
    """An absolute `paths.reader_kubeconfig` in the agent config wins (tests pin a missing one);
    else $VERDICT_READER_KUBECONFIG; else the repo-relative default."""
    configured = Path(
        (config.get("paths") or {}).get("reader_kubeconfig", ".secrets/reader.kubeconfig")
    )
    if configured.is_absolute():
        return configured
    env = os.environ.get("VERDICT_READER_KUBECONFIG")
    return Path(env) if env else repo_root / configured

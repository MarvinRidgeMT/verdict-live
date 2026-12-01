import os
import sys
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SPEC_TOOLS = {
    "list_pods",
    "get_resource",
    "get_events",
    "get_logs",
    "prom_query",
    "prom_instant",
    "jaeger_search",
    "jaeger_trace",
    "git_log",
    "git_show",
    "git_diff_live",
}
FAKE_SERVER = Path(__file__).with_name("fake_server.py")


def calls(shas):
    return {
        "list_pods": {},
        "get_resource": {"kind": "Deployment", "name": "cartservice"},
        "get_events": {"since_minutes": 30},
        "get_logs": {"pod": "cartservice-5c9d8f7b6-xk2lp", "previous": True, "tail": 20},
        "prom_query": {"promql": "sum by (service_name) (rate(x[5m]))", "minutes": 15},
        "prom_instant": {"promql": "up"},
        "jaeger_search": {"service": "frontend", "limit": 3},
        "jaeger_trace": {"trace_id": f"{1:032x}"},
        "git_log": {"since_minutes": 240},
        "git_show": {"sha": shas["decoy"]},
        "git_diff_live": {"kind": "Deployment", "name": "cartservice"},
    }


def test_stdio_lists_and_calls_every_tool(git_repo, isolated_runs):
    (git_repo.path.parent / "shas.txt").write_text(
        "\n".join(f"{k}={v}" for k, v in git_repo.shas.items())
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(FAKE_SERVER), str(git_repo.path)],
        env={
            **os.environ,
            "VERDICT_RUNS_DIR": str(isolated_runs),
            "INCIDENT_ID": "inc-0123456789ab",
        },
    )

    async def run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            assert {tool.name for tool in listed.tools} == SPEC_TOOLS
            assert all(tool.description for tool in listed.tools)
            results = {}
            for name, args in calls(git_repo.shas).items():
                result = await session.call_tool(name, args)
                results[name] = (result.isError, result.content[0].text)
            return results

    results = anyio.run(run)
    for name, (is_error, text) in results.items():
        assert not is_error, name
        assert text.startswith("evidence_id: ev-"), name
        assert "\nerror:" not in text, (name, text[:300])
    log = (isolated_runs / "inc-0123456789ab" / "runlog.jsonl").read_text().splitlines()
    assert len(log) == len(SPEC_TOOLS)


def test_real_entrypoint_refuses_without_reader_kubeconfig(tmp_path):
    import subprocess

    proc = subprocess.run(
        [sys.executable, "-m", "mcp_read"],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "VERDICT_READER_KUBECONFIG": str(tmp_path / "missing")},
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 2
    assert "reader kubeconfig not found" in proc.stderr and proc.stdout == ""

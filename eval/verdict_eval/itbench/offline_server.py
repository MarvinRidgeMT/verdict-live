"""The unchanged verdict-read MCP server, served from an ITBench snapshot.

``build_server`` from ``mcp_read.server`` is reused as is: same tool names, signatures,
docstrings, output caps, evidence ids and run-log lines. Only the backends differ, and the clock
is frozen at the snapshot's end so "the last N minutes" means the minutes before the incident
snapshot was taken.
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from mcp_read import tools as t
from mcp_read.server import build_server
from mcp_read.timeutil import frozen_clock
from verdict_eval.itbench.offline_jaeger import NoGit, SnapshotJaeger
from verdict_eval.itbench.offline_kube import SnapshotKube
from verdict_eval.itbench.offline_prom import SnapshotProm
from verdict_eval.itbench.snapshot import Snapshot


def offline_backends(snap: Snapshot) -> t.Backends:
    kube = SnapshotKube(snap)
    return t.Backends(
        kube=kube,
        prom=SnapshotProm(snap),
        jaeger=SnapshotJaeger(snap),
        git=NoGit(),
        default_namespace=snap.namespace,
        extra={"log_note": kube.log_note},
    )


def build_offline_server(snap: Snapshot, **fastmcp_kwargs: Any) -> FastMCP:
    return build_server(offline_backends(snap), **fastmcp_kwargs)


def serve(snap: Snapshot, transport: str = "stdio", **fastmcp_kwargs: Any) -> None:
    """Run the server until the client disconnects, with the clock at the snapshot's end."""
    with frozen_clock(snap.end):
        build_offline_server(snap, **fastmcp_kwargs).run(transport)

"""verdict-write: proposal-only tools that only ever create gated records."""

import asyncio
import json
import subprocess

import pytest

from agent import gate as seam
from agent.gate import guard_adapter, mcp_write
from agent.gate import proposal as records
from agent.gate import reasons as R
from agent.gate.testkit import RAISE_CART_MEMORY

INC = "inc-3f9a1c0b7e2d"
EV = "ev-aaaaaaaaaaaa"


@pytest.fixture
def session(tmp_path, repo):
    incident = {
        "incident_id": INC,
        "pods": [
            {
                "namespace": "boutique",
                "name": "cartservice-6b7d9c8f5-x2k4q",
                "owner": {"kind": "ReplicaSet", "name": "cartservice-6b7d9c8f5"},
            }
        ],
    }
    (tmp_path / "incident.json").write_text(json.dumps(incident))
    s = mcp_write.Session(
        {
            "VERDICT_INCIDENT": str(tmp_path / "incident.json"),
            "VERDICT_RUN_DIR": str(tmp_path / "run"),
            "RUN_ID": "run-0123456789ab",
        }
    )
    calls = []

    def runner(argv, stdin):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    s.deps = seam.GateDeps(
        guard=lambda _: guard_adapter.GuardResult(R.ALLOW, None), dry_runner=runner, repo=repo
    )
    s.kubectl_calls = calls
    return s


def test_propose_patch_creates_a_gated_record_and_changes_nothing(session, diff_of):
    out = session.propose_patch(
        INC, diff_of(RAISE_CART_MEMORY), "OOMKilled (ev-aaaaaaaaaaaa)", [EV]
    )
    assert out["decision"] == R.ALLOW and out["proposal_id"]
    rec = records.ProposalStore(session.run_dir).load(out["proposal_id"])
    assert rec.gate_decision["decision"] == R.ALLOW and rec.approval is None
    assert all("--dry-run=server" in argv for argv in session.kubectl_calls)


def test_other_incident_and_bad_input_are_refused(session, diff_of):
    assert session.propose_patch("inc-000000000000", "d", "r", [])["error"]
    assert session.propose_patch(INC, "", "r", [])["decision"] == R.BLOCK
    assert session.propose_resync(INC, "Secret", "x")["decision"] == R.BLOCK
    assert session.propose_resync(INC, "Deployment", "--all")["decision"] == R.BLOCK
    assert not (session.run_dir / "proposals").exists()


def test_propose_resync_of_target_goes_through_the_gate(session):
    out = session.propose_resync(INC, "Deployment", "cartservice")
    assert out["decision"] == R.ALLOW
    assert session.propose_resync(INC, "Deployment", "frontend")["reasons"] == [R.OUT_OF_SCOPE]


def test_scope_is_not_widened_by_the_caller(session, diff_of):
    edits = {"platform/manifests/boutique/frontend.yaml": ("memory: 128Mi", "memory: 192Mi")}
    out = session.propose_patch(INC, diff_of(edits), "frontend too (ev-aaaaaaaaaaaa)", [EV])
    assert out["decision"] == R.BLOCK and out["reasons"] == [R.OUT_OF_SCOPE]


def test_server_lists_exactly_the_two_proposal_tools(session):
    server = mcp_write.build_server(session)
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == ["propose_patch", "propose_resync"]

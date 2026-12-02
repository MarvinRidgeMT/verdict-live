"""Tier 0 never calls a frontier model: statically (imports) and at runtime (every fixture)."""

import ast
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest
from tier0_builders import INC, RUN

AGENT = Path(__file__).resolve().parents[2]
TIER0_FILES = [AGENT / "route.py", *sorted((AGENT / "tier0").glob("*.py"))]
FORBIDDEN_MODULES = ("agent.llm", "anthropic", "claude_agent_sdk", "openai", "agent.tier1")


def _imports(path):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
            yield from (f"{node.module}.{a.name}" for a in node.names)


@pytest.mark.parametrize("path", TIER0_FILES, ids=lambda p: p.name)
def test_no_model_client_imported(path):
    bad = [m for m in _imports(path) if m.startswith(FORBIDDEN_MODULES)]
    assert bad == [], f"{path.name} imports {bad}"


@pytest.mark.parametrize("path", TIER0_FILES, ids=lambda p: p.name)
def test_no_claude_subprocess(path):
    src = path.read_text()
    assert '"claude"' not in src and "'claude'" not in src


def test_importing_tier0_and_route_does_not_load_llm():
    code = (
        "import sys, agent.route, agent.tier0; "
        "print(any(m in sys.modules for m in ('agent.llm', 'anthropic', 'agent.tier1')))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


class _Trap(types.ModuleType):
    calls = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        _Trap.calls.append(name)
        raise AssertionError(f"agent.llm.{name} touched on a Tier 0 path")


def test_runtime_route_and_tier0_never_touch_llm(monkeypatch, tmp_path, manifest_repo):
    """Run route + tier0.run over the OOM/route fixtures with agent.llm replaced by a trap."""
    import test_route as R
    import test_run_oom as O

    from agent.route import route
    from agent.runlog import RunLogger
    from agent.tier0.live import LiveReader
    from agent.tier0.prom import PromClient
    from conftest import run_at_head as run

    monkeypatch.setitem(sys.modules, "agent.llm", _Trap("agent.llm"))
    log = RunLogger(tmp_path / "runlog.jsonl", run_id=RUN, incident_id=INC)
    repo, mk_commit = manifest_repo
    sha = mk_commit("tune", {"cartservice.yaml": O.cut_to_24})
    inc = R.oom_incident()
    inc["recent_commits"] = [O.commit(sha, ["platform/manifests/boutique/cartservice.yaml"])]
    for sie_on, ev in ((True, R.oom_evidence()), (False, R.evidence())):
        d = route(inc, ev, config=R.CONFIG | O.CONFIG, sie_on=sie_on, run_log=log)
        assert d.tier == "0"
        res = run(
            d,
            inc,
            ev,
            config=O.CONFIG,
            run_log=log,
            repo_root=repo,
            prom=PromClient(log, "http://p.invalid", http=O.FakeHttp(O.prom_answers())),
            live=LiveReader(log, runner=O.live_runner(O.head_obj(repo))),
        )
        assert res.status == "proposal"
    assert _Trap.calls == []
    rows = [json.loads(x) for x in log.path.read_text().splitlines()]
    assert rows and all(
        r["model"] is None and r["tokens_in"] == r["tokens_out"] == 0 and r["cost_usd"] == 0
        for r in rows
    )

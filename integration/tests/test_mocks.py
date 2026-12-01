"""Mock evidence and mock Tier 0 agent: schema-valid outputs from the recorded OOM fixture."""

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from integration.config import load_config
from integration.contracts import read_runlog, runlog_violations, violations
from integration.crossref import patch_violations
from integration.mocks.manifests import double_memory_limit, scale_quantity

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "docs" / "examples" / "oom-train"
POLICY = "auto-approve-if-gate-passes"


@pytest.fixture
def incident_dir(tmp_path: Path) -> Path:
    """Copy of the fixture incident with its recorded logs next to it."""
    target = tmp_path / "incident"
    target.mkdir()
    shutil.copy(FIXTURE / "incident.json", target / "incident.json")
    shutil.copytree(FIXTURE / "logs", target / "logs")
    return target


def _run(module: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO,
        env=env,
    )


def _evidence(incident_dir: Path, run_dir: Path) -> dict:
    proc = _run(
        "integration.mocks.evidence",
        "--incident",
        str(incident_dir / "incident.json"),
        "--run-dir",
        str(run_dir),
        "--logs",
        "files",
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads((run_dir / "evidence.json").read_text())


def _agent(incident: Path, run_dir: Path, *extra: str, env: dict | None = None):
    return _run(
        "integration.mocks.agent",
        "--incident",
        str(incident),
        "--evidence",
        str(run_dir / "evidence.json"),
        "--run-dir",
        str(run_dir),
        "--approval-policy",
        POLICY,
        "--manifests-root",
        str(FIXTURE / "manifests"),
        *extra,
        env=env,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("96Mi", "192Mi"),
        ("1Gi", "2Gi"),
        ("512M", "1024M"),
        ("134217728", "268435456"),
        ("1.5Gi", "3Gi"),
    ],
)
def test_scale_quantity_keeps_the_unit(value: str, expected: str) -> None:
    assert scale_quantity(value, 2) == expected


def test_scale_quantity_rejects_unknown_units() -> None:
    with pytest.raises(ValueError, match="quantity"):
        scale_quantity("96Mb", 2)


def test_double_memory_limit_edits_only_the_limit_line() -> None:
    result = double_memory_limit(FIXTURE / "manifests", "boutique", "cartservice", "server")
    assert result is not None
    assert (result.file, result.old, result.new) == ("boutique/cartservice.yaml", "96Mi", "192Mi")
    assert "--- a/platform/manifests/boutique/cartservice.yaml" in result.patch
    assert "-            memory: 96Mi\n+            memory: 192Mi\n" in result.patch
    assert "memory: 64Mi" not in [ln[1:] for ln in result.patch.splitlines() if ln[:1] in "+-"]


def test_doubled_patch_applies_cleanly_to_the_manifests() -> None:
    result = double_memory_limit(FIXTURE / "manifests", "boutique", "cartservice", "server")
    verdict = {"fix": {"patch": result.patch}}
    assert patch_violations(verdict, FIXTURE / "manifests") == []


def test_no_memory_limit_means_no_patch(tmp_path: Path) -> None:
    text = (FIXTURE / "manifests/boutique/cartservice.yaml").read_text()
    (tmp_path / "cart.yaml").write_text(text.replace("            memory: 96Mi\n", ""))
    assert double_memory_limit(tmp_path, "boutique", "cartservice", "server") is None


def test_unknown_deployment_means_no_patch() -> None:
    assert double_memory_limit(FIXTURE / "manifests", "boutique", "nope", "server") is None


def test_mock_evidence_writes_valid_facts_each_backed_by_a_runlog_line(
    incident_dir: Path, tmp_path: Path
) -> None:
    run_dir = tmp_path / "run-0123456789ab"
    evidence = _evidence(incident_dir, run_dir)
    assert violations("evidence", evidence, "evidence.json") == []
    assert runlog_violations(run_dir / "runlog.jsonl") == []
    kinds = {f["kind"]: f for f in evidence["facts"]}
    assert kinds["container.oom_killed"]["subject"]["container"] == "server"
    assert kinds["container.oom_killed"]["value"]["memory_limit"] == "96Mi"
    cart_error = next(
        f
        for f in evidence["facts"]
        if f["kind"] == "log.first_error_line" and f["subject"]["name"].startswith("cartservice")
    )
    assert "process terminating" in cart_error["value"]
    lines = read_runlog(run_dir / "runlog.jsonl")
    assert {f["evidence_id"] for f in evidence["facts"]} == {ln["evidence_id"] for ln in lines}
    assert {(ln["component"], ln["cost_usd"], ln["model"]) for ln in lines} == {
        ("sie.mock", 0, None)
    }
    assert evidence["run_id"] == "run-0123456789ab"


def test_mock_agent_oom_proposes_a_doubled_limit_tier0_fix(incident_dir: Path, tmp_path: Path):
    run_dir = tmp_path / "run"
    evidence = _evidence(incident_dir, run_dir)
    proc = _agent(incident_dir / "incident.json", run_dir, "--no-apply")
    assert proc.returncode == 0, proc.stderr
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert violations("verdict", verdict, "verdict.json") == []
    # Proposed and approved but not applied (--no-apply): v1.0 decision is ask_human.
    assert (verdict["tier"], verdict["decision"]) == ("0", "ask_human")
    assert verdict["cause_set"][0]["cause_label"] == load_config()["mock"]["oom_cause_label"]
    assert "+            memory: 192Mi" in verdict["fix"]["patch"]
    assert verdict["fix"]["target"] == {
        "kind": "Deployment",
        "name": "cartservice",
        "namespace": "boutique",
    }
    assert verdict["approval"]["approved"] is True
    assert POLICY in verdict["approval"]["by"]
    fact_ids = {f["evidence_id"] for f in evidence["facts"]}
    assert set(verdict["cause_set"][0]["evidence_ids"]) <= fact_ids
    assert not (run_dir / "apply.json").exists()


def test_mock_agent_asks_a_human_for_anything_but_oom(incident_dir: Path, tmp_path: Path):
    incident = json.loads((incident_dir / "incident.json").read_text())
    incident["pods"][0]["containers"][0]["last_state"] = {}
    (incident_dir / "incident.json").write_text(json.dumps(incident))
    run_dir = tmp_path / "run"
    _evidence(incident_dir, run_dir)
    assert _agent(incident_dir / "incident.json", run_dir, "--no-apply").returncode == 0
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert violations("verdict", verdict, "verdict.json") == []
    assert (verdict["decision"], verdict["fix"]) == ("ask_human", None)


def test_mock_agent_calls_verify_apply_and_check(incident_dir: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    _evidence(incident_dir, run_dir)
    fake = (
        f"{sys.executable} -c \"import sys; open(sys.argv[1], 'w').write(' '.join(sys.argv[2:]))\""
        " {out} {contract} {incident_id} {patch}"
    )
    env = {**__import__("os").environ, "VERDICT_VERIFY_APPLY_CMD": fake}
    proc = _agent(incident_dir / "incident.json", run_dir, env=env)
    assert proc.returncode == 0, proc.stderr
    # P3 writes apply.json to runs/<incident_id>/, next to the incident, not the agent folder.
    assert not (run_dir / "apply.json").exists()
    contract, incident_id, patch = (incident_dir / "apply.json").read_text().split()
    assert (contract, incident_id) == ("oom", "inc-3f9a1c0b7e2d")
    assert Path(patch) == run_dir / "fix.patch"
    assert "+            memory: 192Mi" in Path(patch).read_text()


def test_mock_agent_reports_failed_apply_without_failing(incident_dir: Path, tmp_path: Path):
    # Never let a unit test reach the real verify: it would commit and touch the cluster.
    run_dir = tmp_path / "run"
    _evidence(incident_dir, run_dir)
    fail = f"{sys.executable} -c 'raise SystemExit(5)' {{patch}}"
    env = {**__import__("os").environ, "VERDICT_VERIFY_APPLY_CMD": fail}
    proc = _agent(incident_dir / "incident.json", run_dir, env=env)
    assert proc.returncode == 0
    assert "apply-and-check exit 5" in proc.stdout
    assert (run_dir / "verdict.json").exists() and not (run_dir / "apply.json").exists()


def test_mock_agent_reads_manifests_root_from_env(incident_dir: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    _evidence(incident_dir, run_dir)
    env = {**__import__("os").environ, "VERDICT_MANIFESTS_ROOT": str(FIXTURE / "manifests")}
    proc = _run(
        "integration.mocks.agent",
        "--incident",
        str(incident_dir / "incident.json"),
        "--evidence",
        str(run_dir / "evidence.json"),
        "--run-dir",
        str(run_dir),
        "--approval-policy",
        POLICY,
        "--no-apply",
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads((run_dir / "verdict.json").read_text())["fix"] is not None


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_manifests_at_exports_the_tree_of_a_commit(tmp_path: Path) -> None:
    from integration.mocks.manifests import manifests_at

    repo = tmp_path / "repo"
    target = repo / "platform" / "manifests" / "boutique" / "cartservice.yaml"
    target.parent.mkdir(parents=True)
    target.write_text((FIXTURE / "manifests/boutique/cartservice.yaml").read_text())
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "faulted")
    sha = _git(repo, "rev-parse", "HEAD")
    target.write_text("changed after the incident\n")
    root = manifests_at(sha, repo, tmp_path / "export")
    assert root is not None
    assert "memory: 96Mi" in (root / "boutique" / "cartservice.yaml").read_text()
    assert manifests_at("0" * 40, repo, tmp_path / "export2") is None


def test_mock_evidence_takes_run_id_from_env(incident_dir: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "inc-3f9a1c0b7e2d"
    env = {**__import__("os").environ, "VERDICT_RUN_ID": "run-aaaaaaaaaaaa"}
    proc = _run(
        "integration.mocks.evidence",
        "--incident",
        str(incident_dir / "incident.json"),
        "--run-dir",
        str(run_dir),
        "--logs",
        "files",
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert {ln["run_id"] for ln in read_runlog(run_dir / "runlog.jsonl")} == {"run-aaaaaaaaaaaa"}


def test_unparseable_memory_limit_means_no_patch_not_a_crash(tmp_path: Path) -> None:
    text = (FIXTURE / "manifests/boutique/cartservice.yaml").read_text()
    (tmp_path / "cart.yaml").write_text(text.replace("memory: 96Mi", "memory: 96Mi # tuned"))
    assert double_memory_limit(tmp_path, "boutique", "cartservice", "server") is None


def test_read_runlog_skips_lines_that_are_not_objects(tmp_path: Path) -> None:
    path = tmp_path / "runlog.jsonl"
    path.write_text('{"evidence_id": "ev-000000000001"}\n42\n"text"\n')
    assert read_runlog(path) == [{"evidence_id": "ev-000000000001"}]


def test_mock_agent_finds_evidence_in_its_run_dir_without_the_flag(
    incident_dir: Path, tmp_path: Path
) -> None:
    # P5's SUT contract passes no --evidence: --incident, --run-dir, --approval-policy only.
    run_dir = tmp_path / "run"
    _evidence(incident_dir, run_dir)
    proc = _run(
        "integration.mocks.agent",
        "--incident",
        str(incident_dir / "incident.json"),
        "--run-dir",
        str(run_dir),
        "--approval-policy",
        POLICY,
        "--manifests-root",
        str(FIXTURE / "manifests"),
        "--no-apply",
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads((run_dir / "verdict.json").read_text())["fix"] is not None


def test_mock_agent_decides_fixed_only_from_a_passing_apply_json(
    incident_dir: Path, tmp_path: Path
) -> None:
    run_dir = tmp_path / "run"
    _evidence(incident_dir, run_dir)
    apply_doc = {
        "outcome": "verified",
        "applied": True,
        "commit": "a41c9e07",
        "contract": "oom",
        "verify": {"contract": "oom", "pass": True},
        "ended": "2026-12-03T14:17:05.884Z",
    }
    writer = (
        f"{sys.executable} -c \"import json,sys; open(sys.argv[1],'w').write(sys.argv[2])\""
        " {out} " + shlex.quote(json.dumps(apply_doc)) + " {patch}"
    )
    env = {**__import__("os").environ, "VERDICT_VERIFY_APPLY_CMD": writer}
    proc = _agent(incident_dir / "incident.json", run_dir, env=env)
    assert proc.returncode == 0, proc.stderr
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert violations("verdict", verdict, "verdict.json") == []
    assert verdict["decision"] == "fixed"
    assert verdict["verify_evidence_id"] == verdict["verify"]["evidence_id"]
    assert verdict["outcome"] == {"applied": True, "claimed_fixed": True, "commit": "a41c9e07"}
    assert verdict["time_to_healthy_s"] is not None
    assert runlog_violations(run_dir / "runlog.jsonl") == []


def test_mock_agent_failed_verify_is_fix_applied_unverified(
    incident_dir: Path, tmp_path: Path
) -> None:
    run_dir = tmp_path / "run"
    _evidence(incident_dir, run_dir)
    apply_doc = {"outcome": "reverted", "applied": True, "verify": {"pass": False}}
    writer = (
        f"{sys.executable} -c \"import json,sys; open(sys.argv[1],'w').write(sys.argv[2])\""
        " {out} " + shlex.quote(json.dumps(apply_doc)) + " {patch}"
    )
    env = {**__import__("os").environ, "VERDICT_VERIFY_APPLY_CMD": writer}
    assert _agent(incident_dir / "incident.json", run_dir, env=env).returncode == 0
    verdict = json.loads((run_dir / "verdict.json").read_text())
    assert violations("verdict", verdict, "verdict.json") == []
    assert (verdict["decision"], verdict["verify_evidence_id"]) == ("fix_applied_unverified", None)

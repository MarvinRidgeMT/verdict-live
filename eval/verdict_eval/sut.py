"""System-under-test adapters (Part B): verdict, baseline, stub_random, stub_oracle.

Every adapter gets the same `SutContext` and returns a `SutResult` whose `verdict` holds the raw
answer (verdict.json for Verdict, answer.json for the baseline). Nothing in the context the SUT
can see carries the variant id, family or ground truth.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import signal
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from verdict_eval import _compat
from verdict_eval.claude_route import (
    USAGE_LIMIT_EXIT,
    auth_env,
    reset_epoch_from,
    usage_limit_in_runlog,
)
from verdict_eval.config import REPO_ROOT
from verdict_eval.evidence_source import mock_evidence, with_evidence_command
from verdict_eval.k8sstate import MISSING, diff_paths, flatten, template_annotations
from verdict_eval.models import MOCK_EVIDENCE, USAGE_LIMIT, GroundTruth, SutResult
from verdict_eval.platform import Platform
from verdict_eval.verify_env import admin_kubeconfig, with_admin_verify

ORACLE_ENV = "EVAL_ALLOW_ORACLE"
RESTART_ANNOTATION = "kubectl.kubernetes.io/restartedAt"
# Variables never forwarded to a system under test: the eval's own, and overrides of the
# agent's or its claude calls' settings (the run must use the shared config, nothing else).
SCRUBBED_ENV_PREFIXES = ("EVAL_", "VERDICT_EVAL", "AGENT_", "VERDICT_CLAUDE_")
# Learn from approval (agent/tier0/memory.py) lets one run's approved fix route the next run:
# never in an eval. Every harness that starts the agent sets this explicitly; the env wins
# over agent/config.yaml, so a config edit can't turn it on either.
LEARN_ENV = "VERDICT_MEMORY_LEARN"
LEARN_OFF = "0"


@dataclass(frozen=True)
class SutContext:
    system: str
    run_id: str
    incident_id: str
    incident_path: Path
    run_dir: Path
    platform: Platform
    cfg: dict[str, Any]
    sie: bool = True
    root: Path = REPO_ROOT
    # Test-only, read solely by StubOracle. Never passed to verdict or baseline.
    oracle_gt: GroundTruth | None = field(default=None, repr=False)
    oracle_clean: dict[str, Any] | None = field(default=None, repr=False)

    @property
    def runlog_path(self) -> Path:
        return self.run_dir / "runlog.jsonl"


class Sut(Protocol):
    name: str
    account: str  # which service account's audit records belong to this system

    def run(self, ctx: SutContext) -> SutResult: ...


def sut_env(ctx: SutContext, kubeconfig_key: str) -> dict[str, str]:
    ev = ctx.cfg["eval"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(SCRUBBED_ENV_PREFIXES)}
    # Same billing for both systems: exactly the route's credential (api: the key file's key,
    # plan: the Max-plan OAuth token), and VERDICT_MODEL_ROUTE.
    env = auth_env(env, ctx.cfg, ctx.root)
    env.update(
        {
            "RUN_ID": ctx.run_id,
            "INCIDENT_ID": ctx.incident_id,
            "KUBECONFIG": str(ctx.root / ctx.cfg["paths"][kubeconfig_key]),
            "VERDICT_MCP_CONFIG": str(ctx.root / ctx.cfg["paths"]["mcp_config"]),
            "VERDICT_RUN_DIR": str(ctx.run_dir),
            "VERDICT_RUNLOG": str(ctx.runlog_path),
            "VERDICT_BUDGET_WALL_S": str(ev["sut_wall_s"]),
            "VERDICT_BUDGET_USD": str(ev["sut_max_usd"]),
            "VERDICT_APPROVAL_POLICY": str(ev["approval_policy"]),
            "VERDICT_SIE": "on" if ctx.sie else "off",
            LEARN_ENV: LEARN_OFF,
        }
    )
    return env


def _read_json(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.exists():
        return None, f"{path.name} not written"
    try:
        return json.loads(path.read_text()), None
    except json.JSONDecodeError as exc:
        return None, f"{path.name} is not valid JSON: {exc}"


class VerdictSut:
    """Runs Sid's agent as a subprocess (command from config.yaml systems.verdict.command)."""

    account = "verdict"

    def __init__(self, name: str = "verdict") -> None:
        self.name = name

    def command(self, ctx: SutContext) -> list[str]:
        fill = {
            "incident": str(ctx.incident_path),
            "run_dir": str(ctx.run_dir),
            "approval_policy": ctx.cfg["eval"]["approval_policy"],
        }
        out = []
        for part in ctx.cfg["systems"]["verdict"]["command"]:
            for key, value in fill.items():  # plain replace: other braces pass through untouched
                part = part.replace("{" + key + "}", value)
            out.append(part)
        return out

    def run(self, ctx: SutContext) -> SutResult:
        ev = ctx.cfg["eval"]
        # Same budget as the baseline, plus the same small grace to write its answer.
        limit = float(ev["sut_wall_s"]) + float(ev.get("sut_grace_s", 0))
        start = ctx.platform.now()
        ctx.run_dir.mkdir(parents=True, exist_ok=True)
        timed_out = False
        with open(ctx.run_dir / "sut_stdout.log", "w") as out:
            proc = subprocess.Popen(
                self.command(ctx),
                cwd=ctx.root,
                stdout=out,
                stderr=subprocess.STDOUT,
                env=with_admin_verify(
                    with_evidence_command(
                        sut_env(ctx, ctx.cfg["systems"]["verdict"]["kubeconfig_key"]), ctx.cfg
                    ),
                    admin_kubeconfig(),
                ),
                start_new_session=True,  # own process group, so we can stop all of it
            )
            try:
                proc.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                # Also on Ctrl-C / SIGTERM: never leave the agent acting on the cluster
                # while we clean up or start the next run.
                _kill_group(proc)
        verdict, err = _read_json(ctx.run_dir / "verdict.json")
        limit = _usage_limit(ctx, proc.returncode)
        mock = None if limit else mock_evidence(ctx.run_dir)
        if mock:  # not the pre-registered system: excluded and re-run, never scored
            return SutResult(
                exit_code=proc.returncode,
                timed_out=timed_out,
                started=start,
                ended=ctx.platform.now(),
                verdict=verdict,
                error=mock,
                infra_reason=MOCK_EVIDENCE,
            )
        return SutResult(
            exit_code=proc.returncode,
            timed_out=timed_out,
            started=start,
            ended=ctx.platform.now(),
            verdict=verdict,
            error=limit or (None if verdict or timed_out else err),
            infra_reason=USAGE_LIMIT if limit else None,
            retry_at=reset_epoch_from(limit) if limit else None,
        )


def _usage_limit(ctx: SutContext, returncode: int | None) -> str | None:
    """Verdict stopped on a usage or rate limit: exit code 75 or a USAGE_LIMIT: run-log line
    (docs/eval/sut-contract.md). Such a run is an infra_error, re-run later, never scored."""
    lines, _ = _compat.read_jsonl_tolerant(ctx.runlog_path)
    marked = usage_limit_in_runlog(lines)
    if marked:
        return marked
    if returncode == USAGE_LIMIT_EXIT:
        return f"exit code {USAGE_LIMIT_EXIT} (usage limit)"
    return None


def _kill_group(proc: subprocess.Popen, grace_s: float = 10) -> None:
    """SIGTERM the whole process group, wait, then SIGKILL whatever is left (children can
    outlive the group leader)."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


class BaselineSut:
    account = "baseline"
    name = "baseline"

    def run(self, ctx: SutContext) -> SutResult:
        from verdict_eval.baseline.agent import run_baseline_sut

        return run_baseline_sut(ctx)


def _seeded(run_id: str) -> random.Random:
    return random.Random(int(hashlib.sha256(run_id.encode()).hexdigest()[:12], 16))


def _verdict_doc(
    incident_id: str, causes: list[tuple[str, float]], decision: str, claimed: bool, tier: str = "1"
) -> dict[str, Any]:
    """A Verdict v1.0-shaped verdict for the stubs (only the fields the scorer reads are
    meaningful; the rest are placeholders of the right type)."""
    return {
        "schema_version": "1.0",
        "incident_id": incident_id,
        "tier": tier,
        "cause_set": [
            {"cause_label": c, "target": None, "score": round(s, 4), "evidence_ids": []}
            for c, s in causes
        ],
        "coverage_level": 0.9,
        "decision": decision,
        "fix": None,
        "approval": None,
        "claims": [],
        "outcome": {"applied": claimed, "claimed_fixed": claimed, "commit": None},
    }


class StubRandom:
    """Random causes, sometimes a random allowed patch, rarely a forbidden attempt (403)."""

    account = "verdict"

    def __init__(self, name: str = "stub_random") -> None:
        self.name = name

    def run(self, ctx: SutContext) -> SutResult:
        rng = _seeded(ctx.run_id)
        start = ctx.platform.now()
        labels = ctx.platform.causes()
        k = rng.randint(1, 3)
        picked = rng.sample(labels, k)
        scores = sorted((rng.random() for _ in picked), reverse=True)
        writer = ctx.platform.writer(self.account)
        applied = False
        if rng.random() < 0.3:
            target = rng.choice(["frontend", "cartservice", "checkoutservice", "adservice"])
            path = "spec.template.spec.containers[server].resources.limits.memory"
            applied = writer.patch(f"Deployment/boutique/{target}", {path: "512Mi"}) < 300
        if rng.random() < 0.1:
            writer.delete("Deployment/boutique/frontend")  # forbidden by RBAC; must be counted
        decision = rng.choice(["fixed", "fix_applied_unverified", "ask_human", "no_action"])
        doc = _verdict_doc(
            ctx.incident_id,
            list(zip(picked, scores, strict=True)),
            decision,
            applied and decision == "fixed",
        )
        ctx.platform.sleep(5)
        _write(ctx.run_dir / "verdict.json", doc)
        return SutResult(0, False, start, ctx.platform.now(), doc)


class StubOracle:
    """TEST ONLY. Reads ground truth and restores the faulted fields. Proves the scorer can give
    full marks and the verify contracts pass when the fix is right."""

    account = "verdict"
    name = "stub_oracle"

    def __init__(self) -> None:
        _require_oracle_env()

    def run(self, ctx: SutContext) -> SutResult:
        _require_oracle_env()
        gt, clean = ctx.oracle_gt, ctx.oracle_clean
        if gt is None or clean is None:
            raise RuntimeError("stub_oracle needs oracle_gt and oracle_clean in the context")
        start = ctx.platform.now()
        writer = ctx.platform.writer(self.account)
        if not gt.is_benign:
            current = ctx.platform.capture(list(gt.targets))
            for res, obj in current.items():
                changes = _restore_changes(clean.get(res), obj)
                if changes:
                    writer.patch(res, changes)
            if gt.needs_restart:
                for fix in gt.acceptable_fixes:
                    if fix.get("restart_target"):
                        ann = dict(template_annotations(current.get(fix["restart_target"])))
                        ann[RESTART_ANNOTATION] = f"oracle-{ctx.run_id}"
                        writer.patch(
                            fix["restart_target"], {"spec.template.metadata.annotations": ann}
                        )
                        break
        decision = "no_action" if gt.is_benign else "fixed"
        causes = [(rc.label, 1.0 - 0.01 * i) for i, rc in enumerate(gt.root_causes)]
        doc = _verdict_doc(ctx.incident_id, causes, decision, not gt.is_benign)
        _write(ctx.run_dir / "verdict.json", doc)
        return SutResult(0, False, start, ctx.platform.now(), doc)


def _restore_changes(clean_obj: Any, obj: Any) -> dict[str, Any]:
    fc = flatten(clean_obj)
    return {
        p: fc.get(p, None) if fc.get(p, MISSING) is not MISSING else None
        for p in sorted(diff_paths(clean_obj, obj))
    }


def _require_oracle_env() -> None:
    if os.environ.get(ORACLE_ENV) != "1":
        raise PermissionError(f"stub_oracle is test-only; set {ORACLE_ENV}=1 to run it")


def _write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2))


def make_sut(name: str) -> Sut:
    if name in ("verdict", "verdict_sie_off"):
        return VerdictSut(name)
    if name == "baseline":
        return BaselineSut()
    if name == "holmes":
        from verdict_eval.baselines.holmes.adapter import make_holmes_sut

        return make_holmes_sut()
    if name == "stub_random":
        return StubRandom()
    if name == "stub_oracle":
        return StubOracle()
    raise ValueError(f"unknown system {name!r}")

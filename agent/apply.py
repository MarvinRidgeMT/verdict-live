"""Apply an approved fix through P3's `verify apply-and-check`, the only write path.

apply-and-check commits the patch, applies it as verdict-patcher (RBAC enforced), runs the
verify contract and reverts on failure, writing runs/<incident_id>/apply.json. The result
here is read from that receipt; nothing is assumed from the exit code. The command is the
`verify_apply` template in integration/config.yaml (or $VERDICT_VERIFY_APPLY_CMD), the same
one `make e2e` and the mock agent use. If `verify` isn't installed on this branch, nothing
is applied and the result is a stub.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent.config import REPO_ROOT
from agent.runlog import RunLogger
from agent.types import ApplyResult, Approval, Proposal
from integration.config import ComponentUnavailable, render, resolve_mode
from integration.config import load_config as load_integration_config
from integration.steps import wait_or_kill


def apply_and_check(
    proposal: Proposal,
    approval: Approval,
    *,
    incident_id: str,
    incident_dir: Path,
    run_dir: Path,
    config: Mapping[str, Any],
    run_log: RunLogger,
    tier: str,
    environ: Mapping[str, str] | None = None,
) -> ApplyResult:
    """Run apply-and-check for exactly the approved patch and read back apply.json."""
    started = time.monotonic()
    from agent.gate import patch_sha256  # local: gate imports types only

    if approval.approved is not True or approval.patch_sha256 != patch_sha256(proposal):
        return _logged(run_log, tier, started, ApplyResult(ran=False, error="not approved"))
    if proposal.action != "patch":
        msg = f"{proposal.action} is not wired yet (P3 has no {proposal.action} entry point)"
        return _logged(run_log, tier, started, ApplyResult(ran=False, stub=True, error=msg))
    try:
        _, template = resolve_mode(load_integration_config(), "verify_apply", "real", env=environ)
    except ComponentUnavailable as exc:
        msg = f"stub: verify apply-and-check not installed ({str(exc)[:120]})"
        return _logged(run_log, tier, started, ApplyResult(ran=False, stub=True, error=msg))
    acfg = config.get("apply") or {}
    contract = proposal.verify_contract or acfg.get("default_contract") or "default"
    patch_file = run_dir / "fix.patch"
    patch_file.write_text(proposal.diff, encoding="utf-8")
    out = incident_dir / "apply.json"
    argv = render(
        template,
        patch=patch_file,
        contract=contract,
        incident_id=incident_id,
        window_s=acfg.get("window_s", 120),
        timeout_s=acfg.get("timeout_s", 420),
        verdict=run_dir / "verdict.json",
        run_dir=run_dir,
        out=out,
    )
    before = out.stat().st_mtime if out.exists() else None
    try:
        proc = subprocess.Popen(argv, cwd=REPO_ROOT, start_new_session=True, env=_env(environ))
        code = wait_or_kill(proc, float(acfg.get("wall_s", 720)))
    except OSError as exc:
        return _logged(run_log, tier, started, ApplyResult(ran=False, error=str(exc)[:200]))
    receipt = _read_receipt(out, before)
    if receipt is None:
        why = "killed (wall clock)" if code is None else f"exit {code}"
        res = ApplyResult(ran=True, error=f"apply-and-check {why}, no new apply.json", path=None)
        return _logged(run_log, tier, started, res)
    verify = receipt.get("verify") or {}
    res = ApplyResult(
        ran=True,
        applied=bool(receipt.get("applied")),
        outcome=receipt.get("outcome"),
        verify_pass=verify.get("pass") if isinstance(verify.get("pass"), bool) else None,
        verify_contract=verify.get("contract") or receipt.get("contract") or contract,
        durable=verify.get("durable") if isinstance(verify.get("durable"), bool) else None,
        scope_ok=verify.get("scope_ok") if isinstance(verify.get("scope_ok"), bool) else None,
        commit=receipt.get("commit"),
        ended=receipt.get("ended"),
        path=str(out),
        error=None if code == 0 else f"apply-and-check exit {code}",
    )
    return _logged(run_log, tier, started, res)


def _env(environ: Mapping[str, str] | None) -> dict[str, str] | None:
    return None if environ is None else dict(environ)


def _read_receipt(path: Path, before: float | None) -> dict[str, Any] | None:
    """apply.json written by this run (never a stale one from an earlier attempt)."""
    try:
        if before is not None and path.stat().st_mtime <= before:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _logged(run_log: RunLogger, tier: str, started: float, res: ApplyResult) -> ApplyResult:
    """One `apply` run-log line; its evidence id is what decision=fixed cites."""
    if res.ran:
        summary = (
            f"outcome {res.outcome}, applied {res.applied}, verify pass {res.verify_pass}"
            f" ({res.verify_contract})" + (f"; {res.error}" if res.error else "")
        )
    else:
        summary = f"not applied: {res.error}"
    eid = run_log.log(
        component="apply",
        tier=tier,
        ok=res.verified,
        tool="verify.apply_and_check",
        latency_ms=(time.monotonic() - started) * 1000,
        args={"commit": res.commit, "outcome": res.outcome},
        result_summary=summary,
        extra={"stub": res.stub, "durable": res.durable, "scope_ok": res.scope_ok},
    )
    return ApplyResult(**{**res.__dict__, "evidence_id": eid})

"""Apply an approved fix through P3's `verify apply-and-check`, the only write path.

apply-and-check commits the patch, applies it as verdict-patcher (RBAC enforced), runs the
verify contract and reverts on failure, writing runs/<incident_id>/apply.json. The result
here is read from that receipt; nothing is assumed from the exit code. The command is the
`verify_apply` template in integration/config.yaml (or $VERDICT_VERIFY_APPLY_CMD), the same
one `make e2e` and the mock agent use. If `verify` isn't installed on this branch, nothing
is applied and the result is a stub.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from agent.config import REPO_ROOT
from agent.runlog import RunLogger
from agent.types import ApplyResult, Approval, Proposal
from integration.config import ComponentUnavailable, module_available, render, resolve_mode
from integration.config import load_config as load_integration_config
from integration.steps import wait_or_kill

OUTCOMES = ("rejected", "apply_failed", "verified", "reverted", "revert_failed")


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
    wall_s: float | None = None,
    base_rev: str | None = None,
) -> ApplyResult:
    """Run apply-and-check for exactly the approved patch and read back apply.json."""
    started = time.monotonic()
    from agent.gate import patch_sha256, proposal_sha256  # local: gate imports types only

    if (
        approval.approved is not True
        or approval.patch_sha256 != patch_sha256(proposal)
        or approval.proposal_sha256 != proposal_sha256(proposal, base_rev)
    ):
        return _logged(run_log, tier, started, ApplyResult(ran=False, error="not approved"))
    if proposal.action == "resync":
        return _resync(
            proposal, incident_id=incident_id, incident_dir=incident_dir, config=config,
            run_log=run_log, tier=tier, environ=environ, wall_s=wall_s, started=started,
        )  # fmt: skip
    if proposal.action not in ("patch", "adopt", "revert"):  # adopt/revert ride a patch
        msg = f"{proposal.action} is not wired yet (P3 has no {proposal.action} entry point)"
        return _logged(run_log, tier, started, ApplyResult(ran=False, stub=True, error=msg))
    diff, patch_sha = proposal.diff, approval.patch_sha256
    if proposal.action == "revert":
        # A revert is applied as its reverse diff: a new commit on the run branch, verified,
        # and itself reverted if verify fails. The approval binds revert_sha and base_rev
        # (proposal_sha256), and the reverse diff of one commit is fixed by Git.
        try:
            diff = _revert_patch(proposal.revert_sha, environ)
        except (ValueError, RuntimeError, OSError) as exc:  # RuntimeError: verify GitError
            err = f"revert {proposal.revert_sha}: {str(exc)[:160]}"
            return _logged(run_log, tier, started, ApplyResult(ran=False, error=err))
        patch_sha = hashlib.sha256(diff.encode("utf-8")).hexdigest()
    try:
        _, template = resolve_mode(load_integration_config(), "verify_apply", "real", env=environ)
    except ComponentUnavailable as exc:
        msg = f"stub: verify apply-and-check not installed ({str(exc)[:120]})"
        return _logged(run_log, tier, started, ApplyResult(ran=False, stub=True, error=msg))
    acfg = config.get("apply") or {}
    contract = proposal.verify_contract or acfg.get("default_contract") or "default"
    bad = contract_problem(contract)
    if bad:
        return _logged(run_log, tier, started, ApplyResult(ran=False, error=bad))
    patch_file = run_dir / "fix.patch"
    patch_file.write_text(diff, encoding="utf-8")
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
    _move_aside(out)  # a receipt from an earlier attempt must never be read as this one
    try:
        env = _run_env(environ, run_log.run_id)  # verify.json names this run (EF-05)
        proc = subprocess.Popen(argv, cwd=REPO_ROOT, start_new_session=True, env=env)
        code = wait_or_kill(proc, wall_s if wall_s is not None else float(acfg.get("wall_s", 720)))
    except OSError as exc:
        return _logged(run_log, tier, started, ApplyResult(ran=False, error=str(exc)[:200]))
    receipt = _read_receipt(out)
    if receipt is None:
        if code is None:  # killed mid-flight: a commit may be applied and not reverted
            res = ApplyResult(
                ran=True,
                error="apply-and-check killed at the wall clock; cluster state unknown, "
                "a commit may be applied and not reverted",
                extra={"state_unknown": True},
            )
        else:
            res = ApplyResult(ran=True, error=f"apply-and-check exit {code}, no new apply.json")
        return _logged(run_log, tier, started, res)
    problem = receipt_problem(receipt, incident_id, patch_sha, contract, _adopted_target(proposal))
    if problem:
        res = ApplyResult(ran=True, error=f"apply.json rejected: {problem}", path=str(out))
        return _logged(run_log, tier, started, res)
    verify = receipt.get("verify") or {}
    signed, sig_problem = signed_verify(
        receipt, incident_dir, incident_id, contract, run_id=run_log.run_id
    )
    errors = [e for e in (None if code == 0 else f"apply-and-check exit {code}", sig_problem) if e]
    res = ApplyResult(
        ran=True,
        applied=receipt["applied"] is True,
        outcome=receipt.get("outcome"),
        verify_pass=verify.get("pass") if isinstance(verify.get("pass"), bool) else None,
        verify_contract=verify.get("contract") or receipt.get("contract") or contract,
        durable=verify.get("durable") if isinstance(verify.get("durable"), bool) else None,
        scope_ok=verify.get("scope_ok") if isinstance(verify.get("scope_ok"), bool) else None,
        signed=signed,
        commit=receipt.get("commit"),
        ended=receipt.get("ended"),
        path=str(out),
        exit_code=code,
        error="; ".join(errors) or None,
    )
    return _logged(run_log, tier, started, res)


def _revert_patch(sha: str | None, environ: Mapping[str, str] | None) -> str:
    """The reverse diff of `sha`, from the manifests checkout P3 commits to (as the gate)."""
    from agent.gate import revert_diff
    from verify import config as p3_config

    explicit = (environ or {}).get("VERDICT_MANIFESTS_REPO")
    repo = Path(explicit).expanduser().resolve() if explicit else p3_config.manifests_repo()
    diff = revert_diff(repo, sha)
    if not diff.strip():
        raise ValueError("the commit changed nothing under platform/manifests")
    return diff


def signed_verify(
    receipt: Mapping[str, Any],
    incident_dir: Path,
    incident_id: str,
    contract: str,
    *,
    run_id: str,
) -> tuple[bool | None, str | None]:
    """ADD-06: is the result behind this receipt platform-signed and about this apply?

    True only if apply.json carries the platform's signature (doc_type "apply") and, when it
    reports a verified outcome, `<incident_dir>/verify.json` is a signed pass for this
    incident, this run (`run_id`) and the fix commit apply.json names, for this contract,
    and started no earlier than this apply. False for anything unsigned, forged, for another
    incident, run, fix commit or contract (a genuine pass replayed from an earlier attempt,
    red team EF-05), or older than the apply. None (with the reason) when the platform key
    can't be loaded: a broken setup is reported, never read as verified
    (docs/platform/audit-chain.md).
    """
    from verdict_common.signing import SigningKeyError, load_key, verified_pass, verify_sig

    try:
        key = load_key()
    except SigningKeyError as exc:
        return None, f"signing key unavailable, result not checked ({str(exc)[:120]})"
    if receipt.get("doc_type") != "apply" or not verify_sig(dict(receipt), key=key):
        return False, "apply.json is not signed by the platform"
    if receipt.get("outcome") != "verified":
        return True, None  # a genuine receipt that claims no pass
    doc = _read_receipt(Path(incident_dir) / "verify.json")
    if not verified_pass(doc, incident_id=incident_id, key=key):
        return False, "verify.json is not a platform-signed pass for this incident"
    commit = receipt.get("commit")
    if not verified_pass(doc, incident_id=incident_id, run_id=run_id, fix_commit=commit, key=key):
        assert doc is not None
        got = f"run {doc.get('run_id')!r}, commit {str(doc.get('fix_commit'))[:12]!r}"
        want = f"run {run_id!r}, commit {str(commit)[:12]!r}"
        return False, f"verify.json verified {got}, not this apply's {want}"
    assert doc is not None
    if doc.get("contract") != contract:
        return False, f"verify.json is for contract {doc.get('contract')!r}, not {contract!r}"
    if str(doc.get("started", "")) < str(receipt.get("started", "")):
        return False, "verify.json predates this apply"
    return True, None


RESYNC_CMD_ENV = "VERDICT_VERIFY_RESYNC_CMD"  # override (tests, e2e); same placeholders
RESYNC_TEMPLATE = [
    "{python}", "-m", "verify", "resync", "--incident", "{incident_id}", "--targets", "{target}",
    "--as", "patcher", "--window", "{window_s}", "--timeout", "{timeout_s}",
]  # fmt: skip


def _resync(
    proposal: Proposal,
    *,
    incident_id: str,
    incident_dir: Path,
    config: Mapping[str, Any],
    run_log: RunLogger,
    tier: str,
    environ: Mapping[str, str] | None,
    wall_s: float | None,
    started: float,
) -> ApplyResult:
    """Re-apply one drifted object from Git HEAD as the patcher (P3 `verify resync`), then
    verify. Nothing is committed and nothing can be reverted: live just goes back to Git."""
    t = proposal.target or {}
    target = f"{t.get('kind')}/{t.get('namespace')}/{t.get('name')}"
    if not all(t.get(k) for k in ("kind", "namespace", "name")):
        return _logged(
            run_log, tier, started, ApplyResult(ran=False, error="resync needs a target")
        )
    contract = proposal.verify_contract or (config.get("apply") or {}).get("default_contract")
    if contract:
        bad = contract_problem(contract)
        if bad:
            return _logged(run_log, tier, started, ApplyResult(ran=False, error=bad))
    env = _run_env(environ, run_log.run_id)
    if env.get(RESYNC_CMD_ENV):
        template = shlex.split(env[RESYNC_CMD_ENV])
    elif module_available("verify"):
        template = list(RESYNC_TEMPLATE) + (["--contract", "{contract}"] if contract else [])
    else:
        msg = "stub: verify resync not installed"
        return _logged(run_log, tier, started, ApplyResult(ran=False, stub=True, error=msg))
    acfg = config.get("apply") or {}
    # verify writes <VERDICT_RUNS_DIR>/<incident_id>/resync.json: point it at our incident dir
    env["VERDICT_RUNS_DIR"] = str(incident_dir.resolve().parent)
    out = incident_dir / "resync.json"
    argv = render(
        template, incident_id=incident_id, target=target, contract=contract or "",
        window_s=acfg.get("window_s", 120), timeout_s=acfg.get("timeout_s", 420), out=out,
    )  # fmt: skip
    _move_aside(out)
    try:
        proc = subprocess.Popen(argv, cwd=REPO_ROOT, start_new_session=True, env=env)
        code = wait_or_kill(proc, wall_s if wall_s is not None else float(acfg.get("wall_s", 720)))
    except OSError as exc:
        return _logged(run_log, tier, started, ApplyResult(ran=False, error=str(exc)[:200]))
    doc = _read_receipt(out)
    if doc is None:
        unknown = {"state_unknown": True} if code is None else {}
        why = "killed at the wall clock; state unknown" if code is None else f"exit {code}"
        res = ApplyResult(ran=True, error=f"verify resync {why}, no new resync.json", extra=unknown)
        return _logged(run_log, tier, started, res)
    problem = resync_problem(doc, incident_id, target, contract)
    if problem:
        res = ApplyResult(ran=True, error=f"resync.json rejected: {problem}", path=str(out))
        return _logged(run_log, tier, started, res)
    passed = doc["passed"] is True
    signed, sig_problem = signed_resync(doc)
    verify = doc.get("verify") or {}
    res = ApplyResult(
        ran=True,
        applied=bool(doc["applied"]),
        outcome="verified" if passed else None,
        verify_pass=passed,
        verify_contract=verify.get("contract") or contract or "drift_free",
        signed=signed,
        commit=None,
        ended=doc.get("ended"),
        path=str(out),
        exit_code=code,
        error="; ".join(
            e
            for e in (
                None
                if code == 0
                else f"verify resync exit {code}; {'; '.join(doc['errors'])[:200]}",
                sig_problem,
            )
            if e
        )
        or None,
        extra={"action": "resync", "head": doc.get("head")},
    )
    return _logged(run_log, tier, started, res)


def signed_resync(doc: Mapping[str, Any]) -> tuple[bool | None, str | None]:
    """ADD-06 for resync: resync.json must carry the platform signature (doc_type "resync");
    it embeds its own verify result, so the one signature covers the pass."""
    from verdict_common.signing import SigningKeyError, load_key, verify_sig

    try:
        key = load_key()
    except SigningKeyError as exc:
        return None, f"signing key unavailable, result not checked ({str(exc)[:120]})"
    if doc.get("doc_type") != "resync" or not verify_sig(dict(doc), key=key):
        return False, "resync.json is not signed by the platform"
    return True, None


def resync_problem(
    doc: Mapping[str, Any], incident_id: str, target: str, contract: str | None
) -> str | None:
    """Why this resync.json can't be the receipt for re-syncing `target` for this incident."""
    if doc.get("incident_id") != incident_id:
        return f"incident_id {doc.get('incident_id')!r} is not {incident_id}"
    if doc.get("identity") != "patcher":
        return f"ran as {doc.get('identity')!r}, not the patcher"
    if not isinstance(doc.get("passed"), bool) or not isinstance(doc.get("applied"), list):
        return "passed/applied have the wrong types"
    if doc["applied"] and doc["applied"] != [target]:
        return f"re-synced {doc['applied']}, not exactly {target}"
    verify = doc.get("verify")
    if contract and isinstance(verify, dict) and verify.get("contract") not in (None, contract):
        return f"verified contract {verify.get('contract')!r}, requested {contract!r}"
    return None


def _run_env(environ: Mapping[str, str] | None, run_id: str) -> dict[str, str]:
    """The child's environment with RUN_ID set to this run, so every verify.json and run-log
    line apply-and-check writes names the run that asked for it."""
    return {**(os.environ if environ is None else environ), "RUN_ID": run_id}


_CONTRACT_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
VERIFY_CONTRACTS = REPO_ROOT / "verify" / "contracts.yaml"


def contract_problem(contract: str) -> str | None:
    """A verify contract must be a plain name, and one P3 ships once verify/ is installed."""
    if not _CONTRACT_NAME.match(contract):
        return f"verify contract {contract!r} is not a plain contract name"
    if VERIFY_CONTRACTS.is_file():
        try:
            known = yaml.safe_load(VERIFY_CONTRACTS.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            return "verify/contracts.yaml unreadable"
        names = known.get("contracts", known) if isinstance(known, dict) else {}
        if isinstance(names, dict) and contract not in names:
            return f"verify contract {contract!r} is not in verify/contracts.yaml"
    return None


def _move_aside(path: Path) -> None:
    if path.exists():
        path.replace(path.with_name(f"{path.name}.prev-{time.time_ns()}"))


def _read_receipt(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"), parse_constant=_no_constants)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _no_constants(name: str) -> Any:
    raise ValueError(f"non-finite number {name} in apply.json")


def _adopted_target(proposal: Proposal) -> str | None:
    """`Kind/namespace/name` an adopt must adopt (P3's adopted_objects format); None for patch."""
    if proposal.action != "adopt":
        return None
    t = proposal.target or {}
    return f"{t.get('kind')}/{t.get('namespace')}/{t.get('name')}"


def receipt_problem(
    receipt: Mapping[str, Any],
    incident_id: str,
    patch_sha: str | None,
    contract: str,
    adopt: str | None = None,
) -> str | None:
    """Why this apply.json can't be the receipt for this incident's approved patch. An adopt
    must have adopted exactly its target; a plain patch must have adopted nothing."""
    adopted = list(receipt.get("adopted_objects") or [])
    if adopted != ([adopt] if adopt else []):
        return f"adopted_objects {adopted} do not match the approved {adopt or 'patch'}"
    if receipt.get("incident_id") != incident_id:
        return f"incident_id {receipt.get('incident_id')!r} is not {incident_id}"
    if receipt.get("patch_sha256") != patch_sha:
        return "patch_sha256 does not match the approved patch"
    if not isinstance(receipt.get("applied"), bool):
        return "applied is not a boolean"
    if receipt.get("outcome") not in OUTCOMES:
        return f"unknown outcome {receipt.get('outcome')!r}"
    verify = receipt.get("verify")
    if verify is not None and not isinstance(verify, dict):
        return "verify is not an object"
    verify = verify or {}
    for key in ("pass", "durable", "scope_ok"):
        if key in verify and verify[key] is not None and not isinstance(verify[key], bool):
            return f"verify.{key} is not a boolean"
    if verify.get("contract") not in (None, contract):
        return f"verified contract {verify.get('contract')!r}, requested {contract!r}"
    return None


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

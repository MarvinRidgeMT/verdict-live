"""Check 6: server-side dry run of exactly what apply would send, as the patcher account.

`verify.apply_and_check` applies each changed object's strategic-merge delta (stamped with
the commit annotation) with `kubectl patch` under `.secrets/patcher.kubeconfig`; a resync is
a server-side apply of the Git object. The dry run sends the same requests with
`--dry-run=server`, so the API server runs RBAC and every ValidatingAdmissionPolicy and
persists nothing. Without the patcher kubeconfig it impersonates the patcher from the
kind-verdict admin context (`--as`), which RBAC evaluates the same way.

Outcomes: accepted → pass; admission policy → admission_denied; RBAC → rbac_denied; anything
unrecognised (no cluster, timeout, object missing) → ask_human with dryrun_unavailable.
`detail` names the policy or category only: kubectl's stderr can echo agent-chosen values.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent.gate import reasons as R
from agent.gate.analysis import Analysis, ObjChange
from agent.gate.rules import CheckOutcome
from verify import config
from verify.smp import delta
from verify.state import stamped

KUBECTL_TIMEOUT_S = 30
DRY_RUN_STAMP = "0" * 40  # stands in for the fix commit apply would stamp

Runner = Callable[[list[str], str | None], subprocess.CompletedProcess[str]]
_VAP = re.compile(r"ValidatingAdmissionPolicy '([A-Za-z0-9.-]+)'")


def run_kubectl(argv: list[str], stdin: str | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, input=stdin, capture_output=True, text=True, timeout=KUBECTL_TIMEOUT_S, check=False
    )


def kubectl_base(identity: str = "patcher") -> list[str]:
    kubeconfig: Path = config.kubeconfig_for(identity)
    if kubeconfig.exists():
        return ["kubectl", "--kubeconfig", str(kubeconfig)]
    user = config.SERVICE_ACCOUNT_USERS[identity]
    return ["kubectl", "--context", config.ADMIN_CONTEXT, f"--as={user}"]


def request_body(change: ObjChange) -> dict[str, Any] | None:
    """The body apply sends for one changed object, before the commit stamp: the strategic
    merge delta for a patch, the whole Git object for a server-side apply. None for ops apply
    never sends (create, delete: the rule checks refuse them)."""
    if change.op in ("modify", "derived"):
        return delta(change.before or {}, change.after or {})
    if change.op in ("resync", "adopt"):
        return _with_namespace(change)
    return None


def requests_for(analysis: Analysis, base: list[str]) -> list[tuple[str, list[str], str | None]]:
    """(label, argv, stdin) for every request apply would make."""
    out = []
    for change in (*analysis.changes, *analysis.derived):
        kind, namespace, name = change.key
        body = request_body(change)
        if body is None:
            continue
        if change.op in ("modify", "derived"):
            argv = [
                *base,
                "patch",
                kind.lower(),
                name,
                "-n",
                namespace,
                "--type",
                "strategic",
                "-p",
                json.dumps(stamped(body, DRY_RUN_STAMP)),
                "--dry-run=server",
            ]
            out.append((change.label, argv, None))
        else:
            argv = [
                *base,
                "apply",
                "--server-side",
                "--force-conflicts",
                f"--field-manager={config.FIELD_MANAGER}",
                "--dry-run=server",
                "-f",
                "-",
            ]
            out.append((change.label, argv, json.dumps(body)))
    return out


def _with_namespace(change: ObjChange) -> dict[str, Any]:
    obj = json.loads(json.dumps(change.after or {}))
    obj.setdefault("metadata", {})["namespace"] = change.key[1]
    return obj


def classify(proc: subprocess.CompletedProcess[str]) -> tuple[str, str | None, str]:
    if proc.returncode == 0:
        return R.PASS, None, "accepted"
    err = proc.stderr or ""
    vap = _VAP.search(err)
    if vap:
        return R.BLOCK, R.ADMISSION_DENIED, f"admission policy {vap.group(1)} denied it"
    low = err.lower()
    if "admission webhook" in low or "denied request" in low:
        return R.BLOCK, R.ADMISSION_DENIED, "an admission webhook denied it"
    if "forbidden" in low and "cannot" in low:
        return R.BLOCK, R.RBAC_DENIED, "RBAC forbids the patcher account this request"
    if " is invalid" in low or "invalid value" in low:
        return R.BLOCK, R.ADMISSION_DENIED, "the API server rejected the object as invalid"
    return R.ASK_HUMAN, R.DRYRUN_UNAVAILABLE, "dry run did not complete"


def verdict_of(status: str, reason: str | None) -> str:
    """One word per object for the approval page."""
    if status == R.PASS:
        return "accepted"
    return {R.ADMISSION_DENIED: "admission_denied", R.RBAC_DENIED: "rbac_denied"}.get(
        reason or "", "unavailable"
    )


def check(
    analysis: Analysis,
    runner: Runner = run_kubectl,
    identity: str = "patcher",
    results: dict[str, dict[str, str]] | None = None,
) -> CheckOutcome:
    """Dry-run every request. `results`, when given, receives the server's verdict per object
    label ({"verdict", "detail"}; `detail` names a policy or category only)."""
    try:
        requests = requests_for(analysis, kubectl_base(identity))
    except Exception as exc:  # noqa: BLE001 - cannot build the request: fail closed
        return CheckOutcome(
            R.ASK_HUMAN, R.DRYRUN_UNAVAILABLE, f"cannot build request ({type(exc).__name__})"
        )
    if not requests:
        return CheckOutcome(R.ASK_HUMAN, R.DRYRUN_UNAVAILABLE, "nothing to dry-run")
    worst: tuple[str, str | None, str] = (R.PASS, None, "")
    notes = []
    for label, argv, stdin in requests:
        try:
            status, reason, detail = classify(runner(argv, stdin))
        except (OSError, subprocess.SubprocessError) as exc:
            status, reason, detail = R.ASK_HUMAN, R.DRYRUN_UNAVAILABLE, type(exc).__name__
        notes.append(f"{label}: {detail}")
        if results is not None:
            results[label] = {"verdict": verdict_of(status, reason), "detail": detail}
        if status == R.BLOCK or (status == R.ASK_HUMAN and worst[0] == R.PASS):
            worst = (status, reason, detail)
        if status == R.BLOCK:
            break
    return CheckOutcome(worst[0], worst[1], "; ".join(notes)[:500])


def kubectl_live_get(kind: str, namespace: str, name: str) -> dict[str, Any] | None:
    """The live object as verdict-reader sees it (for `adopt`); None if it doesn't exist.
    Any other failure raises, and the gate's rule checks block on it (fail closed).

    Reads like every other gate call: with the reader's own kubeconfig when it exists, else by
    impersonating verdict-reader from the admin context. (It used to always use the admin
    context, which a process given only the scoped kubeconfigs, as in the eval and
    `make demo`, does not have; every `adopt` then failed closed.)"""
    argv = [*kubectl_base("reader"), "get", kind.lower(), name, "-n", namespace, "-o", "json"]
    proc = run_kubectl(argv, None)
    if proc.returncode != 0:
        if "notfound" in (proc.stderr or "").lower().replace(" ", ""):
            return None
        raise RuntimeError("live read failed")
    doc = json.loads(proc.stdout)
    if not isinstance(doc, dict):
        raise RuntimeError("live read returned no object")
    return doc

"""The verify runner: poll a contract's checks until they all hold for a continuous
window, or give up at the timeout. Writes runs/<incident_id>/verify.json and a run-log
line. Reads the cluster with the admin context; the only agent input is the target list.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from verify import config, gitops
from verify.checks import REGISTRY, CheckContext, CheckResult
from verify.contracts import Contract, get_contract
from verify.drift import DriftReport, check_drift
from verify.gitops import ObjKey
from verify.http import Alertmanager, AlertReader, Frontend, FrontendProbe, Prometheus, PromReader
from verify.kube import Kube, KubeReader
from verify.targets import Targets, parse_target, resolve

SCHEMA_VERSION = "2.0"  # 2.0: run_id and fix_commit bind a result to its run and fix
VERIFY_SCHEMA = config.REPO_ROOT / "contracts" / "verify.schema.json"
DETAIL_IN_HISTORY = 200
GAP_SLACK_S = 30  # added to 3 polls before a gap between polls restarts the window


@dataclass(frozen=True)
class ClusterEnv:
    """Everything a check reads. `live()` builds the real clients; tests pass fakes."""

    kube: KubeReader
    prom: PromReader
    alerts: AlertReader
    frontend: FrontendProbe
    drift: Callable[[list[ObjKey]], list[DriftReport]]
    repo: Path
    audit_dir: Path

    @classmethod
    def live(cls, repo: Path | None = None) -> ClusterEnv:
        kube = Kube()
        repo = repo or config.manifests_repo()
        return cls(
            kube=kube,
            prom=Prometheus(),
            alerts=Alertmanager(),
            frontend=Frontend(),
            drift=lambda keys: check_drift(keys, repo, kube),
            repo=repo,
            audit_dir=config.audit_dir(),
        )


@dataclass(frozen=True)
class VerifyResult:
    incident_id: str
    contract: str
    passed: bool
    started: str
    ended: str
    checks: tuple[dict[str, Any], ...]
    targets: tuple[str, ...] = ()
    window_s: float = config.DEFAULT_WINDOW_S
    timeout_s: float = config.DEFAULT_TIMEOUT_S
    reason: str | None = None
    history: tuple[dict[str, Any], ...] = field(default=(), repr=False)
    path: str | None = None
    run_id: str = ""  # the run that asked for this verify (EF-05: no replay across runs)
    fix_commit: str | None = None  # full manifests SHA that was verified; None = unresolved

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "incident_id": self.incident_id,
            "run_id": self.run_id,
            "fix_commit": self.fix_commit,
            "contract": self.contract,
            "pass": self.passed,
            "started": self.started,
            "ended": self.ended,
            "checks": list(self.checks),
            "targets": list(self.targets),
            "window_s": self.window_s,
            "timeout_s": self.timeout_s,
            "reason": self.reason,
            "history": list(self.history),
        }

    @property
    def failed_checks(self) -> list[str]:
        return [c["name"] for c in self.checks if not c["pass"]]


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso_ms(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"


def evaluate(
    contract: Contract, ctx: CheckContext, states: dict[str, dict[str, Any]]
) -> list[tuple[str, str, CheckResult]]:
    """One poll: (label, mode, result) per check. A check that raises fails, with the error
    as its detail; one broken data source never crashes the run."""
    results = []
    for spec in contract.checks:
        state = states.setdefault(spec.label, {})
        try:
            result = REGISTRY[spec.check](ctx, spec.params, state)
        except Exception as exc:  # noqa: BLE001 - any failure to observe is a failed check
            result = CheckResult(spec.check, False, None, None, f"error: {exc}")
        results.append((spec.label, spec.mode, result))
    return results


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _summary(results: list[tuple[str, str, CheckResult]]) -> list[dict[str, Any]]:
    return [{**r.to_dict(), "name": label} for label, _, r in results]


def max_gap_s(poll_s: float) -> float:
    """Longest time between two polls that still counts as continuous observation. Longer
    gaps (the host slept, a poll stalled) restart the window."""
    return 3 * poll_s + GAP_SLACK_S


def _history_entry(
    ts: datetime, results: list[tuple[str, str, CheckResult]], gap_s: float | None = None
) -> dict[str, Any]:
    return {
        "ts": iso_ms(ts),
        **({"gap_s": round(gap_s, 1)} if gap_s is not None else {}),
        "checks": [
            {
                "name": label,
                "pass": r.passed,
                "observed": r.observed,
                "detail": r.detail[:DETAIL_IN_HISTORY],
            }
            for label, _, r in results
        ],
    }


def run(
    contract: str,
    incident_id: str,
    targets: tuple[str, ...] | list[str] = (),
    window_s: float = config.DEFAULT_WINDOW_S,
    timeout_s: float = config.DEFAULT_TIMEOUT_S,
    *,
    poll_s: float = config.DEFAULT_POLL_S,
    snapshot: dict[str, Any] | Path | None = None,
    incident: dict[str, Any] | None = None,
    env: ClusterEnv | None = None,
    clock: Callable[[], datetime] = utc_now,
    sleep: Callable[[float], None] = time.sleep,
    out: Path | None | bool = None,
    runlog: bool = True,
    run_id: str | None = None,
    fix_commit: str | None = None,
) -> VerifyResult:
    """Pass only when every check holds continuously for `window_s` (and every `end`
    check holds at the end of it); fail if `timeout_s` passes first.

    The result names the run (`run_id`, default $RUN_ID, else a new id) and the manifests
    commit it verified (`fix_commit`, default the manifests repo's HEAD when polling starts),
    so a consumer can refuse a genuine pass replayed from another run or fix (EF-05)."""
    _validate_args(incident_id, window_s, timeout_s, poll_s)
    run_id = resolve_run_id(run_id)
    if out is not False:
        require_signing_key()  # fail now, not after a 10-minute poll
    spec = get_contract(contract)
    for t in targets:
        parse_target(t)  # fail fast on a malformed target, before touching the cluster
    env = env or ClusterEnv.live()
    if fix_commit is None:
        fix_commit = _head_or_none(env.repo)
    rdir = config.run_dir(incident_id)
    snap = _resolve_snapshot(snapshot, rdir)
    incident = incident if incident is not None else _load_json(rdir / "incident.json")

    started = clock()
    states: dict[str, dict[str, Any]] = {}
    history: list[dict[str, Any]] = []
    streak_start: datetime | None = None
    prev: datetime | None = None
    resolved, reason = _resolve_targets(targets, env)
    last: list[tuple[str, str, CheckResult]] = []
    passed = False
    held = 0.0

    while resolved is not None:
        now = clock()
        ctx = CheckContext(
            kube=env.kube,
            prom=env.prom,
            alerts=env.alerts,
            frontend=env.frontend,
            drift=env.drift,
            targets=resolved,
            incident_id=incident_id,
            repo=env.repo,
            audit_dir=env.audit_dir,
            started_at=started,
            now=now,
            prev_poll_at=prev,
            snapshot=snap,
            incident=incident,
        )
        last = evaluate(spec, ctx, states)
        gap = (now - prev).total_seconds() if prev else 0.0
        unobserved = gap > max_gap_s(poll_s)
        history.append(_history_entry(now, last, gap if unobserved else None))
        continuous_ok = all(r.passed for _, mode, r in last if mode == "continuous")
        end_ok = all(r.passed for _, mode, r in last if mode == "end")
        if unobserved:
            streak_start = None  # nobody watched the gap, so it cannot count as "held"
        streak_start = (streak_start or now) if continuous_ok else None
        held = (now - streak_start).total_seconds() if streak_start else 0.0
        if continuous_ok and end_ok and held >= window_s:
            passed = True
            break
        elapsed = (now - started).total_seconds()
        if elapsed >= timeout_s:
            reason = _timeout_reason(last, held, window_s, timeout_s)
            break
        prev = now
        spent = (clock() - now).total_seconds()  # time the checks themselves took
        sleep(max(0.0, min(poll_s - spent, timeout_s - (elapsed + spent))))

    ended = clock()
    result = VerifyResult(
        incident_id=incident_id,
        contract=contract,
        passed=passed,
        started=iso_ms(started),
        ended=iso_ms(ended),
        checks=_final_checks(last, passed, held, window_s, reason),
        targets=tuple(targets),
        window_s=window_s,
        timeout_s=timeout_s,
        reason=None if passed else reason,
        history=tuple(history),
        run_id=run_id,
        fix_commit=fix_commit,
    )
    if out is not False:
        path = Path(out) if isinstance(out, (str, Path)) else rdir / "verify.json"
        write_result(result, path)
        result = VerifyResult(**{**result.__dict__, "path": str(path)})
    if runlog:
        _write_runlog(result, (ended - started).total_seconds() * 1000)
    return result


def resolve_run_id(run_id: str | None = None) -> str:
    """The run this verify belongs to: `run_id` if given (must be a `run-` id), else $RUN_ID
    when it is one, else a new id (a standalone verify is a run of its own)."""
    from verdict_common.ids import is_valid_id, new_id

    if run_id is not None:
        if not (run_id.startswith("run-") and is_valid_id(run_id)):
            raise ValueError(f"run id must look like run-<12 hex>, got {run_id!r}")
        return run_id
    env = os.environ.get("RUN_ID", "")
    return env if env.startswith("run-") and is_valid_id(env) else new_id("run")


def _head_or_none(repo: Path) -> str | None:
    """Full SHA of the manifests repo's HEAD, or None when it can't be read (no repo)."""
    try:
        return gitops.head(repo)
    except Exception:  # noqa: BLE001 - recorded as null; a binding consumer refuses null
        return None


def _validate_args(incident_id: str, window_s: float, timeout_s: float, poll_s: float) -> None:
    config.check_incident_id(incident_id)
    if window_s < 0 or poll_s <= 0:
        raise ValueError("window must be >= 0 and poll interval > 0")
    if timeout_s < window_s:
        raise ValueError(f"timeout ({timeout_s}s) must be at least the window ({window_s}s)")


def _resolve_snapshot(snapshot: dict | Path | None, rdir: Path) -> dict[str, Any] | None:
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot is not None:
        return json.loads(Path(snapshot).read_text(encoding="utf-8"))
    return _load_json(rdir / "snapshot.json")


def _resolve_targets(targets, env: ClusterEnv) -> tuple[Targets | None, str | None]:
    try:
        return resolve(tuple(targets), env.kube), None
    except Exception as exc:  # noqa: BLE001 - cluster unreachable is a verify failure
        return None, f"could not resolve targets: {exc}"


def _final_checks(
    last: list[tuple[str, str, CheckResult]],
    passed: bool,
    held: float,
    window_s: float,
    reason: str | None,
) -> tuple[dict[str, Any], ...]:
    """The last poll's checks. A failed run always names a failed check: when every check
    passed at the end but had not held for the window, that is `window_held`."""
    if not last:
        return (_error_check(reason),)
    checks = tuple(_summary(last))
    if passed or any(not c["pass"] for c in checks):
        return checks
    window = {
        "name": "window_held",
        "pass": False,
        "observed": round(held, 1),
        "threshold": window_s,
        "detail": f"checks held {held:.0f}s of the {window_s:.0f}s window before the timeout",
    }
    return (*checks, window)


def _error_check(reason: str | None) -> dict[str, Any]:
    return {
        "name": "verify_setup",
        "pass": False,
        "observed": None,
        "threshold": None,
        "detail": reason or "no checks ran",
    }


def _timeout_reason(last, held: float, window_s: float, timeout_s: float) -> str:
    failing = [label for label, _, r in last if not r.passed]
    if failing:
        return f"timeout after {timeout_s:.0f}s; failing at the end: {', '.join(failing)}"
    return f"timeout after {timeout_s:.0f}s; checks held only {held:.0f}s of {window_s:.0f}s"


def write_result(result: VerifyResult, path: Path) -> None:
    write_signed(result.to_json(), path, VERIFY_SCHEMA)


def require_signing_key() -> None:
    """Raise SigningKeyError ("run `make keys`") before anything changes, so a missing or
    unsafe key can never leave Git or the cluster changed without a signed receipt."""
    from verdict_common.signing import load_key

    load_key()


def write_signed(doc: dict[str, Any], path: Path, schema: Path) -> dict[str, Any]:
    """Sign with the platform key (ADD-06), validate the signed document, write atomically.

    Every document verify/ writes goes through here, so the scorer and the approval page
    can refuse anything the agent wrote itself (docs/platform/audit-chain.md).
    """
    from verdict_common.signing import sign, write_json_atomic

    doc_type = schema.name.removesuffix(".schema.json")  # verify, undo, apply, resync
    signed = sign(doc, doc_type=doc_type)
    validate_against(signed, schema)
    write_json_atomic(path, signed)
    return signed


def validate_against(doc: dict[str, Any], schema_path: Path) -> None:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(doc), key=lambda e: e.path)
    if errors:
        details = "; ".join(f"{'/'.join(map(str, e.path))}: {e.message}" for e in errors[:5])
        raise ValueError(f"{schema_path.name} validation failed: {details}")


def runlog_path(incident_id: str) -> Path:
    explicit = os.environ.get("VERDICT_RUNLOG")
    return Path(explicit) if explicit else config.run_dir(incident_id) / "runlog.jsonl"


def write_runlog(
    incident_id: str,
    tool: str,
    args: dict,
    ok: bool,
    summary: str,
    latency_ms: float,
    run_id: str | None = None,
) -> None:
    from verdict_common.ids import is_valid_id, new_id
    from verdict_common.runlog import append_runlog, args_digest

    run_id = run_id or os.environ.get("RUN_ID", "")
    append_runlog(
        runlog_path(incident_id),
        run_id=run_id if is_valid_id(run_id) else new_id("run"),
        incident_id=incident_id,
        component="verify",
        tier="platform",
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=round(max(latency_ms, 0.0), 1),
        tool=tool,
        args_digest=args_digest(args),
        ok=ok,
        result_summary=summary[:300],
        evidence_id=new_id("ev"),
    )


def _write_runlog(result: VerifyResult, latency_ms: float) -> None:
    summary = (
        f"{result.contract}: pass"
        if result.passed
        else f"{result.contract}: fail ({', '.join(result.failed_checks) or result.reason})"
    )
    args = {
        "contract": result.contract,
        "targets": list(result.targets),
        "window_s": result.window_s,
        "timeout_s": result.timeout_s,
    }
    write_runlog(
        result.incident_id,
        "verify.run",
        args,
        result.passed,
        summary,
        latency_ms,
        run_id=result.run_id or None,
    )

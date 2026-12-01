"""Run planned samples: reset -> inject -> wait -> build incident -> collect -> clear."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from verdict_common.cluster import ClusterContextError, ClusterLockTimeout
from verdict_common.runlog import args_digest

from .config import (
    ALERT_TIMEOUT_FACTOR,
    BASELINE_CONTRACT,
    LOCK_RELEASE_GAP_S,
    MIN_ALERT_TIMEOUT_S,
    RESET_RETRIES,
    RUN_LOG_COMPONENT,
    RUN_LOG_TOOL,
)
from .contract import incident_errors
from .guard import HeldOutAccessError, ensure_train
from .leaks import all_findings
from .models import Alert, SampleSpec, Variant, Window, label_row
from .plan import Plan, observation_window_s
from .platform import NotWiredError, Platform
from .store import HistoryStore

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_FAILURES = 5

# Errors that must stop the whole run rather than fail one sample.
FATAL_ERRORS: tuple[type[BaseException], ...] = (
    NotWiredError,
    HeldOutAccessError,
    ClusterContextError,  # wrong kube context: stop at once, don't fail 5 samples first
    ClusterLockTimeout,  # someone else held the lock for 30 min: stop, resume later
)


class SampleFailed(Exception):
    """One sample could not be produced; the run moves on.

    `category` is a fixed word safe for the run log; the message may name a variant.
    """

    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


class RunAborted(Exception):
    """Too many failures in a row; the cluster is probably unhealthy."""


@dataclass(frozen=True)
class RunContext:
    platform: Platform
    store: HistoryStore
    plan: Plan
    run_id: str
    variants: Mapping[str, Variant]
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    echo: Callable[[str], None]


@dataclass(frozen=True)
class _Captured:
    started: float
    t_inject: float
    alert: Alert | None
    t_built: float
    t_cleared: float
    incident: Mapping[str, Any]
    evidence: Any
    load_applied: bool


def _reset_with_retry(platform: Platform) -> None:
    last: Exception | None = None
    for attempt in range(1 + RESET_RETRIES):
        try:
            platform.reset()
            return
        except FATAL_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001 - any reset error is retried once
            last = exc
            log.warning("reset attempt %d failed: %s", attempt + 1, exc)
    raise SampleFailed("reset", f"reset failed {1 + RESET_RETRIES} times: {last}")


def _quiet_window_s(ctx: RunContext, spec: SampleSpec, variant: Variant | None) -> float:
    if spec.window_s is not None:
        return spec.window_s
    return observation_window_s(variant) if variant is not None else ctx.plan.healthy_window_s


def _wait(ctx: RunContext, spec: SampleSpec, variant: Variant | None, since: float) -> Alert | None:
    if variant is None or not variant.expects_alert:
        # Healthy or quiet benign noise: watch a planned window drawn from the same
        # distribution for both, so its length gives nothing away. An alert inside a
        # healthy window is a false alarm and is kept as data.
        # The window counts from injection; inject() may already have spent the onset
        # delay, so only wait for what is left. Healthy samples spend nothing there.
        remaining = max(0.0, _quiet_window_s(ctx, spec, variant) - (ctx.clock() - since))
        return ctx.platform.wait_for_alert(since, remaining)
    timeout = max(MIN_ALERT_TIMEOUT_S, ALERT_TIMEOUT_FACTOR * observation_window_s(variant))
    alert = ctx.platform.wait_for_alert(since, timeout)
    if alert is None:
        raise SampleFailed("no_alert", f"no alert within {timeout:.0f}s")
    return alert


def _capture(ctx: RunContext, spec: SampleSpec, variant: Variant | None) -> _Captured:
    """Everything that touches the cluster, under the lock. Always clears."""
    p = ctx.platform
    with p.cluster_lock():
        started = ctx.clock()
        error: BaseException | None = None
        try:
            _reset_with_retry(p)
            load_applied = p.set_load(spec.users_factor)
            t_inject = ctx.clock()
            if variant is not None:
                p.inject(variant, spec.onset_delay_s)
            alert = _wait(ctx, spec, variant, t_inject)
            # The incident window opens at injection, after the reset, so restarts
            # caused by the reset do not show up as evidence.
            window = Window(start=t_inject, end=ctx.clock(), alert=alert)
            incident = dict(p.build_incident(window))
            t_built = ctx.clock()
            schema_errors = incident_errors(incident)
            if schema_errors:
                raise SampleFailed("schema", f"incident fails schema: {'; '.join(schema_errors)}")
            evidence = p.collect_evidence(incident, window)
        except BaseException as exc:
            error = exc
            raise
        finally:
            try:
                p.clear(variant)
            except FATAL_ERRORS:
                raise
            except Exception as exc:  # noqa: BLE001
                if error is None:
                    raise SampleFailed("clear", f"clear failed: {exc}") from exc
                log.warning("clear failed after an earlier error: %s", exc)
        t_cleared = ctx.clock()
    return _Captured(started, t_inject, alert, t_built, t_cleared, incident, evidence, load_applied)


def _timeline(c: _Captured) -> dict[str, float | None]:
    """Seconds since the sample started (before the reset). The incident window opens at
    t_inject_s. No wall-clock times go in the sample folder."""

    def rel(t: float) -> float:
        return round(t - c.started, 1)

    return {
        "sample_start_s": 0.0,
        "t_inject_s": rel(c.t_inject),
        "first_alert_s": rel(c.alert.fired_at) if c.alert else None,
        "incident_built_s": rel(c.t_built),
        "cleared_s": rel(c.t_cleared),
    }


def _variant_for(ctx: RunContext, spec: SampleSpec) -> Variant | None:
    if spec.kind == "healthy":
        return None
    variant = ctx.variants.get(spec.variant_id or "")
    if variant is None:
        raise SampleFailed(
            "missing_variant",
            f"planned variant {spec.variant_id} is not in the train catalog any more",
        )
    return ensure_train(variant)


def run_sample(ctx: RunContext, spec: SampleSpec) -> dict[str, Any]:
    """Produce one sample. Returns its progress row; never leaves a partial folder."""
    t0 = ctx.clock()
    row: dict[str, Any] = {"sample_id": spec.sample_id, "started_at": t0}
    try:
        variant = _variant_for(ctx, spec)
        captured = _capture(ctx, spec, variant)
        staged = ctx.store.stage_sample(
            spec.sample_id, captured.incident, captured.evidence, _timeline(captured)
        )
        # Leak-check the staged folder; only a clean sample is renamed into place.
        leaks = all_findings(staged, ctx.variants.keys(), ctx.platform.leak_findings(staged))
        if leaks:
            raise SampleFailed("leak", f"leak check: {'; '.join(leaks[:5])}")
        ctx.store.commit_sample(spec.sample_id)
        ctx.store.append_label(label_row(spec, variant))
        row |= {
            "status": "ok",
            "reason": None,
            "category": None,
            "incident_id": captured.incident.get("incident_id"),
            "load_applied": captured.load_applied,
        }
    except FATAL_ERRORS:
        raise
    except Exception as exc:  # noqa: BLE001 - one bad sample must not end an overnight run
        ctx.store.discard([spec.sample_id])
        if isinstance(exc, SampleFailed):
            category, reason = exc.category, str(exc)
        else:
            category, reason = "error", f"{type(exc).__name__}: {exc}"
        row |= {"status": "failed", "reason": reason, "category": category, "incident_id": None}
    row["duration_s"] = round(ctx.clock() - t0, 1)
    return row


def _run_log(ctx: RunContext, row: Mapping[str, Any]) -> bool:
    """Write the run-log line; False (and a warning) if that failed."""
    try:
        # contracts/runlog.schema.json. Only a fixed category word goes in: a failure
        # reason can name a variant, and the run log must never carry ground truth.
        ok = row["status"] == "ok"
        ctx.platform.run_log(
            run_id=ctx.run_id,
            incident_id=row.get("incident_id"),
            component=RUN_LOG_COMPONENT,
            tier="platform",
            model=None,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            latency_ms=float(row["duration_s"]) * 1000,
            tool=RUN_LOG_TOOL,
            args_digest=args_digest({"sample_id": row["sample_id"]}),
            ok=ok,
            result_summary="sample ok" if ok else f"sample failed: {row['category']}",
            evidence_id=ctx.platform.new_id("ev"),
            extra={"sample_id": row["sample_id"]},
        )
    except FATAL_ERRORS:
        raise
    except Exception as exc:  # noqa: BLE001 - logging must not fail the sample
        log.warning("run log write failed for %s: %s", row["sample_id"], exc)
        return False
    return True


def run_pending(ctx: RunContext, pending: Sequence[SampleSpec]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    consecutive_failures = 0
    for i, spec in enumerate(pending, 1):
        row = run_sample(ctx, spec)
        # Run log first: if we crash before the progress row, resume redoes the sample
        # (an extra run-log line) rather than skipping a sample that has none.
        row["run_logged"] = _run_log(ctx, row)
        ctx.store.append_progress(row)
        rows.append(row)
        status = row["status"] if row["status"] == "ok" else f"FAILED ({row['reason']})"
        ctx.echo(
            f"[{i}/{len(pending)}] {spec.sample_id} {status} in {row['duration_s'] / 60:.1f} min"
        )

        consecutive_failures = 0 if row["status"] == "ok" else consecutive_failures + 1
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            raise RunAborted(
                f"{consecutive_failures} samples failed in a row; stopping. "
                "Fix the cluster and use --resume."
            )
        if i < len(pending):
            ctx.sleep(LOCK_RELEASE_GAP_S)  # lock is released here so a waiting session can take it
    return rows


def leave_clean(ctx: RunContext) -> tuple[bool, str]:
    """Reset load, reset the cluster and run the baseline_health contract."""
    p = ctx.platform
    try:
        with p.cluster_lock():
            p.set_load(1.0)
            _reset_with_retry(p)
            ok = p.verify(BASELINE_CONTRACT)
    except FATAL_ERRORS:
        raise
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    return ok, "passed" if ok else f"verify run --contract {BASELINE_CONTRACT} failed"

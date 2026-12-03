"""The boundary between P6 and the work it depends on.

Everything P6 needs from the cluster, the fault suite, verify and the incident
builder goes through ``Platform``. ``ClusterPlatform`` is the live
implementation over P0-P4; ``SimulatedPlatform`` is the in-memory one.

Wiring note: ``verdict_common.cluster.cluster_lock()`` re-enters when this process
already holds it (VERDICT_CLUSTER_LOCK_HELD), so the fault engine's own lock calls
inside a sample are safe.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, Protocol

from verdict_common.cluster import assert_kind_context, cluster_lock, host_port
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog

from .models import Alert, Evidence, LogRef, TimingEstimate, Variant, Window

log = logging.getLogger(__name__)

RUNS_DIR = Path("runs")


class Platform(Protocol):
    # --- P2: fault catalog -------------------------------------------------
    def load_train_variants(self) -> Sequence[Variant]:
        """Train-split variants only. Must not open any held-out file."""
        ...

    def timing_estimate(self) -> TimingEstimate:
        """Typical reset and clear durations, from P2's recorded runs."""
        ...

    # --- P0: shared helpers ----------------------------------------------------
    def new_id(self, prefix: str) -> str: ...

    def cluster_lock(self) -> AbstractContextManager[None]: ...

    def run_log(self, **fields: Any) -> None:
        """Append one run-log line (contracts/runlog.schema.json)."""
        ...

    # --- P1: cluster ------------------------------------------------------
    def reset(self) -> None: ...

    def set_load(self, users_factor: float) -> bool:
        """Scale USERS on the load generator. Return False (and change nothing)
        if that would need a restart."""
        ...

    # --- P2: faults -------------------------------------------------------
    def inject(self, variant: Variant, onset_delay_s: float) -> None: ...

    def clear(self, variant: Variant | None) -> None: ...

    def wait_for_alert(self, since: float, timeout_s: float) -> Alert | None: ...

    # --- P3: verify -------------------------------------------------------
    def verify(self, contract: str) -> bool: ...

    # --- P4: incident builder ----------------------------------------------
    def build_incident(self, window: Window) -> Mapping[str, Any]:
        """A contracts/incident.schema.json incident for the window. The schema needs
        at least one alert, so a window with no alert (healthy, quiet benign noise)
        must carry the always-firing Watchdog alert (severity "none")."""
        ...

    def collect_evidence(self, incident: Mapping[str, Any], window: Window) -> Evidence: ...

    def leak_findings(self, sample_dir: Path) -> Sequence[str]:
        """P4's leak check over one sample folder; empty when clean."""
        ...


class NotWiredError(NotImplementedError):
    """Kept for callers that still catch it; every ClusterPlatform method is wired now."""


# Generic signals only: the same queries for every sample, so the metric set gives nothing away.
_NS = 'namespace="boutique"'
_CT = 'namespace="boutique",container!=""'
_ERR = 'status_code="STATUS_CODE_ERROR"'
METRIC_QUERIES: dict[str, str] = {
    "restarts": f"sum by (pod) (increase(kube_pod_container_status_restarts_total{{{_NS}}}[5m]))",
    "not_ready": f'sum by (pod) (1 - kube_pod_status_ready{{{_NS},condition="true"}})',
    "memory_ws": f"sum by (pod) (container_memory_working_set_bytes{{{_CT}}})",
    "cpu": f"sum by (pod) (rate(container_cpu_usage_seconds_total{{{_CT}}}[2m]))",
    "calls": "sum by (service_name) (rate(traces_span_metrics_calls_total[2m]))",
    "errors": f"sum by (service_name) (rate(traces_span_metrics_calls_total{{{_ERR}}}[2m]))",
}
WATCHDOG = "Watchdog"
NAMESPACE = "boutique"
ALERT_POLL_S = 5.0
LOG_LIMIT_BYTES = 200_000
TRACES_PER_SERVICE = 5
VERIFY_TIMEOUT_S = 900
# Leak words are checked in the files the harness writes. Raw application logs are left to the
# variant-id check (history/leaks.py): upstream log text may say "test" or "latency".
HARNESS_FILES = ("incident.json", "metrics.json", "timeline.json", "traces.json")


def _epoch(ts: str | None) -> float | None:
    from mcp_read.timeutil import parse_ts  # noqa: PLC0415

    dt = parse_ts(ts)
    return dt.timestamp() if dt else None


class ClusterPlatform:
    """The real platform: P2's fault engine, Alertmanager, P4's incident builder, the
    verdict-read backends and P3's verify CLI. The runner holds the cluster lock around a
    sample; the fault engine's own lock calls re-enter it (verdict_common.cluster)."""

    def __init__(
        self,
        runs_dir: Path = RUNS_DIR,
        alertmanager_url: str | None = None,  # default: 127.0.0.1, 9093 + slot offset
        sleep: Any = None,
        clock: Any = None,
    ) -> None:
        import time  # noqa: PLC0415

        self.runs_dir = runs_dir
        alertmanager_url = alertmanager_url or f"http://127.0.0.1:{host_port('alertmanager')}"
        self.alertmanager_url = alertmanager_url.rstrip("/")
        self._sleep = sleep or time.sleep
        self._clock = clock or time.time
        self._run_id: str | None = None
        self._backends: Any = None

    # --- P0 --------------------------------------------------------------------
    def new_id(self, prefix: str) -> str:
        return new_id(prefix)

    @contextmanager
    def cluster_lock(self) -> Iterator[None]:
        with cluster_lock("verdict_eval.history sample"):
            assert_kind_context()  # re-checked once the lock is held
            yield

    def run_log(self, **fields: Any) -> None:
        append_runlog(self.runs_dir / f"{fields['run_id']}.jsonl", **fields)

    # --- P2: catalog -----------------------------------------------------------
    def load_train_variants(self) -> Sequence[Variant]:
        from faults.catalog import load_catalog  # noqa: PLC0415

        cat = load_catalog(include_heldout=False)
        out = []
        for v in cat.select(split="train"):
            gt = cat.ground_truth.get(v.id)
            causes = list(gt.root_causes) if gt else []
            first = causes[0] if causes else None
            name = first.resource.rsplit("/", 1)[-1] if first else ""
            out.append(
                Variant(
                    variant_id=v.id,
                    family=v.family,
                    split="train",
                    label=f"{first.label}:{name}" if first else v.family,
                    method=v.method,
                    onset_delay_s=float(sum(v.onset_delay_s)) / 2,
                    # P2 records no per-variant time-to-alert; half the spec timeout is the
                    # typical alert time on machine A and keeps the alert wait (3x) generous.
                    time_to_alert_s=float(v.timeout_s) / 2,
                    expects_alert=bool(v.expected_alerts),
                    distractor=v.distractor,
                    root_cause={
                        "causes": [
                            {"label": c.label, "resource": c.resource, "container": c.container}
                            for c in causes
                        ]
                    },
                )
            )
        return tuple(sorted(out, key=lambda x: x.variant_id))

    def timing_estimate(self) -> TimingEstimate:
        # Measured on machine A and Sid's Mac (Dec 2): reset ~1 min, clear + health ~1.5 min.
        return TimingEstimate(reset_s=60.0, clear_s=90.0)

    # --- P1 --------------------------------------------------------------------
    def reset(self) -> None:
        from faults import engine  # noqa: PLC0415

        engine.reset_baseline()

    def set_load(self, users_factor: float) -> bool:
        # The load generator reads USERS at start; changing it needs a restart, which the
        # protocol says not to do. Report whether the planned factor is the running one.
        return abs(users_factor - 1.0) < 1e-9

    # --- P2: faults ------------------------------------------------------------
    def inject(self, variant: Variant, onset_delay_s: float) -> None:
        from faults import engine  # noqa: PLC0415

        # The engine draws its own onset delay from the spec (so it stays a P2 decision).
        rec = engine.inject(variant.variant_id, new_id("run"))
        self._run_id = rec.run_id

    def clear(self, variant: Variant | None) -> None:
        from faults import engine  # noqa: PLC0415

        run_id, self._run_id = self._run_id, None
        if run_id is not None:
            engine.clear(run_id)

    def _alerts(self) -> list[dict[str, Any]]:
        import requests  # noqa: PLC0415

        resp = requests.get(
            f"{self.alertmanager_url}/api/v2/alerts",
            params={"active": "true", "silenced": "false", "inhibited": "false"},
            timeout=10,
        )
        resp.raise_for_status()
        return [
            a
            for a in resp.json()
            if a.get("labels", {}).get("alertname") != WATCHDOG
            and a.get("labels", {}).get("namespace", NAMESPACE) == NAMESPACE
        ]

    def _since(self, alerts: list[dict[str, Any]], since: float) -> list[dict[str, Any]]:
        return [a for a in alerts if (_epoch(a.get("startsAt")) or 0.0) >= since - 1.0]

    def wait_for_alert(self, since: float, timeout_s: float) -> Alert | None:
        deadline = self._clock() + timeout_s
        while True:
            try:
                fresh = self._since(self._alerts(), since)
            except Exception as exc:  # noqa: BLE001 - one failed poll is not the end
                log.warning("alertmanager poll failed: %s", exc)
                fresh = []
            if fresh:
                first = min(fresh, key=lambda a: _epoch(a.get("startsAt")) or 0.0)
                return Alert(fired_at=_epoch(first.get("startsAt")) or self._clock(), payload=first)
            if self._clock() >= deadline:
                return None
            self._sleep(min(ALERT_POLL_S, max(0.0, deadline - self._clock())))

    # --- P3 --------------------------------------------------------------------
    def verify(self, contract: str) -> bool:
        import subprocess  # noqa: PLC0415
        import sys  # noqa: PLC0415
        import tempfile  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [
                    sys.executable, "-m", "verify", "run", "--contract", contract,
                    "--incident", new_id("inc"), "--out", str(Path(tmp) / "verify.json"),
                ],
                capture_output=True, text=True, timeout=VERIFY_TIMEOUT_S, check=False,
            )  # fmt: skip
        if proc.returncode != 0:
            log.warning("verify %s failed: %s", contract, (proc.stderr or proc.stdout)[-400:])
        return proc.returncode == 0

    # --- P4 --------------------------------------------------------------------
    def build_incident(self, window: Window) -> Mapping[str, Any]:
        from datetime import UTC, datetime  # noqa: PLC0415

        from incident.app import default_sources_factory  # noqa: PLC0415
        from incident.builder import build_incident  # noqa: PLC0415
        from incident.config import Settings  # noqa: PLC0415
        from incident.grouping import normalize_alert  # noqa: PLC0415

        raw: list[dict[str, Any]] = []
        if window.alert is not None:
            try:
                raw = self._since(self._alerts(), window.start)
            except Exception as exc:  # noqa: BLE001
                log.warning("alertmanager read failed, using the trigger alert only: %s", exc)
            if not raw:
                raw = [dict(window.alert.payload)]
        if not raw:  # healthy or quiet window: the schema needs one alert
            starts = datetime.fromtimestamp(window.start, UTC).isoformat()
            raw = [
                {
                    "labels": {"alertname": WATCHDOG, "severity": "none"},
                    "annotations": {"summary": "Always-firing heartbeat alert."},
                    "startsAt": starts,
                    "status": "firing",
                }
            ]
        alerts = [normalize_alert(a) for a in raw]
        sources = default_sources_factory(Settings.from_env())()
        now = datetime.fromtimestamp(window.end, UTC)
        incident, meta = build_incident(new_id("inc"), alerts, sources, now)
        if meta.get("errors"):
            log.warning("incident built with missing sections: %s", sorted(meta["errors"]))
        return incident

    def _readers(self) -> Any:
        if self._backends is None:
            from mcp_read.server import backends_from_env  # noqa: PLC0415

            self._backends = backends_from_env()
        return self._backends

    def collect_evidence(self, incident: Mapping[str, Any], window: Window) -> Evidence:
        b = self._readers()
        logs: dict[LogRef, str] = {}
        for p in incident.get("log_pointers") or []:
            ref = LogRef(p["pod"], p["container"], bool(p.get("previous")))
            since = _epoch(p.get("since"))
            try:
                logs[ref] = b.kube.pod_logs(
                    p.get("namespace") or NAMESPACE, p["pod"], p["container"],
                    int(max(1.0, window.end - since)) if since else None,
                    None, ref.previous, LOG_LIMIT_BYTES,
                )  # fmt: skip
            except Exception as exc:  # noqa: BLE001 - a pod can be gone already
                logs[ref] = ""
                log.info("no log for %s/%s: %s", p["pod"], p["container"], exc)
        traces: list[Mapping[str, Any]] = []
        for service in sorted({t.get("service") for t in incident.get("trace_pointers") or []}):
            if not service:
                continue
            try:
                traces.extend(
                    b.jaeger.search(service, window.start, window.end, TRACES_PER_SERVICE)
                )
            except Exception as exc:  # noqa: BLE001
                log.info("no traces for %s: %s", service, exc)
        minutes = max(5.0, (window.end - window.start) / 60 + 5)
        metrics: dict[str, Any] = {}
        for name, q in METRIC_QUERIES.items():
            try:
                metrics[name] = b.prom.range_query(q, minutes=minutes, step_s=30, end=window.end)
            except Exception as exc:  # noqa: BLE001
                metrics[name] = {"error": str(exc)[:200]}
        return Evidence(logs=logs, traces=tuple(traces), metrics=metrics)

    def leak_findings(self, sample_dir: Path) -> Sequence[str]:
        from faults.vocab import SUBSTRING_WORDS, find_leaks  # noqa: PLC0415

        out: list[str] = []
        for name in HARNESS_FILES:
            f = sample_dir / name
            if f.is_file():
                out += [f"{name}: {w}" for w in find_leaks(f.read_text(encoding="utf-8"))]
        logs = sample_dir / "logs"
        for f in sorted(logs.iterdir()) if logs.is_dir() else []:
            low = f.read_text(encoding="utf-8", errors="replace").lower()
            out += [f"logs/{f.name}: {w}" for w in SUBSTRING_WORDS if w in low]
        return out


def get_platform(simulate: bool = False) -> Platform:
    if simulate:
        from .simulated import SimulatedPlatform

        return SimulatedPlatform()
    return ClusterPlatform()

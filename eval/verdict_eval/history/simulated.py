"""An in-memory Platform with a virtual clock.

Used by the tests and by ``--simulate`` to run the whole pipeline (plan, run,
validate, summary, package) in seconds without a cluster. It never touches
Kubernetes and its data are made up, but its incidents follow
contracts/incident.schema.json and its run-log lines follow
contracts/runlog.schema.json, so the real contracts are exercised.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from verdict_common.ids import new_id
from verdict_common.runlog import SCHEMA_VERSION, utc_now_iso, validate_runlog_line

from .models import Alert, Evidence, LogRef, TimingEstimate, Variant, Window

NAMESPACE = "boutique"
WATCHDOG = "Watchdog"  # the always-firing alert used when a window has no real alert


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hex(seed: str, n: int) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()[:n]


def default_catalog() -> tuple[Variant, ...]:
    def v(vid: str, family: str, label: str, tta: float, **kw: Any) -> Variant:
        kind, service = label.split(":")
        return Variant(
            variant_id=vid,
            family=family,
            split="train",
            label=label,
            method=kw.pop("method", "chaos"),
            onset_delay_s=kw.pop("onset_delay_s", 20.0),
            time_to_alert_s=tta,
            root_cause={"service": service, "kind": kind},
            **kw,
        )

    return (
        v("sim-oom-cart-01", "oom", "oom:cartservice", 140.0),
        v("sim-oom-rec-02", "oom", "oom:recommendationservice", 160.0),
        v("sim-crash-pay-01", "crashloop", "crashloop:paymentservice", 90.0),
        v("sim-crash-ship-02", "crashloop", "crashloop:shippingservice", 100.0),
        v("sim-lat-cat-01", "latency", "latency:productcatalogservice", 180.0),
        v("sim-lat-cur-02", "latency", "latency:currencyservice", 200.0, distractor="cpu_spike"),
        v("sim-noise-01", "benign_noise", "benign:loadgenerator", 120.0, expects_alert=False),
        v("sim-noise-02", "benign_noise", "benign:frontend", 120.0, expects_alert=False),
    )


@dataclass
class SimulatedPlatform:
    catalog: Sequence[Variant] = field(default_factory=default_catalog)
    reset_failures: int = 0  # the next N resets raise
    silent_variants: frozenset[str] = frozenset()  # never alert
    leak_variant_ids: bool = False  # put the variant id into a log (to test leak checks)
    live_load_change: bool = True
    now: float = 1_800_000_000.0
    calls: list[tuple[str, Any]] = field(default_factory=list)
    run_log_lines: list[dict[str, Any]] = field(default_factory=list)
    lock_held: bool = False
    _injected: Variant | None = None

    # --- virtual time --------------------------------------------------------
    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)

    # --- Platform --------------------------------------------------------------
    def load_train_variants(self) -> Sequence[Variant]:
        return tuple(self.catalog)

    def timing_estimate(self) -> TimingEstimate:
        return TimingEstimate(reset_s=60.0, clear_s=40.0)

    def new_id(self, prefix: str) -> str:
        return new_id(prefix)

    @contextmanager
    def cluster_lock(self) -> Iterator[None]:
        if self.lock_held:
            raise RuntimeError("cluster_lock is not re-entrant (flock on a new fd)")
        self.lock_held = True
        self.calls.append(("lock", None))
        try:
            yield
        finally:
            self.lock_held = False
            self.calls.append(("unlock", None))

    def _require_lock(self, op: str) -> None:
        if not self.lock_held:
            raise RuntimeError(f"{op} called without cluster_lock()")

    def run_log(self, **fields: Any) -> None:
        line = {"schema_version": SCHEMA_VERSION, "ts": utc_now_iso(), **fields}
        validate_runlog_line(line)  # same check append_runlog does
        self.run_log_lines.append(line)

    def reset(self) -> None:
        self._require_lock("reset")
        self.calls.append(("reset", None))
        self.sleep(60.0)
        if self.reset_failures > 0:
            self.reset_failures -= 1
            raise RuntimeError("simulated reset failure: pods not ready")
        self._injected = None

    def set_load(self, users_factor: float) -> bool:
        self._require_lock("set_load")
        self.calls.append(("set_load", users_factor))
        return self.live_load_change

    def inject(self, variant: Variant, onset_delay_s: float) -> None:
        self._require_lock("inject")
        self.calls.append(("inject", variant.variant_id))
        self._injected = variant
        self.sleep(onset_delay_s)

    def clear(self, variant: Variant | None) -> None:
        self._require_lock("clear")
        self.calls.append(("clear", variant.variant_id if variant else None))
        self._injected = None
        self.sleep(40.0)

    def wait_for_alert(self, since: float, timeout_s: float) -> Alert | None:
        v = self._injected
        if v is None or v.variant_id in self.silent_variants or not v.expects_alert:
            self.sleep(timeout_s)
            return None
        delay = v.time_to_alert_s or 120.0
        if delay > timeout_s:
            self.sleep(timeout_s)
            return None
        self.sleep(delay)
        return Alert(
            fired_at=self.now, payload={"name": "HighErrorRate", "service": v.root_cause["service"]}
        )

    def verify(self, contract: str) -> bool:
        self._require_lock("verify")
        self.calls.append(("verify", contract))
        return True

    def build_incident(self, window: Window) -> Mapping[str, Any]:
        if window.alert is not None:
            service = window.alert.payload["service"]
            name, severity, starts = window.alert.payload["name"], "critical", window.alert.fired_at
        else:
            service, name, severity, starts = "frontend", WATCHDOG, "none", window.start
        pod = f"{service}-5d9c7f8b6-{_hex(service, 5)}"
        since, until = iso(window.start), iso(window.end)
        return {
            "schema_version": "0.1",
            "incident_id": new_id("inc"),
            "created_at": until,
            "window": {"start": since, "end": until},
            "alerts": [
                {
                    "name": name,
                    "severity": severity,
                    "status": "firing",
                    "starts_at": iso(starts),
                    "ends_at": None,
                    "labels": {"alertname": name, "service": service, "severity": severity},
                    "annotations": {"summary": f"{name} on {service}."},
                    "fingerprint": _hex(name + service, 16),
                }
            ],
            "pods": [],
            "events": [],
            "log_pointers": [
                {
                    "namespace": NAMESPACE,
                    "pod": pod,
                    "container": "server",
                    "since": since,
                    "until": until,
                    "previous": prev,
                }
                for prev in (False, True)
            ],
            "trace_pointers": [
                {
                    "service": service,
                    "trace_id": _hex(f"{pod}{i}{window.start}", 32),
                    "error": False,
                    "start": since,
                    "duration_ms": 12.5,
                }
                for i in range(3)
            ],
            "recent_commits": [],
            "cluster": {"context": "kind-verdict", "manifests_head": _hex("head", 40)},
        }

    def collect_evidence(self, incident: Mapping[str, Any], window: Window) -> Evidence:
        logs: dict[LogRef, str] = {}
        for p in incident["log_pointers"]:
            text = "level=info msg=request served\n" * 5
            if self.leak_variant_ids and self._injected is not None:
                text += f"debug: {self._injected.variant_id}\n"
            logs[LogRef(p["pod"], p["container"], bool(p["previous"]))] = text
        traces = tuple(
            {
                "trace_id": t["trace_id"],
                "spans": [{"name": "GET /", "duration_ms": t["duration_ms"]}],
            }
            for t in incident["trace_pointers"]
        )
        metrics = {"error_rate": [[0, 0.01], [60, 0.02]], "p95_ms": [[0, 120], [60, 130]]}
        return Evidence(logs=logs, traces=traces, metrics=metrics)

    def leak_findings(self, sample_dir: Path) -> Sequence[str]:
        return []

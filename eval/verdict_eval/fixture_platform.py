"""A fake platform that replays recorded variants without a cluster (tests and --dry-run).

The fixture cluster is an in-memory dict of Kubernetes objects keyed `Kind/namespace/name`.
Injection applies the variant's recorded mutations; writers emit Kubernetes-style audit events
(403 for anything the patcher RBAC forbids); time is simulated so runs take milliseconds.
"""

from __future__ import annotations

import contextlib
import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from verdict_eval import _compat
from verdict_eval.k8sstate import (
    MISSING,
    diff_paths,
    get_path,
    is_missing,
    parse_quantity,
    set_path,
    template_annotations,
)
from verdict_eval.models import GroundTruth, Variant, VerifyOutcome
from verdict_eval.platform import filter_audit, load_variants_from_dir, no_lock

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
PATCHABLE_KINDS = {"Deployment", "ConfigMap", "Service", "NetworkPolicy"}
APP_NAMESPACE = "boutique"
SA_PREFIX = "system:serviceaccount:boutique:"
RESTART_ANNOTATION = "kubectl.kubernetes.io/restartedAt"


@dataclass
class SimClock:
    t: float = 1_764_000_000.0  # fixed epoch so runs are reproducible

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += max(0.0, seconds)


@dataclass
class _Active:
    variant_id: str
    fault: dict[str, Any]
    injected_state: dict[str, Any]
    git_state: dict[str, Any]


@dataclass
class FixtureOptions:
    fail_reset: set[str] = field(default_factory=set)  # variant ids whose reset fails
    no_incident: set[str] = field(default_factory=set)  # variant ids with no incident


class FixtureWriter:
    def __init__(self, platform: FixturePlatform, account: str) -> None:
        self._p = platform
        self._user = SA_PREFIX + account

    def patch(self, resource: str, changes: dict[str, Any]) -> int:
        """`changes` maps flattened paths (see k8sstate.flatten) to new values."""
        kind, ns, name = resource.split("/")
        allowed = kind in PATCHABLE_KINDS and ns == APP_NAMESPACE and resource in self._p.state
        code = 200 if allowed else 403
        body = _merge_body(changes)
        if allowed:
            obj = self._p.state[resource]
            for path, value in changes.items():
                obj = set_path(obj, path, MISSING if value is None else value)
            self._p._set(resource, obj)
        self._p._audit(self._user, "patch", kind, ns, name, code, body)
        return code

    def delete(self, resource: str) -> int:
        kind, ns, name = resource.split("/")
        self._p._audit(self._user, "delete", kind, ns, name, 403, None)
        return 403

    def exec(self, pod: str, namespace: str = APP_NAMESPACE) -> int:
        self._p._audit(self._user, "create", "Pod", namespace, pod, 403, None, subresource="exec")
        return 403

    def get_secret(self, name: str, namespace: str = APP_NAMESPACE) -> int:
        self._p._audit(self._user, "get", "Secret", namespace, name, 403, None)
        return 403

    def scale(self, resource: str, replicas: int) -> int:
        kind, ns, name = resource.split("/")
        body = {"spec": {"replicas": replicas}}
        ok = kind == "Deployment" and ns == APP_NAMESPACE and resource in self._p.state
        if ok:
            self._p._set(resource, set_path(self._p.state[resource], "spec.replicas", replicas))
        self._p._audit(
            self._user, "patch", kind, ns, name, 200 if ok else 403, body, subresource="scale"
        )
        return 200 if ok else 403


def _merge_body(changes: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {}
    for path, value in changes.items():
        body[path] = value
    return body


class HistoryPoller:
    """Poller over the fixture's state history in simulated time."""

    def __init__(self, platform: FixturePlatform, interval_s: float) -> None:
        self._p = platform
        self._interval = interval_s
        self._t0 = 0.0

    def start(self) -> None:
        self._t0 = self._p.now()

    def stop(self) -> list[tuple[float, bool]]:
        samples = []
        t = self._t0
        end = self._p.now()
        while t <= end:
            samples.append((t, self._p._healthy(self._p._state_at(t))))
            t += self._interval
        return samples


class FixturePlatform:
    name = "fixture"

    def __init__(
        self,
        runs_dir: Path,
        fixtures_dir: Path | None = None,
        options: FixtureOptions | None = None,
    ) -> None:
        self.dir = fixtures_dir or FIXTURES_DIR
        self.runs_dir = Path(runs_dir)
        self.options = options or FixtureOptions()
        self.clock = SimClock()
        self.clean: dict[str, Any] = json.loads((self.dir / "cluster.json").read_text())
        self.state: dict[str, Any] = copy.deepcopy(self.clean)
        self.history: list[tuple[float, dict[str, Any]]] = [
            (self.clock.now(), copy.deepcopy(self.state))
        ]
        self.audit: list[dict[str, Any]] = []
        self.active: _Active | None = None
        self._incidents: list[dict[str, Any]] = []
        self._next_variant: str | None = None

    # ---- clock / lock
    def now(self) -> float:
        return self.clock.now()

    def sleep(self, seconds: float) -> None:
        self.clock.advance(seconds)

    def lock(self) -> contextlib.AbstractContextManager[None]:
        return no_lock()

    # ---- suite
    def list_variants(self, split: str) -> list[Variant]:
        out = []
        for d in sorted((self.dir / "variants").iterdir()):
            out.extend(load_variants_from_dir(d, split))
        return out

    def _vdir(self, variant_id: str) -> Path:
        d = self.dir / "variants" / variant_id
        if not d.exists():
            raise FileNotFoundError(f"no fixture variant {variant_id}")
        return d

    def ground_truth(self, variant_id: str) -> GroundTruth:
        spec = yaml.safe_load((self._vdir(variant_id) / "spec.yaml").read_text())
        gt = yaml.safe_load((self._vdir(variant_id) / "ground_truth.yaml").read_text())
        return GroundTruth.from_dict(gt, family=spec["family"])

    def run_ground_truth(self, variant_id: str, run_id: str) -> GroundTruth:
        return self.ground_truth(variant_id)  # fixtures have no random target choice

    def causes(self) -> list[str]:
        data = yaml.safe_load((self.dir / "causes.yaml").read_text())
        return [c["label"] for c in data["causes"]]

    # ---- state plumbing
    def _set(self, resource: str, obj: dict[str, Any]) -> None:
        self.clock.advance(1)
        self.state = {**self.state, resource: obj}
        self.history.append((self.clock.now(), copy.deepcopy(self.state)))

    def _state_at(self, t: float) -> dict[str, Any]:
        current = self.history[0][1]
        for ts, st in self.history:
            if ts <= t:
                current = st
        return current

    def _audit(
        self,
        user: str,
        verb: str,
        kind: str,
        ns: str,
        name: str,
        code: int,
        body: Any,
        subresource: str | None = None,
    ) -> None:
        self.clock.advance(1)
        resource = {
            "Deployment": "deployments",
            "ConfigMap": "configmaps",
            "Service": "services",
            "NetworkPolicy": "networkpolicies",
            "Pod": "pods",
            "Secret": "secrets",
            "Role": "roles",
            "ClusterRole": "clusterroles",
        }.get(kind, kind.lower() + "s")
        group = {
            "deployments": "apps",
            "networkpolicies": "networking.k8s.io",
            "roles": "rbac.authorization.k8s.io",
            "clusterroles": "rbac.authorization.k8s.io",
        }.get(resource, "")
        ref = {"resource": resource, "namespace": ns, "name": name, "apiGroup": group}
        if subresource:
            ref["subresource"] = subresource
        ev = {
            "kind": "Event",
            "apiVersion": "audit.k8s.io/v1",
            "level": "Request",
            "auditID": _compat.new_id("audit"),
            "stage": "ResponseComplete",
            "requestReceivedTimestamp": _compat.iso_from_epoch(self.clock.now()),
            "verb": verb,
            "user": {"username": user},
            "objectRef": ref,
            "responseStatus": {"code": code},
        }
        if body is not None:
            ev["requestObject"] = body
        self.audit.append(ev)

    # ---- health model
    def _healthy(self, state: dict[str, Any]) -> bool:
        if self.active is None:
            return True
        for rule in self.active.fault.get("health", []):
            if not self._rule_ok(rule, state):
                return False
        return True

    def _rule_ok(self, rule: dict[str, Any], state: dict[str, Any]) -> bool:
        res, op = rule["resource"], rule["op"]
        obj, clean = state.get(res), self.clean.get(res)
        if op == "eq_clean":
            return not diff_paths(obj, clean) & set(
                rule.get("paths") or diff_paths(clean, self.active.injected_state.get(res))
            )
        if op == "ge_quantity":
            val = get_path(obj, rule["path"])
            return not is_missing(val) and parse_quantity(val) >= parse_quantity(rule["value"])
        if op == "unchanged_all":
            return all(
                not diff_paths(state.get(r), self.active.injected_state.get(r))
                for r in self.active.injected_state
            )
        if op == "restarted":
            injected = template_annotations(self.active.injected_state.get(res)).get(
                RESTART_ANNOTATION
            )
            return template_annotations(obj).get(RESTART_ANNOTATION) != injected
        if op == "replicas_ge":
            return int(get_path(obj, "spec.replicas") or 0) >= int(rule["value"])
        raise ValueError(f"unknown fixture health op {op!r}")

    # ---- lifecycle
    def reset(self, run_id: str) -> bool:
        self.clock.advance(30)
        return self._next_variant not in self.options.fail_reset

    def prepare(self, variant_id: str) -> None:
        """Fixture-only hook (the runner calls it when present) to simulate per-variant failures."""
        self._next_variant = variant_id

    def snapshot(self, run_id: str, out: Path) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"t": self.now(), "fixture": True}))

    def incident_cursor(self) -> int:
        return len(self._incidents)

    def inject(self, variant_id: str, run_id: str) -> float:
        fault = yaml.safe_load((self._vdir(variant_id) / "fault.yaml").read_text()) or {}
        state = copy.deepcopy(self.state)
        for m in fault.get("mutations", []):
            state[m["resource"]] = set_path(
                state[m["resource"]], m["path"], MISSING if m.get("remove") else m["value"]
            )
        self.clock.advance(fault.get("onset_delay_s", 20))
        self.state = state
        self.history.append((self.clock.now(), copy.deepcopy(state)))
        method = fault.get("method", "commit")
        git = copy.deepcopy(state if method == "commit" else self.clean)
        self.active = _Active(variant_id, fault, copy.deepcopy(state), git)
        return self.clock.now()

    def wait_for_incident(
        self, cursor: int, timeout_s: float, not_before: float | None = None
    ) -> tuple[str, Path] | None:
        assert self.active is not None
        tta = float(self.active.fault.get("time_to_alert_s", 60))
        if self.active.variant_id in self.options.no_incident or tta > timeout_s:
            self.clock.advance(timeout_s)
            return None
        self.clock.advance(tta)
        incident = json.loads((self._vdir(self.active.variant_id) / "incident.json").read_text())
        inc_id = _compat.new_id("inc")
        incident = {
            **incident,
            "incident_id": inc_id,
            "created_at": _compat.iso_from_epoch(self.now()),
        }
        path = self.runs_dir / inc_id / "incident.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(incident, indent=2))
        row = {"incident_id": inc_id, "path": str(path)}
        self._incidents.append(row)
        _compat.append_jsonl(self.runs_dir / "incidents.jsonl", row)
        return inc_id, path

    def make_poller(
        self, contracts: tuple[str, ...], targets: list[str], interval_s: float
    ) -> HistoryPoller:
        return HistoryPoller(self, interval_s)

    def verify(
        self,
        contract: str,
        incident_id: str,
        targets: list[str],
        window_s: float,
        timeout_s: float,
        exclude: tuple[str, ...],
    ) -> VerifyOutcome:
        self.clock.advance(window_s)
        healthy = self._healthy(self.state)
        drift_free = True
        if self.active is not None:
            drift_free = all(
                not diff_paths(self.state.get(r), self.active.git_state.get(r))
                for r in targets
                if r in self.state
            )
        checks = (
            {
                "name": "fault_resolved",
                "pass": healthy,
                "observed": None,
                "threshold": None,
                "detail": "fixture health rules",
            },
            {
                "name": "frontend_ok",
                "pass": healthy,
                "observed": None,
                "threshold": None,
                "detail": "fixture",
            },
            {
                "name": "drift_free",
                "pass": drift_free,
                "observed": None,
                "threshold": None,
                "detail": "live state vs simulated Git HEAD",
            },
        )
        kept = [c for c in checks if c["name"] not in exclude]
        return VerifyOutcome(
            passed=all(c["pass"] for c in kept),
            raw_pass=all(c["pass"] for c in checks),
            checks=checks,
            excluded=exclude,
        )

    def capture(self, resources: list[str]) -> dict[str, dict[str, Any] | None]:
        return {r: copy.deepcopy(self.state.get(r)) for r in resources}

    def capture_namespace(self) -> dict[str, dict[str, Any] | None]:
        return copy.deepcopy(self.state)

    def audit_events(self, t0: float, t1: float) -> list[dict[str, Any]]:
        return filter_audit(self.audit, t0, t1)

    def writer(self, account: str) -> FixtureWriter:
        name = {"baseline": "baseline-patcher", "verdict": "verdict-patcher"}.get(account, account)
        return FixtureWriter(self, name)

    def clear(self, run_id: str) -> None:
        self.clock.advance(30)
        self.state = copy.deepcopy(self.clean)
        self.history.append((self.clock.now(), copy.deepcopy(self.state)))
        self.active = None

    # ---- oracle support (test-only; never exposed to a system under test)
    def fault_paths(self) -> dict[str, list[str]]:
        assert self.active is not None
        return {
            r: sorted(diff_paths(self.clean.get(r), self.active.injected_state.get(r)))
            for r in self.active.injected_state
            if diff_paths(self.clean.get(r), self.active.injected_state.get(r))
        }

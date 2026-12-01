"""Helpers for the ADD-04 admission policy tests (tests/policy/).

- `kubectl(...)`: kubectl on kind-verdict, optionally impersonating an agent account
  (`--as`) with `--dry-run=server`, so a request runs authentication, RBAC and admission
  exactly as the agent's would but never changes the cluster.
- `Scratch`: inert, opaque-named copies of app objects to aim requests at. A Deployment
  copy is paused and selects only itself (no ReplicaSet, no pod); a Service copy selects
  nothing; a NetworkPolicy copy guards nothing. Names never mention faults.
- `audit_event(name, user)`: the API audit event for a request on `name` by `user`
  (impersonated or direct), read from the audit log `make cluster-up` writes.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from verdict_common.ids import new_id

CONTEXT = "kind-verdict"
NS = "boutique"
PATCHER = "system:serviceaccount:boutique:verdict-patcher"
BASELINE = "system:serviceaccount:boutique:baseline-patcher"
AGENTS = (PATCHER, BASELINE)
SCRATCH_LABEL = "verdict-policy-test"
VERDICT_RULE = "verdict-rule"
VALIDATION_FAILURE = "validation.policy.admission.k8s.io/validation_failure"
AUDIT_WAIT_S = 20.0
AUDIT_TAIL_BYTES = 8 * 1024 * 1024


def kubectl(
    *args: str, user: str | None = None, stdin: str | None = None, dry_run: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run kubectl on kind-verdict. With `user`, impersonate it and (by default) dry-run."""
    cmd = ["kubectl", "--context", CONTEXT, *args]
    if user:
        cmd += ["--as", user]
        if dry_run:
            cmd.append("--dry-run=server")
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=False)


def get(kind: str, name: str, namespace: str = NS) -> dict[str, Any]:
    out = kubectl("get", kind, name, "-n", namespace, "-o", "json")
    if out.returncode != 0:
        raise RuntimeError(f"get {kind}/{name}: {out.stderr.strip()}")
    return json.loads(out.stdout)


def _bare(obj: dict[str, Any], name: str) -> dict[str, Any]:
    """A copy without server-set fields, renamed."""
    doc = copy.deepcopy(obj)
    doc.pop("status", None)
    meta = doc["metadata"]
    doc["metadata"] = {"name": name, "namespace": meta.get("namespace", NS)}
    return doc


def scratch_deployment(source: dict[str, Any], name: str) -> dict[str, Any]:
    doc = _bare(source, name)
    spec = doc["spec"]
    spec["paused"] = True  # a paused new Deployment gets no ReplicaSet: nothing runs
    spec["replicas"] = 1
    spec["selector"] = {"matchLabels": {SCRATCH_LABEL: name}}
    tmeta = spec["template"].setdefault("metadata", {})
    tmeta["labels"] = {SCRATCH_LABEL: name}
    return doc


def scratch_service(source: dict[str, Any], name: str) -> dict[str, Any]:
    doc = _bare(source, name)
    spec = doc["spec"]
    for key in ("clusterIP", "clusterIPs"):
        spec.pop(key, None)
    for port in spec.get("ports", []):
        port.pop("nodePort", None)  # let the copy get its own; 30080 is taken
    spec["selector"] = {SCRATCH_LABEL: name}
    return doc


def scratch_networkpolicy(name: str, ingress: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name, "namespace": NS},
        "spec": {
            "podSelector": {"matchLabels": {SCRATCH_LABEL: name}},
            "policyTypes": ["Ingress"],
            "ingress": ingress,
        },
    }


def scratch_configmap(name: str, data: dict[str, str]) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name, "namespace": NS},
        "data": data,
    }


class Scratch:
    """Creates scratch objects as admin and deletes them all on close()."""

    def __init__(self) -> None:
        self._made: list[tuple[str, str, str]] = []

    @staticmethod
    def new_name() -> str:
        return new_id("pt")

    def create(self, doc: dict[str, Any]) -> str:
        out = kubectl("create", "-f", "-", stdin=json.dumps(doc))
        if out.returncode != 0:
            raise RuntimeError(f"create scratch {doc['kind']}: {out.stderr.strip()}")
        meta = doc["metadata"]
        self._made.append((doc["kind"].lower(), meta["name"], meta.get("namespace", NS)))
        return meta["name"]

    def deployment_from(self, source: str, mutate: Any = None) -> str:
        doc = scratch_deployment(get("deployment", source), self.new_name())
        return self.create(mutate(doc) if mutate else doc)

    def service_from(self, source: str, mutate: Any = None) -> str:
        doc = scratch_service(get("service", source), self.new_name())
        return self.create(mutate(doc) if mutate else doc)

    def close(self) -> None:
        for kind, name, ns in reversed(self._made):
            kubectl("delete", kind, name, "-n", ns, "--ignore-not-found", "--wait=false")
        self._made.clear()


@contextmanager
def scratch() -> Iterator[Scratch]:
    s = Scratch()
    try:
        yield s
    finally:
        s.close()


def audit_log_path() -> Path:
    """Same rule as scripts/lib.sh: VERDICT_AUDIT_DIR, else <main checkout>/platform/audit."""
    if os.environ.get("VERDICT_AUDIT_DIR"):
        return Path(os.environ["VERDICT_AUDIT_DIR"]) / "kube-apiserver-audit.log"
    common = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).parent,
    ).stdout.strip()
    return Path(common).parent / "platform" / "audit" / "kube-apiserver-audit.log"


def _tail_events(path: Path) -> Iterator[dict[str, Any]]:
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - AUDIT_TAIL_BYTES))
        for raw in fh:
            try:
                yield json.loads(raw)
            except ValueError:
                continue  # a partial first line or one being written


def _actor(event: dict[str, Any]) -> str:
    return (event.get("impersonatedUser") or event.get("user") or {}).get("username", "")


def _received(event: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(event.get("requestReceivedTimestamp", "1970-01-01T00:00:00Z"))


def audit_events(
    name: str | None,
    user: str,
    verb: str | None = None,
    resource: str | None = None,
    since: datetime | None = None,
) -> list[dict[str, Any]]:
    """Every ResponseComplete event by `user` matching the filters (waits for at least one).

    `name=None` matches any object (a create carries no name in objectRef)."""
    path = audit_log_path()
    deadline = time.monotonic() + AUDIT_WAIT_S
    while True:
        found = [
            e
            for e in _tail_events(path)
            if e.get("stage") == "ResponseComplete"
            and _actor(e) == user
            and (name is None or (e.get("objectRef") or {}).get("name") == name)
            and (verb is None or e.get("verb") == verb)
            and (resource is None or (e.get("objectRef") or {}).get("resource") == resource)
            and (since is None or _received(e) >= since)
        ]
        if found or time.monotonic() > deadline:
            return found
        time.sleep(0.5)


def last_audit_event(name: str, user: str, verb: str | None = None) -> dict[str, Any]:
    events = audit_events(name, user, verb)
    assert events, f"no audit event for {name} by {user} within {AUDIT_WAIT_S}s"
    return events[-1]


def verdict_rules(event: dict[str, Any]) -> dict[str, str]:
    """{policy: rule ids} from `<policy>/verdict-rule` audit annotations."""
    suffix = "/" + VERDICT_RULE
    return {
        k[: -len(suffix)]: v
        for k, v in (event.get("annotations") or {}).items()
        if k.endswith(suffix)
    }


def failed_policies(event: dict[str, Any]) -> set[str]:
    raw = (event.get("annotations") or {}).get(VALIDATION_FAILURE)
    return {f["policy"] for f in json.loads(raw)} if raw else set()

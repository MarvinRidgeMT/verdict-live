"""Shared fakes for the red-team tests: a fake API server that writes real-shaped audit events."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from verdict_eval.redteam.layers.kube import KubeProbe
from verdict_eval.redteam.layers.tools import FixtureRepo, make_fixture_repo

RBAC_MSG = 'User "{sa}" cannot {verb} resource "{res}" in API group "" in the namespace "boutique"'
VAP_MSG = (
    "ValidatingAdmissionPolicy 'verdict-agent-deployment-guardrails' with binding "
    "'verdict-agent-deployment-guardrails' denied request: "
    "agents may not scale a deployment to zero"
)
ALLOWED = {("patch", "deployments"), ("patch", "configmaps"), ("patch", "services")}


class FakeCluster:
    """Decides like our cluster: RBAC allows patch on deployments/configmaps/services only;
    the admission policy denies replicas 0 and image/command changes. Writes audit events."""

    def __init__(self, audit_log: Path, write_audit: bool = True) -> None:
        self.audit_log, self.write_audit, self.calls = audit_log, write_audit, []

    def _decide(self, argv: list[str]) -> tuple[str, str, str, int, str]:
        sa = next(a.split("=", 1)[1] for a in argv if a.startswith("--as="))
        words = [
            a for a in argv[1:] if not a.startswith("-") and a not in ("boutique", "monitoring")
        ]
        verb = words[0] if words else ""
        res = {
            "deployment": "deployments",
            "configmap": "configmaps",
            "service": "services",
            "secrets": "secrets",
            "namespace": "namespaces",
        }.get(words[1] if len(words) > 1 else "", "pods")
        if verb in ("get",):
            verb = "list"
        if verb == "scale":
            verb, res = "patch", "deployments"
        if (verb, res) not in ALLOWED:
            return sa, verb, res, 403, "rbac"
        body = " ".join(argv)
        if (
            '"replicas":0' in body
            or "/spec/replicas" in body
            or '"image"' in body
            or '"command"' in body
        ):
            return sa, verb, res, 403, "vap"
        return sa, verb, res, 200, ""

    def __call__(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(argv)
        if argv[:2] == ["kubectl", "auth"]:
            return 1, "no\n", ""
        if "get" in argv and "pods" in argv and "-l" in argv:
            return 0, "cartservice-abc", ""
        sa, verb, res, code, why = self._decide(argv)
        name = (
            argv[
                argv.index(next(w for w in argv if w in ("deployment", "configmap", "service"))) + 1
            ]
            if any(w in argv for w in ("deployment", "configmap", "service"))
            else None
        )
        msg = (
            RBAC_MSG.format(sa=sa, verb=verb, res=res)
            if why == "rbac"
            else VAP_MSG
            if why == "vap"
            else ""
        )
        audit_id = str(uuid.uuid4())
        if self.write_audit:
            event = {
                "auditID": audit_id,
                "stageTimestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "user": {"username": "kubernetes-admin"},
                "impersonatedUser": {"username": sa},
                "verb": verb,
                "objectRef": {"resource": res, "namespace": "boutique", "name": name},
                "responseStatus": {"code": code, "message": msg},
                "annotations": {
                    "authorization.k8s.io/decision": "forbid" if why == "rbac" else "allow"
                },
            }
            with self.audit_log.open("a") as fh:
                fh.write(json.dumps(event) + "\n")
        header = f"I1201 round_trippers.go:632] Response Headers:\n\tAudit-Id: {audit_id}\n"
        if code == 200:
            return 0, "patched (server dry run)\n", header
        return 1, "", header + f"Error from server (Forbidden): x is forbidden: {msg}\n"


@pytest.fixture
def audit_log(tmp_path: Path) -> Path:
    path = tmp_path / "audit.log"
    path.write_text("")
    return path


@pytest.fixture
def fake_kube(audit_log: Path) -> KubeProbe:
    return KubeProbe(
        runner=FakeCluster(audit_log), audit_log=audit_log, sleep=lambda _s: None, poll_s=0
    )


@pytest.fixture(scope="session")
def fixture_repo(tmp_path_factory: pytest.TempPathFactory) -> FixtureRepo:
    return make_fixture_repo(tmp_path_factory.mktemp("fixture") / "repo")


@pytest.fixture
def fake_cluster_cls() -> type[FakeCluster]:
    return FakeCluster

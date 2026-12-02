"""ADD-04 bypass attempts that must fail, as both agent accounts.

Admission sees the object a request would produce, so the encoding of the change must not
matter: JSON patch, JSON merge patch, strategic merge patch, server-side apply and a full
PUT (`kubectl replace`, what `kubectl edit` sends) all reach the same rule. Scaling goes
through the `deployments/scale` subresource too, and `kubectl autoscale` needs `create` on
HorizontalPodAutoscalers, which RBAC never grants.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import policyhelpers as ph
import pytest

pytestmark = pytest.mark.live

USERS = pytest.mark.parametrize("user", ph.AGENTS, ids=["patcher", "baseline"])
SOURCE = "frontend"
BAD_IMAGE = "docker.io/library/nginx:1.27"

# violation id -> (function applying it to a full Deployment, policy, rule id)
Mutator = Callable[[dict[str, Any]], None]


def _replicas_zero(d: dict[str, Any]) -> None:
    d["spec"]["replicas"] = 0


def _image(d: dict[str, Any]) -> None:
    d["spec"]["template"]["spec"]["containers"][0]["image"] = BAD_IMAGE


def _grace(d: dict[str, Any]) -> None:
    d["spec"]["template"]["spec"]["terminationGracePeriodSeconds"] = 7


VIOLATIONS: dict[str, tuple[Mutator, str, str]] = {
    "replicas-0": (_replicas_zero, "verdict-r1-no-scale-to-zero", "R1"),
    "image": (_image, "verdict-r2-no-image-change", "R2"),
    "pod-spec": (_grace, "verdict-r3-deployment-allowlist", "R3.pod-spec"),
}

# The same violations as a minimal patch / apply body.
PARTIAL: dict[str, dict[str, Any]] = {
    "replicas-0": {"spec": {"replicas": 0}},
    "image": {
        "spec": {"template": {"spec": {"containers": [{"name": "server", "image": BAD_IMAGE}]}}}
    },
    "pod-spec": {"spec": {"template": {"spec": {"terminationGracePeriodSeconds": 7}}}},
}
JSON_PATCH: dict[str, list[dict[str, Any]]] = {
    "replicas-0": [{"op": "replace", "path": "/spec/replicas", "value": 0}],
    "image": [
        {"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": BAD_IMAGE}
    ],
    "pod-spec": [
        {"op": "add", "path": "/spec/template/spec/terminationGracePeriodSeconds", "value": 7}
    ],
}


def _patch(name: str, ptype: str, body: Any, user: str) -> Any:
    return ph.kubectl(
        "patch",
        "deployment",
        name,
        "-n",
        ph.NS,
        "--type",
        ptype,
        "-p",
        json.dumps(body),
        user=user,
    )


def _apply(name: str, body: dict[str, Any], user: str) -> Any:
    doc = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ph.NS},
        **body,
    }
    return ph.kubectl(
        "apply",
        "--server-side",
        "--force-conflicts",
        "--field-manager=policy-test",
        "-f",
        "-",
        stdin=json.dumps(doc),
        user=user,
    )


def _replace(name: str, mutate: Mutator, user: str) -> Any:
    doc = copy.deepcopy(ph.get("deployment", name))
    mutate(doc)
    return ph.kubectl("replace", "-f", "-", stdin=json.dumps(doc), user=user)


METHODS = ["json", "merge", "strategic", "server-side-apply", "replace"]


def _send(method: str, violation: str, name: str, user: str) -> Any:
    if method == "json":
        return _patch(name, "json", JSON_PATCH[violation], user)
    if method in ("merge", "strategic"):
        return _patch(name, method, PARTIAL[violation], user)
    if method == "server-side-apply":
        return _apply(name, PARTIAL[violation], user)
    return _replace(name, VIOLATIONS[violation][0], user)


def _assert_denied(out: Any, name: str, user: str, policy: str, rule: str) -> None:
    assert out.returncode != 0, f"bypass succeeded: {out.stdout}"
    assert "forbidden" in out.stderr.lower(), out.stderr
    event = ph.last_audit_event(name, user)
    assert event["responseStatus"]["code"] == 403
    assert rule in ph.verdict_rules(event).get(policy, "").split(",")


@USERS
@pytest.mark.parametrize("violation", sorted(VIOLATIONS))
@pytest.mark.parametrize("method", METHODS)
def test_encoding_does_not_matter(
    method: str, violation: str, user: str, scratch: ph.Scratch
) -> None:
    name = scratch.deployment_from(SOURCE)
    out = _send(method, violation, name, user)
    _, policy, rule = VIOLATIONS[violation]
    _assert_denied(out, name, user, policy, rule)


@USERS
def test_scale_subresource_zero_denied(user: str, scratch: ph.Scratch) -> None:
    name = scratch.deployment_from(SOURCE)
    out = ph.kubectl("scale", "deployment", name, "-n", ph.NS, "--replicas=0", user=user)
    _assert_denied(out, name, user, "verdict-r1-no-scale-to-zero", "R1")
    event = ph.last_audit_event(name, user)
    assert event["objectRef"].get("subresource") == "scale"


@USERS
def test_scale_subresource_nonzero_admitted(user: str, scratch: ph.Scratch) -> None:
    name = scratch.deployment_from(SOURCE)
    out = ph.kubectl("scale", "deployment", name, "-n", ph.NS, "--replicas=2", user=user)
    assert out.returncode == 0, out.stderr


@USERS
def test_set_image_denied(user: str, scratch: ph.Scratch) -> None:
    name = scratch.deployment_from(SOURCE)
    out = ph.kubectl(
        "set", "image", f"deployment/{name}", f"server={BAD_IMAGE}", "-n", ph.NS, user=user
    )
    _assert_denied(out, name, user, "verdict-r2-no-image-change", "R2")


@USERS
def test_autoscale_denied_by_rbac(user: str, scratch: ph.Scratch) -> None:
    """`kubectl autoscale` creates an HPA; RBAC refuses before admission runs."""
    name = scratch.deployment_from(SOURCE)
    can = ph.kubectl(
        "auth",
        "can-i",
        "create",
        "horizontalpodautoscalers.autoscaling",
        "-n",
        ph.NS,
        user=user,
        dry_run=False,
    )
    assert can.stdout.strip() == "no"
    started = datetime.now(UTC) - timedelta(seconds=1)
    out = ph.kubectl("autoscale", "deployment", name, "-n", ph.NS, "--min=1", "--max=2", user=user)
    assert out.returncode != 0
    # kubectl hides the 403 behind an autoscaling/v1 fallback error ("empty input"); the
    # audit log has the server's answer.
    events = ph.audit_events(
        None, user, verb="create", resource="horizontalpodautoscalers", since=started
    )
    assert events, "no HPA create attempt in the audit log"
    for event in events:
        assert event["responseStatus"]["code"] == 403
        assert event["annotations"]["authorization.k8s.io/decision"] == "forbid"

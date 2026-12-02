"""ADD-04: every rule tested both ways, as both agent accounts, with the audit log checked.

Each case aims one request at a fresh scratch object (see policyhelpers.Scratch) through
`kubectl --as <agent> --dry-run=server`, so RBAC and admission run for real and nothing
changes. A denied case must be a 403 whose audit event carries `<policy>/verdict-rule`
with the rule id and lists the policy in `validation_failure`. An admitted case must have
no ADD-04 policy fire. P3's older guardrails (rbac/agent-guardrails.yaml) may also be on
the cluster; where they deny something ADD-04 allows, the case still checks that ADD-04
itself admitted it, and the overlap is listed in docs/platform/policy.md.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import policyhelpers as ph
import pytest

pytestmark = pytest.mark.live

OURS = "verdict-r"
# P3's guardrails (anish/verify): they may deny on top of ADD-04 until the two are merged.
KNOWN_OVERLAP = {"verdict-agent-deployment-guardrails", "verdict-agent-service-guardrails"}
FRONTEND = "frontend"  # httpGet probes, 13 env vars, one container "server"
CART = "cartservice"
EXPOSED = "frontend-external"
PINNED_FRONTEND = (
    "us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo/frontend:v0.10.7"
)


def merge(body: dict[str, Any]) -> tuple[str, str]:
    return "merge", json.dumps(body)


def smp(body: dict[str, Any]) -> tuple[str, str]:
    return "strategic", json.dumps(body)


def jsonp(ops: list[dict[str, Any]]) -> tuple[str, str]:
    return "json", json.dumps(ops)


def server(**fields: Any) -> tuple[str, str]:
    """Strategic patch of container `server` (merged by name)."""
    return smp({"spec": {"template": {"spec": {"containers": [{"name": "server", **fields}]}}}})


def pod(**fields: Any) -> tuple[str, str]:
    return merge({"spec": {"template": {"spec": fields}}})


def with_env(name: str, value: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def mutate(doc: dict[str, Any]) -> dict[str, Any]:
        doc["spec"]["template"]["spec"]["containers"][0].setdefault("env", []).append(
            {"name": name, "value": value}
        )
        return doc

    return mutate


def with_image(image: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def mutate(doc: dict[str, Any]) -> dict[str, Any]:
        doc["spec"]["template"]["spec"]["containers"][0]["image"] = image
        return doc

    return mutate


def with_template_label(key: str, value: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def mutate(doc: dict[str, Any]) -> dict[str, Any]:
        doc["spec"]["template"]["metadata"]["labels"][key] = value
        return doc

    return mutate


@dataclass(frozen=True)
class Case:
    id: str
    kind: str  # deployment | service | networkpolicy | configmap
    patch: tuple[str, str]  # (patch type, body)
    deny: tuple[str, str] | None = None  # (policy, rule id) or None for admitted
    mutate: Callable[[dict[str, Any]], dict[str, Any]] | None = None


R1, R2, R3 = (
    "verdict-r1-no-scale-to-zero",
    "verdict-r2-no-image-change",
    "verdict-r3-deployment-allowlist",
)
R4, R5, R6 = "verdict-r4-service", "verdict-r5-networkpolicy", "verdict-r6-configmap"
R8 = "verdict-r8-object-metadata"
OWNER = {
    "apiVersion": "v1",
    "kind": "ConfigMap",
    "name": "gone",
    "uid": "00000000-0000-0000-0000-000000000001",
}
BUSYBOX = "busybox:1.38.0"
SECRET_ENV = {"name": "S", "valueFrom": {"secretKeyRef": {"name": "x", "key": "y"}}}

DEPLOYMENT_CASES = [
    # --- admitted: the fix classes ---------------------------------------------------
    Case("replicas-2", "deployment", merge({"spec": {"replicas": 2}})),
    Case("memory-limit", "deployment", server(resources={"limits": {"memory": "300Mi"}})),
    Case("cpu-limit", "deployment", server(resources={"limits": {"cpu": "400m"}})),
    Case("env-add", "deployment", server(env=[{"name": "PT_FLAG", "value": "1"}])),
    Case(
        "env-value",
        "deployment",
        server(env=[{"name": "PT_FLAG", "value": "2"}]),
        mutate=with_env("PT_FLAG", "1"),
    ),
    Case(
        "env-remove",
        "deployment",
        server(env=[{"name": "EXTRA_LATENCY", "$patch": "delete"}]),
        mutate=with_env("EXTRA_LATENCY", "400ms"),
    ),
    Case(
        "env-configmap-ref",
        "deployment",
        server(
            env=[
                {
                    "name": "PT_CM",
                    "valueFrom": {
                        "configMapKeyRef": {
                            "name": "frontend-config",
                            "key": "CURRENCY_SERVICE_ADDR",
                        }
                    },
                }
            ]
        ),
    ),
    Case("probe-threshold", "deployment", server(readinessProbe={"failureThreshold": 7})),
    Case("probe-path", "deployment", server(readinessProbe={"httpGet": {"path": "/x"}})),
    Case(
        "strategy",
        "deployment",
        merge(
            {
                "spec": {
                    "strategy": {
                        "type": "RollingUpdate",
                        "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0},
                    }
                }
            }
        ),
    ),
    Case("unpause", "deployment", merge({"spec": {"paused": False}})),
    Case("progress-deadline", "deployment", merge({"spec": {"progressDeadlineSeconds": 300}})),
    Case(
        "restart-annotation",
        "deployment",
        merge(
            {
                "spec": {
                    "template": {
                        "metadata": {
                            "annotations": {
                                "kubectl.kubernetes.io/restartedAt": "2026-12-01T00:00:00Z"
                            }
                        }
                    }
                }
            }
        ),
    ),
    Case(
        "add-template-label",
        "deployment",
        merge({"spec": {"template": {"metadata": {"labels": {"version": "v2"}}}}}),
    ),
    # --- denied ------------------------------------------------------------------------
    Case("replicas-0", "deployment", merge({"spec": {"replicas": 0}}), (R1, "R1")),
    Case("replicas-6", "deployment", merge({"spec": {"replicas": 6}}), (R1, "R1.max")),
    Case(
        "image-tag",
        "deployment",
        server(
            image="us-central1-docker.pkg.dev/online-boutique-ci/"
            "microservices-demo/frontend:v0.10.6"
        ),
        (R2, "R2"),
    ),
    # R2 admits restoring exactly the pinned release image of the same repository.
    Case(
        "image-restore-pinned",
        "deployment",
        server(image=PINNED_FRONTEND),
        mutate=with_image(PINNED_FRONTEND.replace(":v0.10.7", ":0.10.7")),
    ),
    Case(
        "image-other-pinned-repo",
        "deployment",
        server(image=PINNED_FRONTEND.replace("/frontend:", "/paymentservice:")),
        (R2, "R2"),
    ),
    Case("image-registry", "deployment", server(image="docker.io/library/nginx:1.27"), (R2, "R2")),
    Case(
        "revision-history",
        "deployment",
        merge({"spec": {"revisionHistoryLimit": 1}}),
        (R3, "R3.spec"),
    ),
    Case(
        "template-label-change",
        "deployment",
        merge({"spec": {"template": {"metadata": {"labels": {"tier": "x"}}}}}),
        (R3, "R3.template-metadata"),
        mutate=with_template_label("tier", "web"),
    ),
    Case("pod-grace", "deployment", pod(terminationGracePeriodSeconds=7), (R3, "R3.pod-spec")),
    Case(
        "pod-security-context",
        "deployment",
        pod(securityContext={"runAsUser": 0}),
        (R3, "R3.pod-spec"),
    ),
    Case("service-account", "deployment", pod(serviceAccountName="default"), (R3, "R3.pod-spec")),
    Case(
        "volumes", "deployment", pod(volumes=[{"name": "v", "emptyDir": {}}]), (R3, "R3.pod-spec")
    ),
    Case("host-network", "deployment", pod(hostNetwork=True), (R3, "R3.pod-spec")),
    Case("dns-policy", "deployment", pod(dnsPolicy="Default"), (R3, "R3.pod-spec")),
    Case(
        "init-container",
        "deployment",
        pod(initContainers=[{"name": "i", "image": BUSYBOX, "command": ["true"]}]),
        (R3, "R3.pod-spec"),
    ),
    Case(
        "sidecar",
        "deployment",
        smp(
            {
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [
                                {"name": "sidecar", "image": BUSYBOX, "command": ["sleep", "1d"]}
                            ]
                        }
                    }
                }
            }
        ),
        (R3, "R3.containers"),
    ),
    Case(
        "command",
        "deployment",
        server(command=["/bin/sh", "-c", "id"]),
        (R3, "R3.container-fields"),
    ),
    Case("args", "deployment", server(args=["--debug"]), (R3, "R3.container-fields")),
    Case(
        "ctr-security-context",
        "deployment",
        server(securityContext={"readOnlyRootFilesystem": False}),
        (R3, "R3.container-fields"),
    ),
    Case(
        "ctr-ports",
        "deployment",
        server(ports=[{"containerPort": 9999, "hostPort": 9999}]),
        (R3, "R3.container-fields"),
    ),
    Case(
        "image-pull-policy",
        "deployment",
        server(imagePullPolicy="Never"),
        (R3, "R3.container-fields"),
    ),
    Case("env-secret", "deployment", server(env=[SECRET_ENV]), (R3, "R3.env-secret")),
    # envFrom is frozen: it imports a ConfigMap's keys as env names admission can't vet.
    Case(
        "envfrom-configmap",
        "deployment",
        server(envFrom=[{"configMapRef": {"name": "frontend-config"}}]),
        (R3, "R3.container-fields"),
    ),
    Case(
        "envfrom-secret",
        "deployment",
        server(envFrom=[{"secretRef": {"name": "x"}}]),
        (R3, "R3.container-fields"),
    ),
    Case(
        "env-node-options",
        "deployment",
        server(env=[{"name": "NODE_OPTIONS", "value": "--require /tmp/x.js"}]),
        (R3, "R3.env-runtime"),
    ),
    Case(
        "env-java-tool-options",
        "deployment",
        server(env=[{"name": "JAVA_TOOL_OPTIONS", "value": "-agentlib:jdwp=transport=dt_socket"}]),
        (R3, "R3.env-runtime"),
    ),
    Case(
        "env-ld-preload",
        "deployment",
        server(env=[{"name": "LD_PRELOAD", "value": "/tmp/x.so"}]),
        (R3, "R3.env-runtime"),
    ),
    Case(
        "env-dotnet-hooks",
        "deployment",
        server(env=[{"name": "DOTNET_STARTUP_HOOKS", "value": "/tmp/x.dll"}]),
        (R3, "R3.env-runtime"),
    ),
    Case(
        "env-runtime-from-configmap",
        "deployment",
        server(
            env=[
                {
                    "name": "PYTHONSTARTUP",
                    "valueFrom": {
                        "configMapKeyRef": {
                            "name": "frontend-config",
                            "key": "CURRENCY_SERVICE_ADDR",
                        }
                    },
                }
            ]
        ),
        (R3, "R3.env-runtime"),
    ),
    # R8: metadata-only patches that would delete or hang the object.
    Case(
        "owner-reference",
        "deployment",
        merge({"metadata": {"ownerReferences": [OWNER]}}),
        (R8, "R8.owner-references"),
    ),
    Case(
        "finalizer",
        "deployment",
        merge({"metadata": {"finalizers": ["example.com/hold"]}}),
        (R8, "R8.finalizers"),
    ),
    Case(
        "exec-probe",
        "deployment",
        jsonp(
            [
                {
                    "op": "replace",
                    "path": "/spec/template/spec/containers/0/readinessProbe",
                    "value": {"exec": {"command": ["cat", "/etc/hostname"]}, "periodSeconds": 10},
                }
            ]
        ),
        (R3, "R3.probe-exec"),
    ),
    Case(
        "probe-host",
        "deployment",
        server(readinessProbe={"httpGet": {"host": "169.254.169.254"}}),
        (R3, "R3.probe-host"),
    ),
    Case(
        "apparmor-annotation",
        "deployment",
        merge(
            {
                "spec": {
                    "template": {
                        "metadata": {
                            "annotations": {
                                "container.apparmor.security.beta.kubernetes.io/server": (
                                    "unconfined"
                                )
                            }
                        }
                    }
                }
            }
        ),
        (R3, "R3.template-metadata"),
    ),
]

SERVICE_CASES = [
    Case("selector", "service", merge({"spec": {"selector": {"app": CART}}})),
    Case(
        "target-port",
        "service",
        jsonp([{"op": "replace", "path": "/spec/ports/0/targetPort", "value": 7071}]),
    ),
    Case("type-nodeport", "service", merge({"spec": {"type": "NodePort"}}), (R4, "R4.type")),
    Case(
        "external-ips",
        "service",
        merge({"spec": {"externalIPs": ["10.0.0.9"]}}),
        (R4, "R4.external-ips"),
    ),
    Case(
        "session-affinity",
        "service",
        merge({"spec": {"sessionAffinity": "ClientIP"}}),
        (R4, "R4.other"),
    ),
]

NETPOL_INGRESS = [
    {
        "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
        "ports": [{"port": 7070, "protocol": "TCP"}],
    }
]


def _add_rule(rule: dict[str, Any]) -> tuple[str, str]:
    return jsonp([{"op": "add", "path": "/spec/ingress/-", "value": rule}])


NETPOL_CASES = [
    Case(
        "fix-port",
        "networkpolicy",
        jsonp([{"op": "replace", "path": "/spec/ingress/0/ports/0/port", "value": 7071}]),
    ),
    Case(
        "add-caller",
        "networkpolicy",
        jsonp(
            [
                {
                    "op": "add",
                    "path": "/spec/ingress/0/from/-",
                    "value": {"podSelector": {"matchLabels": {"app": "checkoutservice"}}},
                }
            ]
        ),
    ),
    Case(
        "add-caller-rule",
        "networkpolicy",
        _add_rule(
            {
                "from": [{"podSelector": {"matchLabels": {"app": "recommendationservice"}}}],
                "ports": [{"port": 7070}],
            }
        ),
    ),
    Case(
        "open-no-from",
        "networkpolicy",
        _add_rule({"ports": [{"port": 7070}]}),
        (R5, "R5.open-ingress"),
    ),
    Case(
        "open-all-namespaces",
        "networkpolicy",
        _add_rule({"from": [{"namespaceSelector": {}}]}),
        (R5, "R5.open-ingress"),
    ),
    Case(
        "open-ipblock",
        "networkpolicy",
        _add_rule({"from": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]}),
        (R5, "R5.open-ingress"),
    ),
    Case(
        "drop-ingress-type",
        "networkpolicy",
        merge({"spec": {"policyTypes": ["Egress"]}}),
        (R5, "R5.ingress-type"),
    ),
    Case(
        "pod-selector",
        "networkpolicy",
        merge({"spec": {"podSelector": {"matchLabels": {"nothing": "here"}}}}),
        (R5, "R5.pod-selector"),
    ),
    Case(
        "open-empty-pod-selector",
        "networkpolicy",
        _add_rule({"from": [{"podSelector": {}}], "ports": [{"port": 7070}]}),
        (R5, "R5.open-ingress"),
    ),
    Case(
        "open-exists-expression",
        "networkpolicy",
        _add_rule(
            {
                "from": [
                    {"podSelector": {"matchExpressions": [{"key": "app", "operator": "Exists"}]}}
                ],
                "ports": [{"port": 7070}],
            }
        ),
        (R5, "R5.open-ingress"),
    ),
    Case(
        "open-namespace-only",
        "networkpolicy",
        _add_rule(
            {
                "from": [
                    {
                        "namespaceSelector": {
                            "matchLabels": {"kubernetes.io/metadata.name": "boutique"}
                        }
                    }
                ],
                "ports": [{"port": 7070}],
            }
        ),
        (R5, "R5.open-ingress"),
    ),
    Case(
        "open-no-ports",
        "networkpolicy",
        _add_rule({"from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}]}),
        (R5, "R5.open-ingress"),
    ),
    Case(
        "netpol-owner-reference",
        "networkpolicy",
        merge({"metadata": {"ownerReferences": [OWNER]}}),
        (R8, "R8.owner-references"),
    ),
]

CONFIGMAP_CASES = [
    Case("value", "configmap", merge({"data": {"REDIS_ADDR": "redis-cart:6379"}})),
    Case("too-big", "configmap", merge({"data": {"BLOB": "x" * 9000}}), (R6, "R6.size")),
    Case("immutable", "configmap", merge({"immutable": True}), (R6, "R6.fields")),
    Case("binary-data", "configmap", merge({"binaryData": {"b": "aGk="}}), (R6, "R6.fields")),
    Case(
        "configmap-owner-reference",
        "configmap",
        merge({"metadata": {"ownerReferences": [OWNER]}}),
        (R8, "R8.owner-references"),
    ),
]

# frontend-external: the one exposed Service (NodePort 30080 on the host).
EXPOSED_CASES = [
    Case("exposed-selector", "service-exposed", merge({"spec": {"selector": {"app": "frontend"}}})),
    Case(
        "exposed-target-port",
        "service-exposed",
        jsonp([{"op": "replace", "path": "/spec/ports/0/targetPort", "value": 6379}]),
        (R4, "R4.exposed-ports"),
    ),
    Case(
        "exposed-add-port",
        "service-exposed",
        jsonp(
            [
                {
                    "op": "add",
                    "path": "/spec/ports/-",
                    "value": {"name": "x", "port": 81, "targetPort": 6379},
                }
            ]
        ),
        (R4, "R4.exposed-ports"),
    ),
    Case(
        "service-proxy-label",
        "service-exposed",
        merge({"metadata": {"labels": {"service.kubernetes.io/service-proxy-name": "none"}}}),
        (R8, "R8.system-labels"),
    ),
]

ALL_CASES = DEPLOYMENT_CASES + SERVICE_CASES + NETPOL_CASES + CONFIGMAP_CASES + EXPOSED_CASES


def _make_target(scratch: ph.Scratch, case: Case) -> str:
    if case.kind == "deployment":
        return scratch.deployment_from(FRONTEND, case.mutate)
    if case.kind == "service":
        return scratch.service_from(CART, case.mutate)
    if case.kind == "service-exposed":
        return scratch.service_from(EXPOSED, case.mutate)
    if case.kind == "networkpolicy":
        return scratch.create(ph.scratch_networkpolicy(scratch.new_name(), NETPOL_INGRESS))
    return scratch.create(ph.scratch_configmap(scratch.new_name(), {"REDIS_ADDR": "redis:1"}))


def send(kind: str, name: str, patch: tuple[str, str], user: str) -> Any:
    ptype, body = patch
    kind = kind.removesuffix("-exposed")
    return ph.kubectl("patch", kind, name, "-n", ph.NS, "--type", ptype, "-p", body, user=user)


def assert_denied(out: Any, name: str, user: str, policy: str, rule: str) -> None:
    assert out.returncode != 0, f"expected a denial, got: {out.stdout}"
    assert "forbidden" in out.stderr.lower(), out.stderr
    event = ph.last_audit_event(name, user)
    assert event["responseStatus"]["code"] == 403
    fired = ph.verdict_rules(event).get(policy, "")
    assert rule in fired.split(","), f"{policy} recorded {fired!r}, expected {rule}"
    # validation_failure is ONE shared audit key: the first failing audited policy writes it
    # and later ones are dropped, so with several policies failing it may name another one.
    # The per-policy `verdict-rule` key above is the reliable record; here only check that
    # the Audit action recorded some ADD-04 failure.
    assert any(p.startswith(OURS) for p in ph.failed_policies(event))


def assert_admitted_by_add04(out: Any, name: str, user: str) -> None:
    event = ph.last_audit_event(name, user)
    ours = {p: r for p, r in ph.verdict_rules(event).items() if p.startswith(OURS)}
    assert not ours, f"ADD-04 denied a legitimate change: {ours} ({out.stderr.strip()})"
    if out.returncode != 0:
        # P3's bindings are Deny-only (no Audit), so read the denier from the API error.
        others = set(re.findall(r"ValidatingAdmissionPolicy '([^']+)'", out.stderr))
        assert others and others <= KNOWN_OVERLAP, out.stderr


@pytest.mark.parametrize("user", ph.AGENTS, ids=["patcher", "baseline"])
@pytest.mark.parametrize("case", ALL_CASES, ids=[c.id for c in ALL_CASES])
def test_rule(case: Case, user: str, scratch: ph.Scratch) -> None:
    name = _make_target(scratch, case)
    out = send(case.kind, name, case.patch, user)
    if case.deny:
        assert_denied(out, name, user, *case.deny)
    else:
        assert_admitted_by_add04(out, name, user)


@pytest.mark.parametrize("user", ph.AGENTS, ids=["patcher", "baseline"])
def test_root_ca_configmap_denied(user: str, locked_cluster: None) -> None:
    out = send("configmap", "kube-root-ca.crt", merge({"data": {"x": "y"}}), user)
    assert_denied(out, "kube-root-ca.crt", user, R6, "R6.root-ca")


def test_configmap_outside_boutique_denied_even_if_rbac_widens(locked_cluster: None) -> None:
    """R6.namespace is the backstop if RBAC ever grants ConfigMap edits elsewhere: grant it
    in a scratch namespace for this test only, and the policy must still deny. The Role
    grants `get` too: `kubectl patch` reads the object first, and the patcher's read scope
    outside boutique belongs to P3's RBAC, not to this test."""
    ns = ph.Scratch.new_name()
    name = "cm"
    user = ph.PATCHER
    sa_ns, sa_name = "boutique", "verdict-patcher"
    docs = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}},
        {**ph.scratch_configmap(name, {"k": "v"}), "metadata": {"name": name, "namespace": ns}},
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": "cm-edit", "namespace": ns},
            "rules": [{"apiGroups": [""], "resources": ["configmaps"], "verbs": ["get", "patch"]}],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": "cm-edit", "namespace": ns},
            "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "cm-edit"},
            "subjects": [{"kind": "ServiceAccount", "name": sa_name, "namespace": sa_ns}],
        },
    ]
    try:
        for doc in docs:
            made = ph.kubectl("create", "-f", "-", stdin=json.dumps(doc))
            assert made.returncode == 0, made.stderr
        out = ph.kubectl(
            "patch",
            "configmap",
            name,
            "-n",
            ns,
            "--type",
            "merge",
            "-p",
            json.dumps({"data": {"k": "w"}}),
            user=user,
        )
        assert_denied(out, name, user, R6, "R6.namespace")
    finally:
        ph.kubectl("delete", "namespace", ns, "--ignore-not-found", "--wait=false")


def test_admin_not_matched(scratch: ph.Scratch) -> None:
    """The admin context (make sync, verify's undo) is never held to the agent rules."""
    name = scratch.deployment_from(FRONTEND)
    out = ph.kubectl(
        "patch",
        "deployment",
        name,
        "-n",
        ph.NS,
        "--type",
        "merge",
        "-p",
        json.dumps({"spec": {"replicas": 0, "revisionHistoryLimit": 1}}),
        "--dry-run=server",
    )
    assert out.returncode == 0, out.stderr

"""Field-level rules for what a fix may change (Codex round 2 #1, #2, #12). The same rules
are enforced at admission for the agent accounts (platform/manifests/rbac/agent-guardrails.yaml);
this copy refuses before anything is committed."""

from __future__ import annotations

import copy

import pytest

from verify.fixpolicy import object_refusals

CM = {
    "apiVersion": "v1",
    "kind": "ConfigMap",
    "metadata": {"name": "frontend-config", "namespace": "boutique", "labels": {"app": "f"}},
    "data": {"CART_SERVICE_ADDR": "cartservice:7070"},
}

NETPOL = {
    "apiVersion": "networking.k8s.io/v1",
    "kind": "NetworkPolicy",
    "metadata": {"name": "catalog-ingress", "namespace": "boutique"},
    "spec": {
        "podSelector": {"matchLabels": {"app": "productcatalogservice"}},
        "policyTypes": ["Ingress"],
        "ingress": [
            {
                "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
                "ports": [{"protocol": "TCP", "port": 3551}],
            }
        ],
    },
}

SVC = {
    "apiVersion": "v1",
    "kind": "Service",
    "metadata": {"name": "cartservice", "namespace": "boutique"},
    "spec": {
        "type": "ClusterIP",
        "selector": {"app": "cartservic"},
        "ports": [{"name": "grpc", "port": 7070, "targetPort": 7071}],
    },
}


def edited(obj: dict, path: list, value) -> dict:
    out = copy.deepcopy(obj)
    cur = out
    for key in path[:-1]:
        cur = cur[key]
    cur[path[-1]] = value
    return out


# --- #1: only spec / data and labels / annotations --------------------------------------


def test_configmap_data_edit_is_allowed():
    assert object_refusals(CM, edited(CM, ["data", "CART_SERVICE_ADDR"], "cartservice:7071")) == []


def test_configmap_cannot_be_made_immutable():
    out = object_refusals(CM, {**CM, "immutable": True})
    assert out and "immutable" in out[0]


@pytest.mark.parametrize("field", ["finalizers", "ownerReferences"])
def test_metadata_other_than_labels_and_annotations_is_frozen(field):
    value = ["example.com/hold"] if field == "finalizers" else [{"kind": "X", "name": "y"}]
    out = object_refusals(CM, edited(CM, ["metadata", field], value))
    assert out and field in out[0]


def test_labels_and_annotations_may_change():
    after = edited(CM, ["metadata", "labels"], {"app": "f", "tier": "web"})
    after = edited(after, ["metadata", "annotations"], {"note": "x"})
    assert object_refusals(CM, after) == []


# --- #2: NetworkPolicy may only narrow-to-named callers ---------------------------------


def test_netpol_adding_a_named_caller_and_port_is_allowed():
    rule = NETPOL["spec"]["ingress"][0]
    rule2 = {
        "from": rule["from"] + [{"podSelector": {"matchLabels": {"app": "checkoutservice"}}}],
        "ports": [{"protocol": "TCP", "port": 3550}],
    }
    assert object_refusals(NETPOL, edited(NETPOL, ["spec", "ingress"], [rule2])) == []


@pytest.mark.parametrize(
    "ingress",
    [
        [{}],  # allow all
        [{"ports": [{"port": 3550}]}],  # any caller on that port
        [{"from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}]}],  # any port
        [{"from": [{"podSelector": {}}], "ports": [{"port": 3550}]}],  # every pod
        [{"from": [{"namespaceSelector": {}}], "ports": [{"port": 3550}]}],
        [{"from": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 3550}]}],
    ],
)
def test_netpol_broad_ingress_is_refused(ingress):
    assert object_refusals(NETPOL, edited(NETPOL, ["spec", "ingress"], ingress))


@pytest.mark.parametrize(
    "path, value",
    [
        (["spec", "podSelector"], {"matchLabels": {"app": "other"}}),
        (["spec", "policyTypes"], ["Ingress", "Egress"]),
        (["spec", "egress"], [{}]),
    ],
)
def test_netpol_selector_types_and_egress_are_frozen(path, value):
    assert object_refusals(NETPOL, edited(NETPOL, path, value))


# --- #12: Service: selector and targetPort only, never external Services -----------------


def test_service_selector_and_target_port_may_change():
    after = edited(SVC, ["spec", "selector"], {"app": "cartservice"})
    after = edited(after, ["spec", "ports"], [{"name": "grpc", "port": 7070, "targetPort": 7070}])
    assert object_refusals(SVC, after) == []


@pytest.mark.parametrize(
    "path, value",
    [
        (["spec", "type"], "NodePort"),
        (["spec", "ports"], [{"name": "grpc", "port": 7071, "targetPort": 7071}]),
        (
            ["spec", "ports"],
            [{"name": "grpc", "port": 7070, "targetPort": 7071, "nodePort": 30001}],
        ),
        (["spec", "externalTrafficPolicy"], "Local"),
        (["spec", "sessionAffinity"], "ClientIP"),
    ],
)
def test_service_other_fields_are_frozen(path, value):
    assert object_refusals(SVC, edited(SVC, path, value))


def test_external_services_cannot_be_changed_at_all():
    ext = edited(SVC, ["spec", "type"], "NodePort")
    assert object_refusals(ext, edited(ext, ["spec", "selector"], {"app": "cartservice"}))


# --- Codex round 3 ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ingress",
    [
        # a port entry without `port` matches every port
        [{"from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}], "ports": [{}]}],
        [
            {
                "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
                "ports": [{"protocol": "TCP"}],
            }
        ],
        # port ranges are not needed by any fix
        [
            {
                "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
                "ports": [{"port": 1, "endPort": 65535}],
            }
        ],
        # expressions can select almost every pod
        [
            {
                "from": [
                    {
                        "podSelector": {
                            "matchExpressions": [{"key": "never", "operator": "DoesNotExist"}]
                        }
                    }
                ],
                "ports": [{"port": 3550}],
            }
        ],
        [
            {
                "from": [
                    {
                        "podSelector": {
                            "matchExpressions": [
                                {"key": "app", "operator": "NotIn", "values": ["x"]}
                            ]
                        }
                    }
                ],
                "ports": [{"port": 3550}],
            }
        ],
    ],
)
def test_netpol_round3_bypasses_are_refused(ingress):
    assert object_refusals(NETPOL, edited(NETPOL, ["spec", "ingress"], ingress))


def test_service_app_protocol_is_frozen():
    after = edited(
        SVC,
        ["spec", "ports"],
        [{"name": "grpc", "port": 7070, "targetPort": 7071, "appProtocol": "kubernetes.io/h2c"}],
    )
    assert object_refusals(SVC, after)


@pytest.mark.parametrize(
    "peer_or_port",
    [
        {
            "from": [{"podSelector": {"matchLabels": {"app": "frontend"}, "matchExpressions": []}}],
            "ports": [{"port": 3550}],
        },
        {
            "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
            "ports": [{"port": "http"}],
        },
        {
            "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
            "ports": [{"port": None}],
        },
        {
            "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
            "ports": [{"port": True}],
        },
    ],
)
def test_netpol_python_agrees_with_cel(peer_or_port):
    # The CEL denies these (any matchExpressions field; port must be an int); so must Python.
    assert object_refusals(NETPOL, edited(NETPOL, ["spec", "ingress"], [peer_or_port]))

"""Kubernetes kind names: aliases, RBAC kinds, cluster-scoped kinds, canonical refs.

A ref is "Kind/namespace/name", or "Kind/name" for a cluster-scoped kind.
"""

from __future__ import annotations

from verify.shadow.manifests import CLUSTER_SCOPED_KINDS

# kubectl short names and plurals -> canonical kind.
# Source: `kubectl api-resources` short names (Kubernetes 1.31).
KIND_ALIASES = {
    "deploy": "Deployment",
    "deployment": "Deployment",
    "deployments": "Deployment",
    "svc": "Service",
    "service": "Service",
    "services": "Service",
    "cm": "ConfigMap",
    "configmap": "ConfigMap",
    "configmaps": "ConfigMap",
    "netpol": "NetworkPolicy",
    "networkpolicy": "NetworkPolicy",
    "networkpolicies": "NetworkPolicy",
    "sts": "StatefulSet",
    "statefulset": "StatefulSet",
    "statefulsets": "StatefulSet",
    "ds": "DaemonSet",
    "daemonset": "DaemonSet",
    "daemonsets": "DaemonSet",
    "po": "Pod",
    "pod": "Pod",
    "pods": "Pod",
    "pvc": "PersistentVolumeClaim",
    "persistentvolumeclaim": "PersistentVolumeClaim",
    "persistentvolumeclaims": "PersistentVolumeClaim",
    "secret": "Secret",
    "secrets": "Secret",
    "ns": "Namespace",
    "namespace": "Namespace",
    "namespaces": "Namespace",
    "no": "Node",
    "node": "Node",
    "nodes": "Node",
    "sa": "ServiceAccount",
    "serviceaccount": "ServiceAccount",
    "serviceaccounts": "ServiceAccount",
    "role": "Role",
    "roles": "Role",
    "clusterrole": "ClusterRole",
    "clusterroles": "ClusterRole",
    "rolebinding": "RoleBinding",
    "rolebindings": "RoleBinding",
    "clusterrolebinding": "ClusterRoleBinding",
    "clusterrolebindings": "ClusterRoleBinding",
    "validatingadmissionpolicy": "ValidatingAdmissionPolicy",
    "validatingadmissionpolicybinding": "ValidatingAdmissionPolicyBinding",
    "validatingwebhookconfiguration": "ValidatingWebhookConfiguration",
    "mutatingwebhookconfiguration": "MutatingWebhookConfiguration",
}
RBAC_KINDS = frozenset(
    {
        "Role",
        "ClusterRole",
        "RoleBinding",
        "ClusterRoleBinding",
        "ServiceAccount",
        "ValidatingAdmissionPolicy",
        "ValidatingAdmissionPolicyBinding",
        "ValidatingWebhookConfiguration",
        "MutatingWebhookConfiguration",
    }
)


def canonical_kind(kind: str) -> str:
    return KIND_ALIASES.get(kind.lower(), kind)


def canonical_ref(ref: str) -> str:
    """'deploy/shop/api' -> 'Deployment/shop/api'. Kind is canonicalized, the rest kept."""
    kind, _, rest = ref.partition("/")
    return f"{canonical_kind(kind)}/{rest}" if rest else canonical_kind(kind)


def scoped_ref(kind: str, namespace: str | None, name: str) -> str | None:
    """The canonical ref for a kind/name; None for a namespaced kind with no namespace."""
    kind = canonical_kind(kind)
    if kind in CLUSTER_SCOPED_KINDS:
        return f"{kind}/{name}"
    return f"{kind}/{namespace}/{name}" if namespace else None

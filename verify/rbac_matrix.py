"""The RBAC permission matrix: one table, used three ways.

- verify/tests/test_rbac_static.py evaluates the manifests in platform/manifests/rbac/
  against it offline (the YAML really grants exactly this);
- verify/tests/test_rbac_live.py asks the API server (`kubectl auth can-i` through each
  account's own kubeconfig) and asserts the same answers;
- `python -m verify.rbac_matrix` prints the Markdown table in docs/platform/rbac.md.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from verify.config import REPO_ROOT

RBAC_DIR = REPO_ROOT / "platform" / "manifests" / "rbac"
ACCOUNTS = ("reader", "patcher", "baseline", "shadow")
SA = {
    "reader": ("boutique", "verdict-reader"),
    "patcher": ("boutique", "verdict-patcher"),
    "baseline": ("boutique", "baseline-patcher"),
    "shadow": ("verdict-shadow", "verdict-shadow"),
}
READ = frozenset({"reader", "patcher", "baseline"})
WRITE = frozenset({"patcher", "baseline"})
SHADOW = frozenset({"shadow"})
NOBODY: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Row:
    verb: str
    resource: str  # plural, as in RBAC rules
    group: str = ""
    subresource: str = ""
    namespace: str | None = "boutique"  # None = cluster-scoped
    allowed: frozenset[str] = NOBODY
    why: str = ""

    @property
    def label(self) -> str:
        res = f"{self.resource}.{self.group}" if self.group else self.resource
        return f"{res}/{self.subresource}" if self.subresource else res

    def can_i_args(self) -> list[str]:
        res = f"{self.resource}.{self.group}" if self.group else self.resource
        args = ["auth", "can-i", self.verb, res]
        if self.subresource:
            args += ["--subresource", self.subresource]
        if self.namespace:
            args += ["-n", self.namespace]
        return args


MATRIX: tuple[Row, ...] = (
    # reads
    Row("get", "pods", allowed=READ, why="evidence"),
    Row("list", "pods", namespace="kube-system", why="reads stay in the app namespace"),
    Row("get", "pods", subresource="log", allowed=READ, why="logs as evidence"),
    Row("list", "events", namespace="monitoring"),
    Row(
        "get",
        "configmaps",
        namespace="kube-system",
        why="ConfigMaps elsewhere may hold credentials",
    ),
    Row("get", "pods", namespace="monitoring", subresource="log", why="logs elsewhere too"),
    Row("list", "namespaces", namespace=None, allowed=READ),
    Row("list", "nodes", namespace=None, allowed=READ, why="node pressure"),
    Row("list", "endpointslices", "discovery.k8s.io", allowed=READ),
    Row("list", "deployments", "apps", allowed=READ),
    Row("list", "networkpolicies", "networking.k8s.io", allowed=READ),
    Row("list", "configmaps", allowed=READ),
    Row("get", "pods", namespace="verdict-shadow", allowed=SHADOW),
    # never
    Row("get", "secrets", why="no secrets, ever"),
    Row("list", "secrets", namespace="kube-system"),
    Row("get", "secrets", namespace="verdict-shadow"),
    Row("create", "pods", subresource="exec", why="no exec"),
    Row("create", "pods", subresource="exec", namespace="verdict-shadow"),
    Row("create", "pods", subresource="portforward"),
    Row("create", "deployments", "apps", why="fixes never create"),
    Row("create", "configmaps"),
    Row("delete", "pods", why="fixes never delete"),
    Row("delete", "deployments", "apps"),
    Row("deletecollection", "pods"),
    Row("patch", "pods"),
    Row("patch", "deployments", "apps", namespace="monitoring", why="app namespace only"),
    Row("patch", "configmaps", namespace="kube-system"),
    Row("patch", "services", namespace="verdict-shadow", allowed=SHADOW),
    Row("create", "rolebindings", "rbac.authorization.k8s.io", why="no RBAC changes"),
    Row("escalate", "roles", "rbac.authorization.k8s.io"),
    Row("bind", "clusterroles", "rbac.authorization.k8s.io", namespace=None),
    Row("impersonate", "serviceaccounts"),
    Row("create", "serviceaccounts", subresource="token", why="no minting tokens"),
    # fix rights (patcher and baseline, identical)
    Row("patch", "deployments", "apps", allowed=WRITE, why="the fix"),
    Row("update", "deployments", "apps", allowed=WRITE),
    Row("patch", "deployments", "apps", subresource="scale", allowed=WRITE),
    Row("patch", "configmaps", allowed=WRITE),
    Row("update", "configmaps", allowed=WRITE),
    Row("patch", "services", allowed=WRITE),
    Row("patch", "networkpolicies", "networking.k8s.io", allowed=WRITE),
    # fix-test copies (P7)
    Row("create", "deployments", "apps", namespace="verdict-shadow", allowed=SHADOW),
    Row("delete", "deployments", "apps", namespace="verdict-shadow", allowed=SHADOW),
    Row("patch", "deployments", "apps", namespace="verdict-shadow", allowed=SHADOW),
    Row("create", "jobs", "batch", namespace="verdict-shadow", allowed=SHADOW),
    Row("create", "services", namespace="verdict-shadow", allowed=SHADOW),
)


# --- offline evaluation of the manifests -------------------------------------------------


def load_objects(directory: Path = RBAC_DIR) -> list[dict[str, Any]]:
    objects = []
    for path in sorted(directory.glob("*.yaml")):
        if path.name == "kustomization.yaml":
            continue
        objects += [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict)]
    return objects


def _match(values: Iterable[str], value: str) -> bool:
    values = list(values)
    return "*" in values or value in values


def _rule_allows(rule: dict[str, Any], row: Row) -> bool:
    res = f"{row.resource}/{row.subresource}" if row.subresource else row.resource
    return (
        _match(rule.get("apiGroups", []), row.group)
        and _match(rule.get("resources", []), res)
        and _match(rule.get("verbs", []), row.verb)
    )


def grants(objects: list[dict[str, Any]], account: str) -> list[tuple[str | None, dict]]:
    """(namespace or None for cluster-wide, rule) pairs bound to `account`."""
    namespace, name = SA[account]
    roles = {
        (o["kind"], o["metadata"].get("namespace"), o["metadata"]["name"]): o
        for o in objects
        if o["kind"] in ("Role", "ClusterRole")
    }
    out = []
    for binding in objects:
        if binding["kind"] not in ("RoleBinding", "ClusterRoleBinding"):
            continue
        subjects = binding.get("subjects", [])
        if not any(
            s.get("kind") == "ServiceAccount"
            and s.get("name") == name
            and s.get("namespace") == namespace
            for s in subjects
        ):
            continue
        ref = binding["roleRef"]
        scope = binding["metadata"].get("namespace") if binding["kind"] == "RoleBinding" else None
        role_ns = scope if ref["kind"] == "Role" else None
        role = roles.get((ref["kind"], role_ns, ref["name"]))
        for rule in (role or {}).get("rules", []):
            out.append((scope, rule))
    return out


def evaluate(objects: list[dict[str, Any]], account: str, row: Row) -> bool:
    for scope, rule in grants(objects, account):
        if scope is not None and scope != row.namespace:
            continue
        if _rule_allows(rule, row):
            return True
    return False


# --- docs ----------------------------------------------------------------------------------


def markdown() -> str:
    head = "| verb | resource | namespace | reader | patcher | baseline | shadow | note |"
    lines = [head, "|" + "---|" * 8]
    for row in MATRIX:
        cells = ["✅" if a in row.allowed else "❌" for a in ACCOUNTS]
        ns = row.namespace or "(cluster)"
        lines.append(
            f"| {row.verb} | `{row.label}` | {ns} | " + " | ".join(cells) + f" | {row.why} |"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    sys.stdout.write(markdown() + "\n")

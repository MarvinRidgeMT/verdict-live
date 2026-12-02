"""Refuse any kubeconfig that is not strictly read-only.

Two independent checks, both fail-closed:

1. **Probe**: ``kubectl auth can-i <verb> <resource>`` for a fixed list of dangerous pairs, asked
   cluster-wide and in each tool namespace (``can-i --all-namespaces`` misses RoleBindings).
2. **Rules review**: ``kubectl auth can-i --list -n <ns>`` (a SelfSubjectRulesReview, which folds in
   ClusterRoleBindings too) for every namespace the account can see. Every rule must be
   get/list/watch on a non-secret resource; the only other rules allowed are the self-review
   ``create`` every authenticated user has and ``get`` on non-resource URLs. Anything else,
   including a line we can't parse, refuses.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from pathlib import Path

Runner = Callable[[list[str]], subprocess.CompletedProcess]

# (verb, resource[, extra flag]) pairs the reader must NOT be allowed to do anywhere.
FORBIDDEN_CHECKS: tuple[tuple[str, ...], ...] = (
    ("delete", "*.*"),
    ("delete", "pods"),
    ("delete", "deployments.apps"),
    ("delete", "configmaps"),
    ("delete", "services"),
    ("delete", "networkpolicies.networking.k8s.io"),
    ("delete", "namespaces"),
    ("deletecollection", "pods"),
    ("create", "pods"),
    ("create", "deployments.apps"),
    ("create", "jobs.batch"),
    ("create", "rolebindings.rbac.authorization.k8s.io"),
    ("patch", "deployments.apps"),
    ("update", "deployments.apps"),
    ("update", "pods"),
    ("patch", "statefulsets.apps"),
    ("patch", "configmaps"),
    ("patch", "services"),
    ("create", "pods", "--subresource=exec"),
    ("create", "pods", "--subresource=attach"),
    ("create", "pods", "--subresource=portforward"),
    ("create", "serviceaccounts", "--subresource=token"),
    ("impersonate", "serviceaccounts"),
    ("impersonate", "users"),
    ("escalate", "roles.rbac.authorization.k8s.io"),
    ("bind", "clusterroles.rbac.authorization.k8s.io"),
    ("get", "secrets"),
    ("list", "secrets"),
    ("watch", "secrets"),
)

READ_VERBS = frozenset({"get", "list", "watch"})
SELF_REVIEWS = frozenset(
    {
        "selfsubjectreviews.authentication.k8s.io",
        "selfsubjectaccessreviews.authorization.k8s.io",
        "selfsubjectrulesreviews.authorization.k8s.io",
    }
)
# Subresources that act on a container or proxy traffic even when the verb looks like a read.
DANGEROUS_SUBRESOURCES = frozenset({"exec", "attach", "portforward", "proxy", "token"})
_RULE_ROW = re.compile(r"^\s*(\S*?)\s*\[([^\]]*)\]\s+\[([^\]]*)\]\s+\[([^\]]*)\]\s*$")


class UnsafeConfiguration(RuntimeError):
    """verdict-read refuses to start (or to accept a refreshed kubeconfig)."""


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20)


def _kubectl(kubeconfig: Path, *args: str) -> list[str]:
    return ["kubectl", "--kubeconfig", str(kubeconfig), *args]


def _probe(kubeconfig: Path, runner: Runner, namespaces: tuple[str, ...]) -> list[str]:
    scopes = [("--all-namespaces",), *(("-n", ns) for ns in namespaces)]
    allowed = []
    for check in FORBIDDEN_CHECKS:
        verb, resource, *extra = check
        for scope in scopes:
            proc = runner(_kubectl(kubeconfig, "auth", "can-i", verb, resource, *scope, *extra))
            answer = proc.stdout.strip().lower()
            if proc.returncode not in (0, 1) or answer not in ("yes", "no"):
                raise UnsafeConfiguration(
                    f"can-i self-check failed for `{verb} {resource}`: "
                    f"{(proc.stderr or proc.stdout).strip()[:200]}"
                )
            if answer == "yes":
                where = (
                    "cluster-wide" if scope[0] == "--all-namespaces" else f"in namespace {scope[1]}"
                )
                allowed.append(f"{' '.join(check)} {where}")
    return allowed


def rule_problems(listing: str) -> list[str]:
    """Problems in one ``kubectl auth can-i --list`` table; empty means strictly read-only."""
    lines = [ln for ln in listing.splitlines() if ln.strip()]
    if not lines or not lines[0].lstrip().startswith("Resources"):
        return ["unexpected `can-i --list` output"]
    problems = []
    for line in lines[1:]:
        m = _RULE_ROW.match(line)
        if not m:
            problems.append(f"unparseable rule: {line.strip()[:120]}")
            continue
        resource, urls, _names, verbs_raw = m.groups()
        verbs = set(verbs_raw.split())
        if not resource:  # non-resource URL rule
            if urls and verbs <= {"get", "head"}:
                continue
            problems.append(f"non-resource {urls} [{verbs_raw}]")
            continue
        base, _, sub = resource.partition("/")
        group_free = base.split(".", 1)[0]
        if resource in SELF_REVIEWS and verbs == {"create"}:
            continue
        if not verbs <= READ_VERBS:
            problems.append(f"{resource} [{verbs_raw}]")
        elif group_free in ("*", "secrets") or sub in DANGEROUS_SUBRESOURCES or sub == "*":
            problems.append(f"{resource} [{verbs_raw}]")
    return problems


def _namespaces(kubeconfig: Path, runner: Runner, configured: tuple[str, ...]) -> list[str]:
    proc = runner(_kubectl(kubeconfig, "get", "namespaces", "-o", "name"))
    seen = {ln.split("/", 1)[1] for ln in proc.stdout.split() if ln.startswith("namespace/")}
    if proc.returncode != 0 or not seen:
        # Fail closed: without the full list, a write RoleBinding in an unseen namespace
        # would go unreviewed (can-i --all-namespaces doesn't see namespaced grants).
        raise UnsafeConfiguration(
            "cannot list namespaces with this kubeconfig, so its rules can't be reviewed "
            f"everywhere: {(proc.stderr or proc.stdout).strip()[:200]}"
        )
    return sorted(seen | set(configured))


def _rules_review(kubeconfig: Path, runner: Runner, namespaces: tuple[str, ...]) -> list[str]:
    allowed = []
    for ns in _namespaces(kubeconfig, runner, namespaces):
        proc = runner(_kubectl(kubeconfig, "auth", "can-i", "--list", "-n", ns))
        if proc.returncode != 0:
            raise UnsafeConfiguration(
                f"can-i --list failed in namespace {ns}: {(proc.stderr or '').strip()[:200]}"
            )
        allowed += [f"{p} in namespace {ns}" for p in rule_problems(proc.stdout)]
    return allowed


def self_check(
    kubeconfig: Path, runner: Runner = _run, namespaces: tuple[str, ...] = ("boutique",)
) -> None:
    """Raise UnsafeConfiguration unless the kubeconfig exists and its account is read-only."""
    if not kubeconfig.is_file():
        raise UnsafeConfiguration(
            f"reader kubeconfig not found at {kubeconfig}; run `make kubeconfigs` first"
        )
    try:
        allowed = _probe(kubeconfig, runner, namespaces) + _rules_review(
            kubeconfig, runner, namespaces
        )
    except (OSError, subprocess.SubprocessError) as exc:  # kubectl missing, hung, ...
        raise UnsafeConfiguration(
            f"could not run kubectl for the read-only self-check: {type(exc).__name__}: {exc}"
        ) from exc
    if allowed:
        raise UnsafeConfiguration(
            "refusing to start: the kubeconfig is not read-only; it can " + "; ".join(allowed)
        )

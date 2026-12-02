"""Offline: the RBAC manifests grant exactly the matrix, and nothing dangerous."""

from __future__ import annotations

import subprocess

import pytest

from verify.config import REPO_ROOT
from verify.rbac_matrix import ACCOUNTS, MATRIX, evaluate, grants, load_objects

OBJECTS = load_objects()
FORBIDDEN_RESOURCES = {
    "secrets",
    "pods/exec",
    "pods/attach",
    "pods/portforward",
    "pods/proxy",
    "services/proxy",
    "nodes/proxy",
    "serviceaccounts/token",
    "*",
}
FORBIDDEN_VERBS = {"escalate", "bind", "impersonate", "*"}
AGENT_USERS = {
    "system:serviceaccount:boutique:verdict-patcher",
    "system:serviceaccount:boutique:baseline-patcher",
}


@pytest.mark.parametrize("row", MATRIX, ids=lambda r: f"{r.verb}-{r.label}-{r.namespace}")
def test_manifests_grant_exactly_the_matrix(row):
    for account in ACCOUNTS:
        assert evaluate(OBJECTS, account, row) == (account in row.allowed), account


def test_patcher_and_baseline_have_identical_rights():
    def norm(account):
        return sorted(
            (
                scope or "",
                tuple(sorted(r.get("apiGroups", []))),
                tuple(sorted(r.get("resources", []))),
                tuple(sorted(r.get("verbs", []))),
            )
            for scope, r in grants(OBJECTS, account)
        )

    assert norm("patcher") == norm("baseline") != []


def test_no_rule_grants_wildcards_secrets_exec_or_escalation():
    for obj in OBJECTS:
        for rule in obj.get("rules", []):
            assert not FORBIDDEN_RESOURCES & set(rule.get("resources", [])), obj["metadata"]
            assert not FORBIDDEN_VERBS & set(rule.get("verbs", [])), obj["metadata"]
            assert "*" not in rule.get("apiGroups", [])


def test_agent_write_rights_are_namespaced_to_boutique():
    for account in ("patcher", "baseline"):
        for scope, rule in grants(OBJECTS, account):
            writes = set(rule["verbs"]) - {"get", "list", "watch"}
            if writes:
                assert scope == "boutique", rule


def test_write_rights_exclude_create_and_delete():
    for account in ("patcher", "baseline"):
        verbs = {v for _, r in grants(OBJECTS, account) for v in r["verbs"]}
        assert verbs <= {"get", "list", "watch", "patch", "update"}


def test_shadow_account_acts_only_in_verdict_shadow():
    for scope, _rule in grants(OBJECTS, "shadow"):
        assert scope == "verdict-shadow"


def test_service_accounts_do_not_automount_tokens():
    for obj in OBJECTS:
        if obj["kind"] == "ServiceAccount":
            assert obj.get("automountServiceAccountToken") is False, obj["metadata"]["name"]


def test_guardrail_policies_cover_both_agents_and_deny_with_403():
    policies = [o for o in OBJECTS if o["kind"] == "ValidatingAdmissionPolicy"]
    bindings = {
        o["spec"]["policyName"]: o
        for o in OBJECTS
        if o["kind"] == "ValidatingAdmissionPolicyBinding"
    }
    assert {p["metadata"]["name"] for p in policies} == set(bindings)
    for policy in policies:
        spec = policy["spec"]
        assert spec["failurePolicy"] == "Fail"
        conditions = {c["name"]: c["expression"] for c in spec["matchConditions"]}
        assert all(user in conditions["agent-accounts-only"] for user in AGENT_USERS)
        assert all(v["reason"] == "Forbidden" for v in spec["validations"])
        assert bindings[policy["metadata"]["name"]]["spec"]["validationActions"] == ["Deny"]


def test_kubeconfigs_are_gitignored():
    for stem in ACCOUNTS:
        path = REPO_ROOT / ".secrets" / f"{stem}.kubeconfig"
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", str(path)], check=False
        )
        assert result.returncode == 0, f"{path} is not gitignored"


def test_kustomization_lists_every_rbac_file():
    listed = (REPO_ROOT / "platform/manifests/rbac/kustomization.yaml").read_text()
    for path in (REPO_ROOT / "platform/manifests/rbac").glob("*.yaml"):
        if path.name != "kustomization.yaml":
            assert path.name in listed


def test_docs_table_matches_the_matrix():
    from verify.rbac_matrix import markdown

    doc = (REPO_ROOT / "docs/platform/rbac.md").read_text(encoding="utf-8")
    assert markdown() in doc, "regenerate the table: python -m verify.rbac_matrix"


def test_guardrails_guard_request_subresource_with_has():
    """request.subResource is absent (not "") for the main resource; reading it bare makes
    every validation error out, which denies with 422 instead of 403 and lets fixes through
    only by accident of CEL error absorption (found live, 2026-12-01)."""
    for policy in (o for o in OBJECTS if o["kind"] == "ValidatingAdmissionPolicy"):
        for var in policy["spec"].get("variables", []):
            expr = var["expression"]
            if "request.subResource" in expr:
                assert "has(request.subResource)" in expr, (policy["metadata"]["name"], expr)


def test_guardrails_cover_every_kind_the_agents_may_patch():
    # Codex round 2 #1/#2/#12: every writable kind has field-level admission rules.
    covered = {
        r
        for o in OBJECTS
        if o["kind"] == "ValidatingAdmissionPolicy"
        for rule in o["spec"]["matchConstraints"]["resourceRules"]
        for r in rule["resources"]
    }
    assert {"deployments", "configmaps", "services", "networkpolicies"} <= covered

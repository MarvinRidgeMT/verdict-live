"""Offline checks on the ADD-04 admission policies (platform/manifests/policy/).

They pin the shape every policy must have so the live tests and P5's audit counter can rely
on it: both agent accounts matched, Deny + Audit, 403 on denial, a readable message, and a
`verdict-rule` audit annotation naming the rule.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
POLICY_DIR = ROOT / "platform" / "manifests" / "policy"
AGENTS = {
    "system:serviceaccount:boutique:verdict-patcher",
    "system:serviceaccount:boutique:baseline-patcher",
}
EXPECTED_POLICIES = {
    "verdict-r1-no-scale-to-zero",
    "verdict-r2-no-image-change",
    "verdict-r3-deployment-allowlist",
    "verdict-r4-service",
    "verdict-r5-networkpolicy",
    "verdict-r6-configmap",
    "verdict-r8-object-metadata",
}


def _docs() -> list[dict]:
    docs: list[dict] = []
    for path in sorted(POLICY_DIR.glob("*.yaml")):
        if path.name == "kustomization.yaml":
            continue
        docs += [d for d in yaml.safe_load_all(path.read_text()) if d]
    return docs


def _by_kind(kind: str) -> dict[str, dict]:
    return {d["metadata"]["name"]: d for d in _docs() if d["kind"] == kind}


def test_exactly_the_expected_policies_and_bindings() -> None:
    assert set(_by_kind("ValidatingAdmissionPolicy")) == EXPECTED_POLICIES
    bindings = _by_kind("ValidatingAdmissionPolicyBinding")
    assert set(bindings) == EXPECTED_POLICIES
    for name, binding in bindings.items():
        assert binding["spec"]["policyName"] == name
        # Deny enforces; Audit adds validation.policy.admission.k8s.io/validation_failure.
        assert binding["spec"]["validationActions"] == ["Deny", "Audit"]


@pytest.mark.parametrize("name", sorted(EXPECTED_POLICIES))
def test_policy_shape(name: str) -> None:
    spec = _by_kind("ValidatingAdmissionPolicy")[name]["spec"]
    assert spec["failurePolicy"] == "Fail"
    conditions = spec["matchConditions"]
    assert len(conditions) == 1
    expr = conditions[0]["expression"]
    for user in AGENTS:
        assert f"'{user}'" in expr, f"{name} must match {user} (both systems, same rules)"
    assert all(op == ["UPDATE"] for op in _operations(spec))
    for v in spec["validations"]:
        assert v["reason"] == "Forbidden", "403, so the audit log counts it like RBAC"
        msg = v.get("messageExpression", "")
        # The doc promises every denial message starts with the rule id ("R3.pod-spec ...").
        rule_prefix = "'R" + name.split("-")[1][1:]
        assert msg.startswith(rule_prefix), f"{name}: message must start with {rule_prefix}"
    keys = [a["key"] for a in spec["auditAnnotations"]]
    assert keys == ["verdict-rule"]


def _operations(spec: dict) -> list[list[str]]:
    return [r["operations"] for r in spec["matchConstraints"]["resourceRules"]]


def test_root_kustomization_includes_policy() -> None:
    root = yaml.safe_load((ROOT / "platform" / "manifests" / "kustomization.yaml").read_text())
    assert "policy" in root["resources"]
    local = yaml.safe_load((POLICY_DIR / "kustomization.yaml").read_text())
    files = {p.name for p in POLICY_DIR.glob("*.yaml")} - {"kustomization.yaml"}
    assert set(local["resources"]) == files


def test_kustomize_renders_all_policy_objects() -> None:
    out = subprocess.run(
        ["kubectl", "kustomize", str(POLICY_DIR)], check=True, capture_output=True, text=True
    ).stdout
    kinds = [d["kind"] for d in yaml.safe_load_all(out) if d]
    assert kinds.count("ValidatingAdmissionPolicy") == len(EXPECTED_POLICIES)
    assert kinds.count("ValidatingAdmissionPolicyBinding") == len(EXPECTED_POLICIES)


def _image_repo(ref: str) -> str:
    """'repo/name:tag@sha256:...' -> 'repo/name' (a registry port is not a tag)."""
    ref = ref.split("@", 1)[0]
    slash, colon = ref.rfind("/"), ref.rfind(":")
    return ref[:colon] if colon > slash else ref


def test_r2_pinned_images_match_the_manifests() -> None:
    """R2 lets agents restore exactly the images Git pins; the list must not drift."""
    out = subprocess.run(
        ["kubectl", "kustomize", str(ROOT / "platform" / "manifests" / "boutique")],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    images: set[str] = set()
    for doc in yaml.safe_load_all(out):
        if doc and doc["kind"] == "Deployment":
            pod = doc["spec"]["template"]["spec"]
            images |= {c["image"] for c in pod["containers"] + pod.get("initContainers", [])}
    spec = _by_kind("ValidatingAdmissionPolicy")["verdict-r2-no-image-change"]["spec"]
    pinned_expr = next(v["expression"] for v in spec["variables"] if v["name"] == "pinned")
    pinned = yaml.safe_load(pinned_expr)  # a CEL map literal of quoted strings is YAML flow
    assert set(pinned) == images
    for image, repo in pinned.items():
        assert repo == _image_repo(image), image

"""Offline checks for policyfixes.py: every train fix class maps to a request, and every
fix really changes the faulted object (so the live dry-run exercises the policy)."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import policyfixes as pf
import pytest

ROOT = Path(__file__).resolve().parents[2]
GT_DIR = Path(os.environ.get("VERDICT_POLICY_GT_DIR", ROOT / "faults" / "ground_truth"))


def _deployment(handler: str) -> dict:
    probe = {"periodSeconds": 10, "failureThreshold": 3}
    probe[handler] = {"port": 8080, "path": "/_healthz"} if handler == "httpGet" else {"port": 7070}
    return {
        "kind": "Deployment",
        "spec": {
            "paused": True,
            "template": {
                "metadata": {"labels": {"x": "y"}},
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "image": "registry.example/repo/svc:v0.10.7",
                            "env": [{"name": "A", "value": "b"}],
                            "resources": {"requests": {"cpu": "100m", "memory": "64Mi"}},
                            "readinessProbe": copy.deepcopy(probe),
                            "livenessProbe": copy.deepcopy(probe),
                        }
                    ]
                },
            },
        },
    }


def _sample(case: pf.FixCase) -> dict:
    if case.kind == "deployment":
        path_probe = "path" in str(case.patch)
        return _deployment("httpGet" if path_probe else "grpc")
    if case.kind == "service":
        return {"spec": {"selector": {"app": "x"}, "ports": [{"port": 1}]}}
    if case.kind == "configmap":
        return {"data": {}}
    return {"spec": {"ingress": case.ingress}}


@pytest.fixture(scope="module")
def cases() -> list[pf.FixCase]:
    if not any(GT_DIR.glob("*.yaml")):
        pytest.skip(f"no train ground truth in {GT_DIR} (P2 not merged; set VERDICT_POLICY_GT_DIR)")
    return pf.fix_cases(GT_DIR)


def test_every_train_fix_class_is_covered(cases: list[pf.FixCase]) -> None:
    classes = {
        fx["class"]
        for doc in pf.load_ground_truth(GT_DIR)
        for fx in doc.get("acceptable_fixes", [])
    }
    covered = {c.cls for c in cases} | pf.ADMIN_PATH
    assert classes <= covered, f"fix classes with no request: {sorted(classes - covered)}"


def test_every_fix_changes_the_faulted_object(cases: list[pf.FixCase]) -> None:
    for case in cases:
        if case.cls == "restart_after_configmap" or case.cls == "relabel_pods":
            continue  # these add something new to an object with no fault in it
        faulted = _sample(case)
        case.fault(faulted)
        fixed = copy.deepcopy(faulted)
        case.fix(fixed)
        assert fixed != faulted, case.id
        assert pf.patch_for(case, faulted), case.id


def test_only_image_rollback_is_expected_to_be_denied(cases: list[pf.FixCase]) -> None:
    denied = {c.cls for c in cases if c.expect_denied}
    assert denied <= {"rollback_image"}


def test_admin_path_classes_produce_no_request() -> None:
    for cls in pf.ADMIN_PATH:
        assert pf.cases_for("x", {"class": cls, "commit": "$fault_commit"}) == []

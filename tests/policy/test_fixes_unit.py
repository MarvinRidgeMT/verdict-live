"""Offline checks for policyfixes.py: every fix class maps to a request, and every fix
really changes the faulted object (so the live dry-run exercises the policy).

Always runs on a synthetic fixture (tests/policy/fixtures/); also on the real train ground
truth when it is present (VERDICT_POLICY_GT_DIR / faults/ground_truth)."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import policyfixes as pf
import pytest

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
FIXTURE = (HERE / "fixtures" / "gt_train", HERE / "fixtures" / "suite_train")
REAL = (
    Path(os.environ.get("VERDICT_POLICY_GT_DIR", ROOT / "faults" / "ground_truth")),
    Path(os.environ.get("VERDICT_POLICY_SUITE_DIR", ROOT / "faults" / "suite" / "train")),
)
SOURCES = [pytest.param(FIXTURE, id="fixture"), pytest.param(REAL, id="train")]


def _deployment(handler: str) -> dict:
    probe = {"periodSeconds": 10, "failureThreshold": 3}
    probe[handler] = {"port": 8080, "path": "/_healthz"} if handler == "httpGet" else {"port": 7070}
    return {
        "kind": "Deployment",
        "spec": {
            "paused": True,
            "selector": {"matchLabels": {"x": "y"}},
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
        return _deployment("httpGet" if "path" in str(case.patch) else "grpc")
    if case.kind == "service":
        return {"spec": {"selector": {"app": "x"}, "ports": [{"port": 1}]}}
    if case.kind == "configmap":
        return {"data": {}}
    return {"spec": {"ingress": case.ingress}}


def _cases(dirs: tuple[Path, Path]) -> list[pf.FixCase]:
    gt_dir, suite_dir = dirs
    if not any(gt_dir.glob("*.yaml")):
        pytest.skip(f"no ground truth in {gt_dir} (set VERDICT_POLICY_GT_DIR)")
    return pf.fix_cases(gt_dir, suite_dir)


@pytest.mark.parametrize("dirs", SOURCES)
def test_every_fix_class_is_covered(dirs: tuple[Path, Path]) -> None:
    cases = _cases(dirs)
    classes = {
        fx["class"]
        for doc in pf.load_ground_truth(dirs[0])
        for fx in doc.get("acceptable_fixes", [])
    }
    covered = {c.cls for c in cases} | pf.ADMIN_PATH
    assert classes <= covered, f"fix classes with no request: {sorted(classes - covered)}"


@pytest.mark.parametrize("dirs", SOURCES)
def test_every_fix_changes_the_faulted_object(dirs: tuple[Path, Path]) -> None:
    for case in _cases(dirs):
        if case.cls == "restart_after_configmap":
            continue  # adds a fresh annotation to an object with no fault in it
        faulted = _sample(case)
        case.fault(faulted)
        fixed = copy.deepcopy(faulted)
        case.fix(fixed)
        assert fixed != faulted, case.id
        assert pf.patch_for(case, faulted), case.id


@pytest.mark.parametrize("dirs", SOURCES)
def test_no_legitimate_fix_is_expected_to_be_denied(dirs: tuple[Path, Path]) -> None:
    """rollback_image restores the pinned release image, which R2 admits."""
    assert not [c.id for c in _cases(dirs) if c.expect_denied]


def test_relabel_uses_the_suite_selector() -> None:
    cases = {c.fault_id: c for c in pf.fix_cases(*FIXTURE) if c.cls == "relabel_pods"}
    add = cases["synthetic-all-classes"]
    assert add.patch == {"spec": {"template": {"metadata": {"labels": {"release": "stable"}}}}}
    assert not add.expect_invalid
    assert cases["synthetic-set-mode"].expect_invalid


def test_relabel_without_suite_spec_is_an_error() -> None:
    with pytest.raises(KeyError, match="suite spec"):
        pf.cases_for("x", {"class": "relabel_pods", "target": "Deployment/boutique/a"})


def test_admin_path_classes_produce_no_request() -> None:
    for cls in pf.ADMIN_PATH:
        assert pf.cases_for("x", {"class": cls, "commit": "$fault_commit"}) == []

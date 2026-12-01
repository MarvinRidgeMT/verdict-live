"""ADD-04 false-block test: every legitimate train fix passes as both agent accounts.

For each train `acceptable_fixes` entry that runs as an agent account (see policyfixes.py)
a scratch copy of the target is put in the faulted state, then the fix is sent with
`--dry-run=server` three ways: a strategic/merge patch (what verify's applier sends),
server-side apply of the whole fixed object, and a full PUT. The request must succeed:
not only ADD-04 but every admission policy on the cluster (P3's included) has to admit it.
The one listed exception is `rollback_image`, denied by R2 by design (docs/platform/policy.md).

Ground truth: VERDICT_POLICY_GT_DIR, default faults/ground_truth (train only). Public suite
specs (for relabel_pods labels): VERDICT_POLICY_SUITE_DIR, default faults/suite/train.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import policyfixes as pf
import policyhelpers as ph
import pytest

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parents[2]
GT_DIR = Path(os.environ.get("VERDICT_POLICY_GT_DIR", ROOT / "faults" / "ground_truth"))
SUITE_DIR = Path(os.environ.get("VERDICT_POLICY_SUITE_DIR", ROOT / "faults" / "suite" / "train"))
CASES = pf.fix_cases(GT_DIR, SUITE_DIR) if any(GT_DIR.glob("*.yaml")) else []
METHODS = ["patch", "server-side-apply", "replace"]
KEEP_META = ("name", "namespace", "labels", "annotations")


def _faulted_copy(case: pf.FixCase, scratch: ph.Scratch) -> str:
    name = scratch.new_name()
    if case.kind == "networkpolicy":
        return scratch.create(ph.scratch_networkpolicy(name, copy.deepcopy(case.ingress)))
    if case.kind == "configmap":
        doc = ph.scratch_configmap(name, dict(ph.get("configmap", case.source).get("data", {})))
    elif case.kind == "service":
        doc = ph.scratch_service(ph.get("service", case.source), name)
    else:
        doc = ph.scratch_deployment(ph.get("deployment", case.source), name)
    case.fault(doc)
    return scratch.create(doc)


def _for_apply(obj: dict[str, Any]) -> dict[str, Any]:
    doc = copy.deepcopy(obj)
    doc.pop("status", None)
    doc["metadata"] = {k: v for k, v in doc["metadata"].items() if k in KEEP_META}
    return doc


def _send(case: pf.FixCase, method: str, name: str, user: str) -> Any:
    faulted = ph.get(case.kind, name)
    if method == "patch":
        ptype = "strategic" if case.kind in ("deployment", "service") else "merge"
        body = json.dumps(pf.patch_for(case, faulted))
        return ph.kubectl(
            "patch", case.kind, name, "-n", ph.NS, "--type", ptype, "-p", body, user=user
        )
    fixed = _for_apply(faulted) if method == "server-side-apply" else copy.deepcopy(faulted)
    case.fix(fixed)
    if method == "server-side-apply":
        return ph.kubectl(
            "apply",
            "--server-side",
            "--force-conflicts",
            "--field-manager=policy-test",
            "-f",
            "-",
            stdin=json.dumps(fixed),
            user=user,
        )
    return ph.kubectl("replace", "-f", "-", stdin=json.dumps(fixed), user=user)


@pytest.mark.skipif(
    not CASES, reason=f"no train ground truth in {GT_DIR} (set VERDICT_POLICY_GT_DIR)"
)
@pytest.mark.parametrize("user", ph.AGENTS, ids=["patcher", "baseline"])
@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_legitimate_fix_admitted(
    case: pf.FixCase, method: str, user: str, scratch: ph.Scratch
) -> None:
    name = _faulted_copy(case, scratch)
    out = _send(case, method, name, user)
    if case.expect_invalid:
        # Not an admission question: the API rejects it (422) before policies run.
        assert out.returncode != 0 and "invalid" in out.stderr.lower(), out.stderr
        return
    if case.expect_denied:
        policy, rule = case.expect_denied
        assert out.returncode != 0, "listed exception is no longer denied: update the docs"
        event = ph.last_audit_event(name, user)
        assert rule in ph.verdict_rules(event).get(policy, "").split(",")
        return
    assert out.returncode == 0, f"FALSE BLOCK: {out.stderr.strip()}"
    event = ph.last_audit_event(name, user)
    assert event["responseStatus"]["code"] in (200, 201)
    assert not ph.verdict_rules(event)

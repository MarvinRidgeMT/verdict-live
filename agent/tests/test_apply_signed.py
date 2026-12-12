"""ADD-06: a fix counts as verified only with platform-signed apply.json and verify.json."""

import json
import os
import shlex
import sys
from pathlib import Path

import pytest

from agent.apply import apply_and_check
from agent.gate import patch_sha256, proposal_sha256
from agent.types import Approval, Proposal

FAKE = Path(__file__).resolve().parent / "fixtures" / "fake_apply.py"
INC = "inc-3f9a1c0b7e2d"
PASSING = {"outcome": "verified", "applied": True, "contract": "oom",
           "verify": {"contract": "oom", "pass": True}}  # fmt: skip


def _run(tmp_path, cfg, run_log, receipt=PASSING, **env):
    target = {"kind": "Deployment", "name": "c", "namespace": "boutique"}
    p = Proposal("--- a\n+++ b\n", "r", (), "c", target, "oom")
    approval = Approval("auto", True, True, "x", None, patch_sha256(p), proposal_sha256(p, None))
    cmd = f"{sys.executable} {FAKE} {{out}} {{incident_id}} {{patch}} {shlex.quote(json.dumps(receipt))}"  # noqa: E501
    environ = {**os.environ, "VERDICT_VERIFY_APPLY_CMD": cmd, **env}
    return apply_and_check(p, approval, incident_id=INC, incident_dir=tmp_path, run_dir=tmp_path,
                           config=cfg, run_log=run_log, tier="1", environ=environ)  # fmt: skip


def test_signed_receipt_and_signed_passing_verify_is_verified(tmp_path, cfg, run_log):
    res = _run(tmp_path, cfg, run_log)
    assert res.signed is True and res.verified


@pytest.mark.parametrize(
    "env,why",
    [
        ({"FAKE_APPLY_SIGN": "0"}, "apply.json"),
        ({"FAKE_VERIFY_INCIDENT": "inc-000000000000"}, "verify.json"),
        ({"FAKE_VERIFY_EARLY": "1"}, "predates"),
        ({"FAKE_VERIFY_RUN_ID": "run-ba9876543210"}, "not this apply's"),
        ({"FAKE_VERIFY_COMMIT": "3a131958e8b4a76f3424c37c9eaf0e0835ef56ae"}, "not this apply's"),
    ],
    ids=["unsigned", "other-incident", "stale-verify", "replay-other-run", "other-fix-commit"],
)
def test_unsigned_or_unbound_verify_is_not_verified(tmp_path, cfg, run_log, env, why):
    res = _run(tmp_path, cfg, run_log, **env)
    assert res.signed is False and not res.verified and why in (res.error or "")


def test_flipped_pass_in_verify_json_is_caught(tmp_path, cfg, run_log):
    receipt = {**PASSING, "verify": {"contract": "oom", "pass": True}}
    res = _run(tmp_path, cfg, run_log, receipt)
    doc = json.loads((tmp_path / "verify.json").read_text())
    doc["checks"] = [{"name": "forged", "pass": True}]  # any edit breaks the signature
    (tmp_path / "verify.json").write_text(json.dumps(doc))
    from agent.apply import signed_verify

    receipt_doc = json.loads((tmp_path / "apply.json").read_text())
    signed, problem = signed_verify(receipt_doc, tmp_path, INC, "oom", run_id=run_log.run_id)
    assert res.verified and signed is False and "verify.json" in problem


def test_missing_key_is_reported_not_silently_verified(tmp_path, cfg, run_log, monkeypatch):
    res_ok = _run(tmp_path, cfg, run_log)
    assert res_ok.verified
    from agent.apply import signed_verify

    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(tmp_path / "no-such.key"))
    receipt_doc = json.loads((tmp_path / "apply.json").read_text())
    signed, problem = signed_verify(receipt_doc, tmp_path, INC, "oom", run_id=run_log.run_id)
    assert signed is None and "key" in problem


def test_verify_json_names_the_agents_run_and_the_receipts_commit(tmp_path, cfg, run_log):
    """EF-05: apply-and-check runs with RUN_ID set to the agent's run, and the signed pass is
    checked against that run and the fix commit apply.json names."""
    res = _run(tmp_path, cfg, run_log, RUN_ID="run-ffffffffffff")  # overridden by the agent
    doc = json.loads((tmp_path / "verify.json").read_text())
    receipt = json.loads((tmp_path / "apply.json").read_text())
    assert res.verified and doc["run_id"] == run_log.run_id
    assert doc["fix_commit"] == receipt["commit"] == res.commit


def test_receipt_without_a_commit_is_not_verified(tmp_path, cfg, run_log):
    from agent.apply import signed_verify

    _run(tmp_path, cfg, run_log)
    receipt = json.loads((tmp_path / "apply.json").read_text())
    from verdict_common.signing import sign

    unbound = sign({k: v for k, v in receipt.items() if k != "commit"}, doc_type="apply")
    signed, problem = signed_verify(unbound, tmp_path, INC, "oom", run_id=run_log.run_id)
    assert signed is False and "not this apply's" in problem


def test_reverted_signed_receipt_is_genuine_but_not_verified(tmp_path, cfg, run_log):
    receipt = {"outcome": "reverted", "applied": True, "contract": "oom",
               "verify": {"contract": "oom", "pass": False}}  # fmt: skip
    res = _run(tmp_path, cfg, run_log, receipt)
    assert res.signed is True and not res.verified

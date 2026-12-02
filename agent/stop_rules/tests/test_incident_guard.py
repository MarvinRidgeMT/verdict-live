import json

import pytest

from agent.runlog import RunLogger
from agent.stop_rules.incident_guard import STATE_FILE, claim_write, record_apply
from agent.stop_rules.reasons import Reason
from agent.stop_rules.tests.factories import INCIDENT_ID, RUN_ID
from agent.types import ApplyResult

VERIFIED = ApplyResult(
    ran=True, applied=True, outcome="verified", verify_pass=True, exit_code=0, signed=True
)  # signed=True: since ADD-06 (S3) an unsigned result is not `verified`
UNSIGNED = ApplyResult(ran=True, applied=True, outcome="verified", verify_pass=True, exit_code=0)
REVERTED = ApplyResult(ran=True, applied=True, outcome="reverted", verify_pass=False, exit_code=0)
KILLED = ApplyResult(ran=True, applied=True, outcome=None, verify_pass=None, exit_code=None)
NOT_RUN = ApplyResult(ran=False)


def log(tmp_path):
    return RunLogger(tmp_path / "run" / "runlog.jsonl", RUN_ID, INCIDENT_ID)


def refusals(lg):
    return [ln["extra"]["reason"] for ln in lg.lines if ln["component"] == "gate"]


def test_first_write_is_allowed(tmp_path):
    lg = log(tmp_path)
    assert claim_write(tmp_path, INCIDENT_ID, lg, "1") is None
    assert refusals(lg) == []


def test_freeze_after_success(tmp_path):
    record_apply(tmp_path, INCIDENT_ID, VERIFIED)
    lg = log(tmp_path)
    assert claim_write(tmp_path, INCIDENT_ID, lg, "1") is Reason.INCIDENT_RESOLVED
    assert refusals(lg) == ["incident_resolved"]


def test_change_without_a_verify_result_blocks_the_next_one(tmp_path):
    record_apply(tmp_path, INCIDENT_ID, KILLED)
    lg = log(tmp_path)
    assert claim_write(tmp_path, INCIDENT_ID, lg, "1") is Reason.ONE_CHANGE_PER_VERIFY_CYCLE
    assert refusals(lg) == ["one_change_per_verify_cycle"]


def test_failed_verify_opens_a_new_cycle(tmp_path):
    record_apply(tmp_path, INCIDENT_ID, REVERTED)
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is None


def test_claim_blocks_a_second_writer_until_the_result_is_recorded(tmp_path):
    """Review #4: the claim is written before apply, so a crash or a racing run fails closed."""
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is None
    lg = log(tmp_path)
    assert claim_write(tmp_path, INCIDENT_ID, lg, "1") is Reason.ONE_CHANGE_PER_VERIFY_CYCLE
    record_apply(tmp_path, INCIDENT_ID, NOT_RUN)  # nothing landed: the claim is released
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is None


def test_state_for_another_incident_or_garbage_fails_closed(tmp_path):
    (tmp_path / STATE_FILE).write_text(
        json.dumps({"incident_id": "inc-fedcba987654", "state": "investigating"})
    )
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is not None
    (tmp_path / STATE_FILE).write_text("{not json")
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is not None


KILLED_UNKNOWN = ApplyResult(ran=True, applied=False, extra={"state_unknown": True})
UNTRUSTED = ApplyResult(ran=True, applied=False, error="apply.json rejected: wrong patch")
REJECTED = ApplyResult(ran=True, applied=False, outcome="rejected", exit_code=0)


@pytest.mark.parametrize("result", [KILLED_UNKNOWN, UNTRUSTED], ids=["killed", "untrusted"])
def test_unknown_cluster_state_keeps_the_incident_blocked(tmp_path, result):
    """Codex #1: only a trusted 'rejected'/'apply_failed' receipt (or nothing run) releases."""
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is None
    record_apply(tmp_path, INCIDENT_ID, result)
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is not None


def test_trusted_rejection_releases_the_claim(tmp_path):
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is None
    record_apply(tmp_path, INCIDENT_ID, REJECTED)
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is None


def test_an_unsigned_pass_does_not_resolve_the_incident(tmp_path):
    """ADD-06: an unsigned 'verified' result is not trusted, so writes stay blocked."""
    record_apply(tmp_path, INCIDENT_ID, UNSIGNED)
    assert claim_write(tmp_path, INCIDENT_ID, log(tmp_path), "1") is (
        Reason.ONE_CHANGE_PER_VERIFY_CYCLE
    )

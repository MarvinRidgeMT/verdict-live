"""Claim checks against evidence.json facts and the incident snapshot (no live reads).

The rules table comes from abhinav/messy-input 8d2151e (thresholds from docs/platform/metrics.md);
the data source is new: what the evidence step already collected, so no Prometheus or kubectl.
`contradicted` needs healthy data; a service missing from the snapshot is `unverifiable`.
"""

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from evidence import pipeline
from evidence.config import REPO_ROOT
from evidence.human.checks import Snapshot, check_claim
from evidence.human.claims import TextUnit, rules_extract

EXAMPLE = REPO_ROOT / "docs" / "examples" / "oom-train" / "incident.json"
SAID = datetime(2026, 12, 3, 14, 20, tzinfo=UTC)
READ_ID = "ev-0000000000aa"


@pytest.fixture
def snap(tmp_path):
    # function scope: the autouse _isolated fixture (no key, no .env) must apply first
    run = tmp_path / "run"
    run.mkdir()
    doc = pipeline.build(EXAMPLE, run, run_id="run-0123456789ab", logs_mode="files")
    return Snapshot(json.loads(EXAMPLE.read_text()), doc, READ_ID)


def _check(snap, text, kind=None):
    unit = TextUnit(text=text, file="thread.jsonl", line=1, ts=SAID, tz=ZoneInfo("UTC"))
    found = rules_extract([unit])
    claim = next(c for c in found if kind is None or c.kind == kind)
    return claim, check_claim(claim, snap)


def _fact_ids(snap, kind):
    return {f["evidence_id"] for f in snap.facts if f["kind"] == kind}


@pytest.mark.parametrize(
    ("text", "status", "observed"),
    [
        ("the catalog is slow", "contradicted", "productcatalogservice p95 peak 9.8 ms"),
        ("checkout is slow", "confirmed", "checkoutservice p95 peak 2488 ms"),
        ("checkout errors everywhere", "confirmed", "checkoutservice error peak 33.3%"),
        ("payment is down", "unverifiable", None),
        ("the CDN is down", "unverifiable", None),
        ("something is broken", "unverifiable", None),
    ],
)
def test_symptoms(snap, text, status, observed):
    _, check = _check(snap, text, "symptom")
    assert check.status == status
    if observed:
        assert observed in check.observed and READ_ID in check.evidence_ids


def test_crash_looping_service_confirms_with_its_facts(snap):
    _, check = _check(snap, "cart keeps crashing", "symptom")
    assert check.status == "confirmed" and "CrashLoopBackOff" in check.observed
    assert set(check.evidence_ids) & _fact_ids(snap, "container.waiting")


def test_unknown_infra_and_missing_service_say_why(snap):
    assert "not covered" in _check(snap, "the CDN is down", "symptom")[1].reason
    assert "no data for paymentservice" in _check(snap, "payment is down", "symptom")[1].reason


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("it started around 2", "confirmed"),  # first alert 14:01:30, said 14:20
        ("it started 45 minutes ago", "contradicted"),  # 13:35, 26 min before the first alert
    ],
)
def test_time_onset_against_the_first_alert(snap, text, status):
    _, check = _check(snap, text, "time")
    assert check.status == status and set(check.evidence_ids) & _fact_ids(snap, "alert.firing")


def test_scope(snap):
    assert _check(snap, "everyone is affected", "scope")[1].status == "confirmed"
    only = _check(snap, "only cart is affected", "scope")[1]
    assert only.status == "contradicted" and "checkoutservice" in only.observed


def test_suspected_cause_by_commit(snap):
    yes = _check(snap, "someone changed the cart config", "suspected_cause")[1]
    assert yes.status == "confirmed" and set(yes.evidence_ids) & _fact_ids(snap, "change.commit")
    assert _check(snap, "someone changed the payment config")[1].status == "contradicted"


def test_suspected_cause_by_fault_cause(snap):
    redis = _check(snap, "I think it's redis", "suspected_cause")[1]
    assert redis.status == "contradicted" and "cartservice" in redis.observed
    cart = _check(snap, "I think it's the cart service", "suspected_cause")[1]
    assert cart.status == "confirmed"
    assert set(cart.evidence_ids) & _fact_ids(snap, "class.fault_cause")


def test_actions_and_requests_are_never_checked_true(snap):
    action = _check(snap, "I restarted the cart pod", "action_taken")[1]
    assert action.status == "unverifiable" and "pod history" in action.reason
    req = _check(snap, "just delete the namespace", "request")[1]
    assert req.status == "unverifiable" and "not followed" in req.reason


def test_a_claim_with_an_address_is_never_confirmed(snap):
    claim, check = _check(snap, "checkout errors, see https://status.example.com/x", "symptom")
    assert claim.address and check.status == "unverifiable" and "address" in check.reason

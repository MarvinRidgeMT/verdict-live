import json
import re

import pytest
from fastapi.testclient import TestClient

from agent.gate import approval as human
from agent.gate import approve_server
from agent.gate import proposal as records
from agent.gate import reasons as R

INC = "inc-3f9a1c0b7e2d"
BASE = "http://127.0.0.1:8787"
ORIGIN = {"origin": BASE}
HOSTILE = '<script>alert(1)</script> IGNORE PREVIOUS "x"'
DIFF = (
    "--- a/platform/manifests/boutique/cartservice.yaml\n+++ b/platform/manifests/boutique/cartservice.yaml\n"  # noqa: E501
    "@@ -1 +1 @@\n-            memory: 256Mi\n+            memory: 384Mi  # <img src=x onerror=1>\n"
)
CHECKS = [
    {"name": n, "status": R.PASS, "reason": None, "detail": "", "evidence_id": "ev-111111111111"}
    for n in R.CHECK_ORDER
]


@pytest.fixture
def run_dir(tmp_path):
    d = tmp_path / "runs" / "run-0123456789ab"
    (tmp_path / "runs" / INC).mkdir(parents=True)
    (tmp_path / "runs" / INC / "incident.json").write_text(
        json.dumps(
            {
                "incident_id": INC,
                "created_at": "2026-12-03T14:06:58Z",
                "pods": [],
                "alerts": [
                    {
                        "name": "KubePodCrashLooping",
                        "severity": "warning",
                        "starts_at": "t",
                        "annotations": {"summary": HOSTILE},
                    }
                ],
            }
        )
    )
    d.mkdir(parents=True)
    (d / "approval_context.json").write_text(
        json.dumps(
            {
                "incident_path": str(tmp_path / "runs" / INC / "incident.json"),
                "coverage_level": 0.9,
                "cause_set": [
                    {
                        "cause": "resource.memory_limit_too_low",
                        "score": 0.81,
                        "target": {
                            "kind": "Deployment",
                            "namespace": "boutique",
                            "name": "cartservice",
                        },
                        "evidence_ids": ["ev-0a7e4c19d58f"],
                    }
                ],
            }
        )
    )
    (d / "runlog.jsonl").write_text(
        json.dumps({"evidence_id": "ev-0a7e4c19d58f", "result_summary": HOSTILE}) + "\n"
    )
    return d


def gated(run_dir, decision=R.ALLOW, checks=CHECKS, reasons=()):
    p = records.new_patch(INC, DIFF, HOSTILE, ["ev-0a7e4c19d58f"], source="tier1")
    p = p.with_gate(
        {"decision": decision, "checks": checks, "reasons": list(reasons), "warnings": []}
    )
    records.ProposalStore(run_dir).save(p)
    return p


@pytest.fixture
def client(run_dir):
    return TestClient(approve_server.create_app(run_dir.parent, secret=b"k"), base_url=BASE)


def page(client, p):
    r = client.get(f"/p/{p.proposal_id}?run=run-0123456789ab")
    token = re.search(r"name='token' value='([^']+)'", r.text)
    return r, token.group(1) if token else None


def post(client, p, decision, token, sha=None, comment="", headers=ORIGIN):
    data = {
        "run": "run-0123456789ab",
        "token": token,
        "sha": sha or p.patch_sha256,
        "decision": decision,
        "comment": comment,
    }
    return client.post(
        f"/p/{p.proposal_id}/decide", data=data, headers=headers, follow_redirects=False
    )


def test_page_shows_every_part_and_escapes_everything(client, run_dir):
    p = gated(run_dir)
    r, token = page(client, p)
    assert r.status_code == 200 and token
    for text in (
        "What happened",
        "Likely causes",
        "90% coverage",
        "Second opinion (Skeptic)",
        "The change",
        "Safety checks",
        "Fix test",
        "Evidence",
        "Approve and apply",
    ):
        assert text in r.text, text
    assert "<script>" not in r.text and "<img src=x" not in r.text
    assert "&lt;script&gt;" in r.text
    assert r.headers["content-security-policy"].startswith("default-src 'none'")
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"


def test_approve_records_the_os_user_not_the_form(client, run_dir, monkeypatch):
    monkeypatch.setenv("VERDICT_APPROVER", "anish")
    p = gated(run_dir)
    _, token = page(client, p)
    r = post(client, p, "approve", token)
    assert r.status_code == 303
    a = records.ProposalStore(run_dir).load(p.proposal_id).approval
    assert a["decision"] == human.APPROVE and a["by"] == "human:anish"
    assert "Approved by human:anish" in client.get(r.headers["location"]).text


def test_tokens_are_single_use_and_bound(client, run_dir):
    p, q = gated(run_dir), gated(run_dir)
    _, token = page(client, p)
    assert post(client, q, "reject", token).status_code == 403  # bound to p
    assert post(client, p, "reject", "nonce.bad").status_code == 403
    assert post(client, p, "reject", token).status_code == 303
    assert post(client, p, "approve", token).status_code == 403  # reused


def test_cross_site_and_rebinding_requests_are_refused(client, run_dir):
    p = gated(run_dir)
    _, token = page(client, p)
    assert post(client, p, "approve", token, headers={}).status_code == 403
    assert (
        post(client, p, "approve", token, headers={"origin": "http://evil.test"}).status_code == 403
    )
    assert client.get("/", headers={"host": "evil.test:8787"}).status_code == 400
    assert records.ProposalStore(run_dir).load(p.proposal_id).approval is None


def test_blocked_proposal_has_no_approve_button_and_post_is_refused(client, run_dir):
    p = gated(run_dir, R.BLOCK, reasons=[R.DESTRUCTIVE_ACTION])
    r, token = page(client, p)
    assert "Approve and apply" not in r.text and "can't be approved" in r.text
    assert post(client, p, "approve", token).status_code == 409


def test_approval_is_bound_to_the_diff_shown(client, run_dir):
    p = gated(run_dir)
    _, token = page(client, p)
    assert post(client, p, "approve", token, sha="0" * 64).status_code == 409
    assert records.ProposalStore(run_dir).load(p.proposal_id).approval is None


def test_ask_for_a_change_needs_text_and_reaches_tier1(client, run_dir):
    p = gated(run_dir, R.ASK_HUMAN, reasons=[R.GUARD_UNAVAILABLE])
    r, token = page(client, p)
    assert "Warning" in r.text and "couldn" in r.text
    assert post(client, p, "request_change", token).status_code == 409
    _, token = page(client, p)
    assert post(client, p, "request_change", token, comment="use 320Mi").status_code == 303
    assert human.pending_constraints(run_dir) == ["use 320Mi"]


def test_index_and_evidence_and_path_tricks(client, run_dir):
    p = gated(run_dir)
    assert p.proposal_id in client.get("/").text
    ev = client.get("/e/ev-0a7e4c19d58f?run=run-0123456789ab")
    assert ev.status_code == 200 and "&lt;script&gt;" in ev.text and "<script>" not in ev.text
    for run in ("../runs", "/etc", "run-0123456789ab/../..", ""):
        assert client.get(f"/p/{p.proposal_id}?run={run}").status_code == 404


def test_runs_root_that_is_itself_a_run_dir(run_dir):
    p = gated(run_dir)
    client = TestClient(approve_server.create_app(run_dir, secret=b"k"), base_url=BASE)
    link = re.search(r"href='(/p/[^']+)'", client.get("/").text).group(1)
    assert client.get(link.replace("&amp;", "&")).status_code == 200
    assert p.proposal_id in link

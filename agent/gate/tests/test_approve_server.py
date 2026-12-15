import json
import re

import pytest
from fastapi.testclient import TestClient

from agent.gate import approval as human
from agent.gate import approve_server
from agent.gate import proposal as records
from agent.gate import reasons as R
from agent.gate.testkit import sample_preview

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
        {"decision": decision, "checks": checks, "reasons": list(reasons), "warnings": []},
        preview=sample_preview(),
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


def post(client, p, decision, token, sha=None, comment="", headers=ORIGIN, preview_sha=None):
    data = {
        "run": "run-0123456789ab",
        "token": token,
        "sha": sha or p.patch_sha256,
        "preview_sha": preview_sha or human.preview_sha256(p) or "",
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


SKIPPED_FIX_TEST = [
    {**c, "status": R.SKIPPED, "reason": R.FIX_TEST_MISSING} if c["name"] == R.FIX_TEST else c
    for c in CHECKS
]


def gated_without_fix_test(run_dir):
    p = records.new_patch(INC, DIFF, "raise memory", ["ev-0a7e4c19d58f"], source="tier0")
    gate = {"decision": R.ALLOW, "checks": SKIPPED_FIX_TEST, "reasons": [],
            "warnings": [R.FIX_TEST_MISSING]}  # fmt: skip
    p = p.with_gate(gate)
    records.ProposalStore(run_dir).save(p)
    return p


def test_fix_test_not_in_this_version_is_labelled_not_warned(client, run_dir):
    """P7 fix-test copies were cut: a skipped fix test says so instead of a warning."""
    p = gated_without_fix_test(run_dir)
    r, _ = page(client, p)
    assert "Fix test" in r.text and "Not in this version" in r.text
    assert "Not run" not in r.text and "fix_test_missing" not in r.text
    assert "Warning" not in r.text and "wasn&#x27;t tried on a test copy" not in r.text
    assert "Approve and apply" in r.text


def test_fix_test_enabled_keeps_the_not_run_warning(run_dir):
    p = gated_without_fix_test(run_dir)
    app = approve_server.create_app(run_dir.parent, secret=b"k", fix_test_enabled=True)
    r, _ = page(TestClient(app, base_url=BASE), p)
    assert "Not run" in r.text and "fix_test_missing" in r.text and "Warning" in r.text
    assert "Not in this version" not in r.text


def test_failed_fix_test_still_blocks_with_fix_test_off(client, run_dir):
    """The relabel never hides a fix test that ran: a failure is still a block."""
    failed = [
        {**c, "status": R.BLOCK, "reason": R.FIX_TEST_FAILED} if c["name"] == R.FIX_TEST else c
        for c in CHECKS
    ]
    p = gated(run_dir, R.BLOCK, checks=failed, reasons=[R.FIX_TEST_FAILED])
    r, token = page(client, p)
    assert "Not in this version" not in r.text
    assert "fix_test_failed" in r.text and "Approve and apply" not in r.text
    assert post(client, p, "approve", token).status_code == 409


def test_fix_test_config_switch_reads_yaml_off_and_on():
    assert approve_server._fix_test_enabled({"gate": {"fix_test": False}}) is False  # bare off
    assert approve_server._fix_test_enabled({"gate": {"fix_test": "off"}}) is False
    assert approve_server._fix_test_enabled({}) is False
    assert approve_server._fix_test_enabled({"gate": {"fix_test": True}}) is True  # bare on
    assert approve_server._fix_test_enabled({"gate": {"fix_test": "on"}}) is True


def test_report_link_appears_only_when_the_report_exists(client, run_dir):
    p = gated(run_dir)
    r, _ = page(client, p)
    assert "Incident report" not in r.text and f"/r/{INC}" not in r.text
    (run_dir.parent / INC / "report.md").write_text(f"# Incident report: {INC}\n" + HOSTILE)
    r, _ = page(client, p)
    assert f"href='/r/{INC}'" in r.text and f"runs/{INC}/report.md" in r.text


def test_report_is_served_escaped_with_the_page_headers(client, run_dir):
    (run_dir.parent / INC / "report.md").write_text("[x](javascript:1)\n" + HOSTILE)
    r = client.get(f"/r/{INC}")
    assert r.status_code == 200
    assert "<script>" not in r.text and "&lt;script&gt;" in r.text
    assert "<a href='javascript" not in r.text and "[x](javascript:1)" in r.text
    assert r.headers["content-security-policy"].startswith("default-src 'none'")


def test_report_route_refuses_bad_ids_and_missing_reports(client, run_dir):
    (run_dir.parent / "secret.md").write_text("no")
    for bad in (
        "inc-ffffffffffff",
        "..%2Fsecret.md",
        "inc-3f9a1c0b7e2d%2F..%2F..",
        "run-0123456789ab",
    ):
        assert client.get(f"/r/{bad}").status_code == 404, bad
    assert client.get(f"/r/{INC}", headers={"host": "evil.test:8787"}).status_code == 400


# --- verify outcome next to the decision (requests.md row 54) ---------------------------------

RUN = "run-0123456789ab"
COMMIT = "a" * 40
OTHER_INC = "inc-000000000000"


def approved(run_dir, p=None):
    p = p or gated(run_dir)
    human.decide(
        records.ProposalStore(run_dir), p.proposal_id, human.APPROVE, by="human:t",
        shown_sha256=p.patch_sha256, shown_preview_sha256=human.preview_sha256(p),
    )  # fmt: skip
    (run_dir / "verdict.json").write_text(json.dumps({"run_id": RUN}))
    return records.ProposalStore(run_dir).load(p.proposal_id)


def receipts(run_dir, p, *, apply=None, verify=None, sign_verify=True):
    """Write apply.json (signed) and verify.json next to the incident, where verify puts them."""
    from verdict_common.signing import write_signed_json

    inc_dir = run_dir.parent / INC
    write_signed_json(
        inc_dir / "apply.json",
        {"incident_id": INC, "patch_sha256": p.patch_sha256, "applied": True,
         "outcome": "verified", "commit": COMMIT, "started": "2026-12-03T14:10:00.000Z",
         **(apply or {})},
        "apply",
    )  # fmt: skip
    doc = {"incident_id": INC, "run_id": RUN, "fix_commit": COMMIT, "pass": True,
           "contract": "default", "started": "2026-12-03T14:10:05.000Z", "reason": None,
           **(verify or {})}  # fmt: skip
    if sign_verify:
        write_signed_json(inc_dir / "verify.json", doc, "verify")
    else:
        (inc_dir / "verify.json").write_text(json.dumps(doc))


def decision_text(client):
    r = client.get(f"/p/{prop_id(client)}?run={RUN}")
    assert r.status_code == 200
    return r.text.split("id='h-decide'")[1]


def prop_id(client):
    return re.search(r"/p/(prop-[0-9a-f]{12})", client.get("/").text).group(1)


def test_signed_pass_for_this_fix_shows_verified(client, run_dir):
    p = approved(run_dir)
    receipts(run_dir, p)
    text = decision_text(client)
    assert "Verified: signed check passed" in text and "Not verified" not in text
    assert COMMIT[:12] in text


def test_signed_failed_result_is_not_verified(client, run_dir):
    p = approved(run_dir)
    receipts(run_dir, p, verify={"pass": False, "reason": "<b>timeout</b>"})
    text = decision_text(client)
    assert "Not verified (failed)" in text and "Verified: signed" not in text
    assert "&lt;b&gt;timeout&lt;/b&gt;" in text and "<b>timeout" not in text


@pytest.mark.parametrize("how", ["unsigned", "forged", "renamed_fixtest"])
def test_unsigned_or_forged_result_is_not_verified(client, run_dir, how):
    p = approved(run_dir)
    receipts(run_dir, p, sign_verify=how != "unsigned")
    path = run_dir.parent / INC / "verify.json"
    doc = json.loads(path.read_text())
    if how == "forged":
        doc["signature"]["value"] = "0" * 64
        path.write_text(json.dumps(doc))
    elif how == "renamed_fixtest":
        from verdict_common.signing import write_signed_json

        write_signed_json(path, {k: v for k, v in doc.items() if k != "signature"}, "fixtest")
    text = decision_text(client)
    assert "Not verified (unsigned or forged)" in text and "Verified: signed" not in text


def test_unsigned_apply_receipt_is_not_verified(client, run_dir):
    p = approved(run_dir)
    receipts(run_dir, p)
    path = run_dir.parent / INC / "apply.json"
    doc = json.loads(path.read_text())
    doc.pop("signature")
    path.write_text(json.dumps(doc))
    assert "Not verified (unsigned or forged)" in decision_text(client)


@pytest.mark.parametrize(
    "verify",
    [
        {"incident_id": OTHER_INC},
        {"run_id": "run-ffffffffffff"},
        {"fix_commit": "b" * 40},
        {"started": "2026-12-03T14:00:00.000Z"},  # older than this apply
    ],
)
def test_signed_pass_for_another_incident_or_fix_is_not_verified(client, run_dir, verify):
    p = approved(run_dir)
    receipts(run_dir, p, verify=verify)
    text = decision_text(client)
    assert "Not verified (wrong incident or fix)" in text and "Verified: signed" not in text


def test_receipt_for_another_change_is_not_verified(client, run_dir):
    p = approved(run_dir)
    receipts(run_dir, p, apply={"patch_sha256": "0" * 64})
    assert "Not verified (wrong incident or fix)" in decision_text(client)


@pytest.mark.parametrize("missing", ["apply.json", "verify.json"])
def test_missing_result_is_not_verified(client, run_dir, missing):
    p = approved(run_dir)
    receipts(run_dir, p)
    (run_dir.parent / INC / missing).unlink()
    text = decision_text(client)
    assert "Not verified (missing)" in text and "Verified: signed" not in text


def test_fix_not_applied_is_not_verified(client, run_dir):
    p = approved(run_dir)
    receipts(run_dir, p, apply={"applied": False, "outcome": "rejected", "commit": None})
    assert "Not verified (failed)" in decision_text(client)


def test_unloadable_key_is_reported_not_verified(client, run_dir, monkeypatch):
    from verdict_common import signing

    p = approved(run_dir)
    receipts(run_dir, p)
    monkeypatch.setattr(signing, "_KEY_CACHE", {})
    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(run_dir / "no-such.key"))
    text = decision_text(client)
    assert "Not verified (not checked)" in text and "Verified: signed" not in text


def test_no_verify_line_before_approval_or_after_rejection(client, run_dir):
    p = gated(run_dir)
    receipts(run_dir, p)
    assert "erified" not in decision_text(client)
    human.decide(records.ProposalStore(run_dir), p.proposal_id, human.REJECT, by="human:t")
    assert "erified" not in decision_text(client)


@pytest.mark.parametrize(
    "head, shown",
    [(COMMIT, "Verified: signed check passed"), ("c" * 40, "Not verified (wrong incident or fix)")],
)
def test_resync_reads_its_signed_resync_receipt(client, run_dir, head, shown):
    from verdict_common.signing import write_signed_json

    p = records.new_resync(INC, "Deployment", "cartservice", source="tier0")
    p = p.with_gate(
        {"decision": R.ALLOW, "checks": CHECKS, "reasons": [], "warnings": []},
        preview=sample_preview(),  # #141: approval needs a sealed preview
    )
    records.ProposalStore(run_dir).save(p)
    p = approved(run_dir, p)
    receipts(run_dir, p)  # verify.json checked COMMIT
    write_signed_json(
        run_dir.parent / INC / "resync.json",
        {"incident_id": INC, "head": head, "applied": ["Deployment/boutique/cartservice"],
         "passed": True, "started": "2026-12-03T14:10:00.000Z"},
        "resync",
    )  # fmt: skip
    assert shown in decision_text(client)


def test_page_shows_the_dry_run_diff_and_blast_radius(client, run_dir):
    p = gated(run_dir)
    r, _ = page(client, p)
    assert "What will change on the cluster" in r.text
    assert "containers[name=server].resources.limits.memory" in r.text
    assert "&quot;256Mi&quot;" in r.text and "&quot;384Mi&quot;" in r.text
    assert "Accepted" in r.text and "Restarts 2 pod(s)" in r.text
    assert f"name='preview_sha' value='{p.preview['sha256']}'" in r.text


def test_approval_is_bound_to_the_preview_shown(client, run_dir):
    p = gated(run_dir)
    _, token = page(client, p)
    assert post(client, p, "approve", token, preview_sha="0" * 64).status_code == 409
    assert records.ProposalStore(run_dir).load(p.proposal_id).approval is None


def test_proposal_without_a_preview_cannot_be_approved(client, run_dir):
    p = records.new_patch(INC, DIFF, "r", ["ev-0a7e4c19d58f"], source="tier1")
    p = p.with_gate({"decision": R.ALLOW, "checks": CHECKS, "reasons": [], "warnings": []})
    records.ProposalStore(run_dir).save(p)
    r, token = page(client, p)
    assert "No verified preview" in r.text
    assert post(client, p, "approve", token).status_code == 409

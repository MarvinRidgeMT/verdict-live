"""Claim payloads: what a cited id vouches for (never a line's token, cost or latency fields)."""

import json

from postmortem.cite import source_evidence
from postmortem.claimcheck import check
from postmortem.load import load_run, reload
from postmortem.payloads import canonical_sha, claim_payloads


def _append(run_dir, line):
    with (run_dir / "runlog.jsonl").open("a") as fh:
        fh.write(json.dumps(line) + "\n")


def _first_line(run_dir):
    return json.loads((run_dir / "runlog.jsonl").read_text().splitlines()[0])


def test_runlog_payload_is_summary_extra_and_time(run_dir):
    payloads = claim_payloads(load_run(run_dir))
    entry = {
        "ts": "2026-12-03T14:07:20.112Z",
        "result_summary": "cartservice-6b7d9c8f5-x2k4q/server OOMKilled exit 137, 6 restarts",
        "names": {"component": "sie.extract", "tool": "extract.container_state"},
    }
    assert entry in payloads["ev-0a7e4c19d58f"]  # plus the evidence.json fact with this id
    assert not any("tokens_in" in p or "cost_usd" in p for p in payloads["ev-0a7e4c19d58f"])


def test_token_counts_cannot_support_a_claim(run_dir):
    line = {
        **_first_line(run_dir),
        "evidence_id": "ev-6e6e6e6e6e6e",
        "tokens_out": 23,
        "cost_usd": 23.0,
        "latency_ms": 23.0,
        "result_summary": "the pod restarted",
    }
    _append(run_dir, line)
    bundle = load_run(run_dir)
    known = {x["evidence_id"] for x in bundle.runlog}
    md = "## 3. Impact\n\n- The pod restarted 23 times [ev-6e6e6e6e6e6e].\n"
    (failure,) = check(md, known, claim_payloads(bundle))
    assert failure.reason == "number 23 is not in the payload of ev-6e6e6e6e6e6e"


def test_source_line_payload_is_document(run_dir):
    bundle = load_run(run_dir)
    ev = source_evidence(bundle, "incident")
    payloads = claim_payloads(reload(bundle))
    assert payloads[ev] == [bundle.incident]


def test_stale_source_line_vouches_for_nothing(run_dir):
    bundle = load_run(run_dir)
    ev = source_evidence(bundle, "incident")
    doc = json.loads((run_dir / "incident.json").read_text())
    doc["alerts"][0]["annotations"]["summary"] = "changed after the read"
    (run_dir / "incident.json").write_text(json.dumps(doc))
    assert claim_payloads(load_run(run_dir)).get(ev, []) == []


def test_derive_payload_is_values(run_dir):
    values = {"duration": {"value": 935, "display": "15 min 35 s", "from": []}}
    line = {
        **_first_line(run_dir),
        "evidence_id": "ev-de0de0de0de0",
        "component": "report.derive",
        "tier": "platform",
        "tool": "derive.values",
        "extra": {"values": values, "sha256": canonical_sha(values)},
    }
    _append(run_dir, line)
    assert claim_payloads(load_run(run_dir))["ev-de0de0de0de0"] == [values]


def test_tampered_derive_values_vouch_for_nothing(run_dir):
    values = {"duration": {"value": 935, "display": "15 min 35 s", "from": []}}
    forged = {"duration": {"value": 23, "display": "23 s", "from": []}}
    line = {
        **_first_line(run_dir),
        "evidence_id": "ev-de1de1de1de1",
        "component": "report.derive",
        "tier": "platform",
        "tool": "derive.values",
        "extra": {"values": forged, "sha256": canonical_sha(values)},
    }
    _append(run_dir, line)
    assert claim_payloads(load_run(run_dir)).get("ev-de1de1de1de1", []) == []


def test_evidence_facts_and_human_entries_are_payloads(human_run_dir):
    bundle = load_run(human_run_dir)
    payloads = claim_payloads(bundle)
    fact = bundle.evidence["facts"][0]
    assert fact in payloads[fact["evidence_id"]]
    entry = bundle.human["timeline"][0]
    assert entry in payloads[entry["evidence_id"]]

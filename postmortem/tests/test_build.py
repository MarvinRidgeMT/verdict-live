import json

from postmortem.build import build_postmortem
from postmortem.load import load_run

NOW = "2026-12-03T15:00:00.000Z"


def _pm(run_dir):
    return build_postmortem(load_run(run_dir), now=NOW)


def _texts(facts):
    return " | ".join(f.text for f in facts)


def _fact(facts, prefix):
    return next(f for f in facts if f.text.startswith(prefix))


def test_impact_times_come_from_alerts_and_verify(run_dir):
    impact = _pm(run_dir).impact
    assert "2026-12-03T14:01:30.000Z" in _fact(impact, "Start").text
    assert "2026-12-03T14:17:05.884Z" in _fact(impact, "End").text
    assert "15 min 35 s" in _fact(impact, "Duration").text


def test_impact_services_and_symptom(run_dir):
    impact = _pm(run_dir).impact
    assert "cartservice" in _fact(impact, "Affected services").text
    assert "frontend" in _fact(impact, "Affected services").text
    assert "18.4%" in _fact(impact, "User-facing symptom").text  # the critical alert's summary


def test_impact_peaks_cite_spanmetrics_facts(run_dir):
    impact = _pm(run_dir).impact
    err = _fact(impact, "Peak error rate")
    assert "18.4%" in err.text and err.evidence_ids == ("ev-2b8e61f0c3a7",)
    p95 = _fact(impact, "Peak p95 latency")
    assert "5012 ms" in p95.text and p95.evidence_ids == ("ev-6d1f93a2e7c4",)


def test_missing_metrics_are_unknown_not_invented(run_dir):
    (run_dir / "evidence.json").unlink()
    impact = _pm(run_dir).impact
    err = _fact(impact, "Peak error rate")
    assert err.text.endswith("unknown (no error-rate query in evidence).")
    assert _fact(impact, "Peak error rate").evidence_ids == ()


def test_end_is_unknown_without_a_verified_fix(run_dir):
    (run_dir / "apply.json").unlink()
    impact = _pm(run_dir).impact
    assert "unknown" in _fact(impact, "End").text
    assert "unknown" in _fact(impact, "Duration").text


def test_root_cause_lists_set_and_human_decision(run_dir):
    rc = _pm(run_dir).root_cause
    text = _texts(rc)
    assert "memory_limit_too_low" in text and "0.81" in text
    assert "cpu_limit_too_low" in text
    assert "90%" in text
    multi = _fact(rc, "The cause set has 2 causes")
    assert multi.evidence_ids
    decision = _fact(rc, "Human decision")
    assert "sid" in decision.text and "memory_limit_too_low" in decision.text
    assert decision.evidence_ids == ("ev-a7d24c6e01f8",)


def test_root_cause_includes_the_agents_cited_claims(run_dir):
    rc = _pm(run_dir).root_cause
    claim = next(f for f in rc if "OOMKilled" in f.text)
    assert claim.evidence_ids == ("ev-0a7e4c19d58f",)


def test_resolution_diff_approval_verify_signature(run_dir):
    pm = _pm(run_dir)
    assert pm.diff.startswith("--- a/platform/manifests/boutique/cartservice.yaml")
    text = _texts(pm.resolution)
    assert "Approved by sid" in text
    assert "verified" in text
    assert _fact(pm.resolution, "Verify checks").text.startswith("Verify checks: 4 of 4 passed")
    assert "unsigned" in _fact(pm.resolution, "Signatures").text
    assert _fact(pm.resolution, "Durable check").text == (
        "Durable check: unknown (not reported by verify)."
    )


def test_resolution_reads_signature_and_durable_fields_when_present(run_dir):
    doc = json.loads((run_dir / "apply.json").read_text())
    doc["durable"] = {"pass": True, "detail": "no regression 10 min after verify"}
    doc["scope"] = {"pass": False, "detail": "frontend Deployment changed too"}
    (run_dir / "apply.json").write_text(json.dumps(doc))
    res = _pm(run_dir).resolution
    assert _fact(res, "Durable check").text.startswith("Durable check: pass")
    assert _fact(res, "Scope check").text.startswith("Scope check: fail")


def test_resolution_without_apply_says_not_applied(run_dir):
    (run_dir / "apply.json").unlink()
    assert "not applied" in _texts(_pm(run_dir).resolution)


def test_reverted_fix_is_reported(run_dir):
    doc = json.loads((run_dir / "apply.json").read_text())
    doc.update(outcome="reverted", verified=False, reverted=True, revert_commit="abc1234")
    doc["verify"].update({"pass": False, "failed_checks": ["pods_ready"]})
    (run_dir / "apply.json").write_text(json.dumps(doc))
    pm = _pm(run_dir)
    assert "reverted" in _texts(pm.resolution)
    assert "pods_ready" in _texts(pm.resolution)
    assert "reverted" in _texts(pm.went_badly)


def test_went_well_and_badly_from_facts(run_dir):
    pm = _pm(run_dir)
    well, badly = _texts(pm.went_well), _texts(pm.went_badly)
    assert "Time to healthy: 15 min 35 s" in well
    assert "8412 tokens in" in badly and "$0.0573" in badly
    assert "refused 1 proposed action before" in well


def test_tier0_zero_tokens_went_well(run_dir):
    doc = json.loads((run_dir / "verdict.json").read_text())
    doc["tier"] = "0"
    (run_dir / "verdict.json").write_text(json.dumps(doc))
    lines = [json.loads(x) for x in (run_dir / "runlog.jsonl").read_text().splitlines()]
    kept = [x for x in lines if x["component"] != "tier1"]
    (run_dir / "runlog.jsonl").write_text("".join(json.dumps(x) + "\n" for x in kept))
    assert "zero frontier-model tokens" in _texts(_pm(run_dir).went_well)


def test_contradicted_human_claims_are_noted(human_run_dir):
    assert "contradicted" in _texts(_pm(human_run_dir).went_badly)


def test_follow_ups_are_tagged_suggestions(run_dir):
    follow_ups = _pm(run_dir).follow_ups
    assert follow_ups
    assert all(f.text.startswith("Suggestion:") for f in follow_ups)
    assert "80%" in follow_ups[0].text and "cartservice" in follow_ups[0].text


def test_drift_follow_up(run_dir):
    doc = json.loads((run_dir / "apply.json").read_text())
    doc["refusals"] = ["live object differs from Git HEAD (drift)"]
    (run_dir / "apply.json").write_text(json.dumps(doc))
    assert "Git-only changes" in _texts(_pm(run_dir).follow_ups)


def test_sections_two_to_five_cite_or_say_unknown(run_dir):
    pm = _pm(run_dir)
    for fact in (*pm.summary, *pm.impact, *pm.root_cause, *pm.resolution):
        assert fact.evidence_ids or "unknown" in fact.text, fact.text


def test_evidence_index_covers_every_cited_id(run_dir):
    pm = _pm(run_dir)
    cited = {e for f in pm.all_facts() for e in f.evidence_ids}
    cited |= {r.evidence_id for r in pm.timeline}
    indexed = {ref.evidence_id for ref in pm.evidence_index}
    assert cited == indexed
    assert all(ref.line_no >= 1 for ref in pm.evidence_index)


def test_summary_has_two_or_three_cited_sentences(run_dir):
    summary = _pm(run_dir).summary
    assert 2 <= len(summary) <= 3
    assert all(f.evidence_ids for f in summary)


def test_summary_writer_output_is_used_when_valid(run_dir):
    def writer(facts):
        return [type(facts[0])("Custom summary.", facts[0].evidence_ids)] * 2

    pm = build_postmortem(load_run(run_dir), now=NOW, summary_writer=writer)
    assert pm.summary[0].text == "Custom summary."


def test_summary_writer_with_uncited_sentence_falls_back_to_template(run_dir):
    def writer(facts):
        return [type(facts[0])("Made up claim.", ())]

    pm = build_postmortem(load_run(run_dir), now=NOW, summary_writer=writer)
    assert pm.summary[0].text != "Made up claim."
    assert all(f.evidence_ids for f in pm.summary)


# --- review findings ------------------------------------------------------------------


def _edit(run_dir, name, **changes):
    doc = json.loads((run_dir / name).read_text())
    doc.update(changes)
    (run_dir / name).write_text(json.dumps(doc))
    return doc


def test_rejected_choice_is_not_called_confirmed(run_dir):
    _edit(run_dir, "approval.json", approved=False)
    pm = _pm(run_dir)
    assert "confirmed" not in _texts(pm.summary)
    assert "rejected the fix" in _texts(pm.root_cause)


def test_reverted_apply_with_null_verify_does_not_crash(run_dir):
    _edit(run_dir, "apply.json", outcome="reverted", verified=False, reverted=True, verify=None)
    pm = _pm(run_dir)
    assert "no checks named" in _texts(pm.went_badly)


def test_null_failed_checks_does_not_crash(run_dir):
    doc = json.loads((run_dir / "apply.json").read_text())
    doc["verify"]["failed_checks"] = None
    (run_dir / "apply.json").write_text(json.dumps(doc))
    _pm(run_dir)


def test_alertmanager_zero_ends_at_is_not_an_end_time(run_dir):
    (run_dir / "apply.json").unlink()
    doc = json.loads((run_dir / "incident.json").read_text())
    for alert in doc["alerts"]:
        alert["ends_at"] = "0001-01-01T00:00:00Z"
    (run_dir / "incident.json").write_text(json.dumps(doc))
    pm = _pm(run_dir)
    assert "unknown" in _fact(pm.impact, "End").text
    assert not any(r.ts.year == 1 for r in pm.timeline)


def test_resolved_alerts_do_not_end_an_incident_whose_fix_was_reverted(run_dir):
    _edit(run_dir, "apply.json", outcome="reverted", verified=False, reverted=True)
    doc = json.loads((run_dir / "incident.json").read_text())
    for alert in doc["alerts"]:
        alert["ends_at"] = "2026-12-03T14:30:00Z"
    (run_dir / "incident.json").write_text(json.dumps(doc))
    assert "unknown" in _fact(_pm(run_dir).impact, "End").text


def test_postmortem_model_calls_are_not_incident_usage(run_dir):
    lines = [json.loads(x) for x in (run_dir / "runlog.jsonl").read_text().splitlines()]
    kept = [x for x in lines if x["component"] != "tier1"]
    own = dict(
        kept[0],
        component="postmortem.write",
        tier="1",
        model="claude-opus-5-5",
        tokens_in=900,
        evidence_id="ev-aaaaaaaaaaa1",
    )
    (run_dir / "runlog.jsonl").write_text("".join(json.dumps(x) + "\n" for x in [*kept, own]))
    _edit(run_dir, "verdict.json", tier="0")
    pm = _pm(run_dir)
    assert "zero frontier-model tokens" in _texts(pm.went_well)
    assert "Tier 1 used" not in _texts(pm.went_badly)


def test_plain_number_metrics_are_not_guessed(run_dir):
    doc = json.loads((run_dir / "evidence.json").read_text())
    doc["facts"][1]["value"] = 0.184
    doc["facts"][2]["value"] = 5.012
    (run_dir / "evidence.json").write_text(json.dumps(doc))
    impact = _pm(run_dir).impact
    assert "unknown" in _fact(impact, "Peak error rate").text
    assert "unknown" in _fact(impact, "Peak p95 latency").text


def test_verify_json_disagreeing_with_apply_is_reported(run_dir):
    doc = json.loads((run_dir / "verify.json").read_text())
    doc["pass"] = False
    doc["checks"][0]["pass"] = False
    (run_dir / "verify.json").write_text(json.dumps(doc))
    pm = _pm(run_dir)
    assert "disagree" in _texts(pm.went_badly)


def test_service_names_come_from_pod_owner_not_name_splitting(run_dir):
    doc = json.loads((run_dir / "incident.json").read_text())
    doc["alerts"][0]["labels"]["pod"] = "rabbit-mq-0"
    (run_dir / "incident.json").write_text(json.dumps(doc))
    assert "rabbit-mq-0" in _fact(_pm(run_dir).impact, "Affected services").text


def test_back_to_prefix_state_reads_as_words(run_dir):
    _edit(
        run_dir,
        "apply.json",
        outcome="reverted",
        verified=False,
        reverted=True,
        back_to_prefix_state=True,
        revert_commit="abc1234",
    )
    text = _texts(_pm(run_dir).resolution)
    assert "back to the pre-fix state: yes" in text and "True" not in text

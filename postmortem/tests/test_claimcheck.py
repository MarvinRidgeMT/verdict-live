"""Claim check: ids must exist in this run's log and numbers must come from cited payloads."""

import pytest

from postmortem.claimcheck import check, numbers_in

EV_LOG = "ev-0a7e4c19d58f"  # a get_pod_logs call
EV_ERR = "ev-2b8e61f0c3a7"  # an error-rate query
EV_DOC = "ev-358b7c396168"  # incident.json read
EV_DERIVE = "ev-d0d0d0d0d0d0"  # report.derive values
KNOWN = {EV_LOG, EV_ERR, EV_DOC, EV_DERIVE}
PAYLOADS = {
    EV_LOG: [
        {"result_summary": "OOMKilled exit 137, 6 restarts", "ts": "2026-12-03T14:07:22.418Z"}
    ],
    EV_ERR: [{"value": {"peak": 0.18412}, "subject": {"name": "frontend"}}],
    EV_DOC: [
        {
            "alerts": [{"starts_at": "2026-12-03T19:31:30+05:30", "name": "KubePodCrashLooping"}],
            "tier": "0",
            "coverage_level": 0.9,
            "score": 0.8137,
        }
    ],
    EV_DERIVE: [{"frontier": {"value": {"cost_usd": 0.05731}, "display": "$0.0573"}}],
}


def _doc(section: int, body: str) -> str:
    return f"# Report: inc-3f9a1c0b7e2d\n\n## {section}. Section\n\n{body}\n"


def _reasons(body: str, section: int = 3) -> list[str]:
    return [f.reason for f in check(_doc(section, body), KNOWN, PAYLOADS)]


# --- evidence ids -------------------------------------------------------------------------


def test_missing_id_fails():
    failures = check(_doc(3, "- The cart crashed."), KNOWN, PAYLOADS)
    assert [f.reason for f in failures] == ["no evidence id"]
    assert failures[0].sentence == "The cart crashed."
    assert failures[0].section == 3


def test_unknown_id_fails():
    assert _reasons("- Verified [ev-ffffffffffff].") == [
        "evidence id ev-ffffffffffff is not in this run's run log"
    ]


def test_id_from_other_run_is_unknown():
    # The caller passes only this run's ids; an id logged by another run is not among them.
    other_run_id = "ev-abcabcabcabc"
    assert _reasons(f"- The pod restarted [{other_run_id}].") == [
        f"evidence id {other_run_id} is not in this run's run log"
    ]


def test_second_sentence_needs_its_own_id():
    assert _reasons(f"- The cart crashed [{EV_LOG}]. Then it recovered.") == ["no evidence id"]


def test_id_inside_quotes_does_not_count():
    assert _reasons(f"- Agent finding: “see {EV_LOG}”.") == ["no evidence id"]


def test_unknown_sentence_exempt():
    assert _reasons("- Peak p95 latency: unknown (no latency query in evidence).") == []


def test_headers_and_fences_skipped():
    body = (
        "| Field | Value | Evidence |\n|---|---|---|\n"
        f"| Tier | 0 | {EV_DOC} |\n\n"
        "```diff\n-  memory: 96Mi\n+  memory: 128Mi\n```"
    )
    assert _reasons(body, section=1) == []


def test_sections_seven_and_eight_not_checked():
    assert check(_doc(7, "- Suggestion: add an alert at 80%."), KNOWN, PAYLOADS) == []
    assert check(_doc(8, "| ev-ffffffffffff | x | y | 3 |"), KNOWN, PAYLOADS) == []


def test_sections_one_to_six_checked():
    for section in range(1, 7):
        assert check(_doc(section, "- Uncited."), KNOWN, PAYLOADS), section


# --- numbers ------------------------------------------------------------------------------


def test_model_invented_number_fails():
    reasons = _reasons(f"- Errors peaked at 23% on the frontend [{EV_ERR}].", section=2)
    assert reasons == [f"number 23% is not in the payload of {EV_ERR}"]


def test_number_in_payload_passes():
    assert _reasons(f"- cartservice exited 137 after 6 restarts [{EV_LOG}].") == []


def test_number_must_be_in_a_cited_payload_not_any_payload():
    # 137 is in EV_LOG's payload, but the sentence cites only EV_ERR.
    assert _reasons(f"- It exited 137 [{EV_ERR}].") == [
        f"number 137 is not in the payload of {EV_ERR}"
    ]


def test_display_rounding():
    assert _reasons(f"- Peak error rate: 18.4% (frontend) [{EV_ERR}].") == []
    assert _reasons(f"- Score 0.81 at 90% coverage [{EV_DOC}].") == []
    assert _reasons(f"- Frontier cost $0.0573 [{EV_DERIVE}].") == []
    assert _reasons(f"- Peak error rate: 19% [{EV_ERR}].") == [
        f"number 19% is not in the payload of {EV_ERR}"
    ]


def test_digits_in_names_must_be_in_the_cited_payload():
    # Every digit run counts (review finding 2); names quoted from the payload still pass.
    assert _reasons(f"- Pod cartservice-x2k4q exited 137 [{EV_LOG}].") == [
        f"number 2 is not in the payload of {EV_LOG}"
    ]
    assert _reasons(f"- Our own code span `9d0e7c1a5b` is not a claim [{EV_LOG}].") == []


def test_units_are_checked():
    assert _reasons(f"- The limit was 96Mi [{EV_LOG}].") == [
        f"number 96 is not in the payload of {EV_LOG}"
    ]


def test_numbers_inside_quotes_are_checked():
    assert _reasons(f"- Agent finding: “it restarted 9 times” [{EV_LOG}].") == [
        f"number 9 is not in the payload of {EV_LOG}"
    ]


def test_timestamp_matches_instant():
    # payload has +05:30, the sentence shows the same instant in UTC
    assert _reasons(f"- Start: 2026-12-03T14:01:30.000Z [{EV_DOC}].") == []
    assert _reasons(f"- Start: 2026-12-03T14:02:30.000Z [{EV_DOC}].") == [
        f"time 2026-12-03T14:02:30.000Z is not in the payload of {EV_DOC}"
    ]


def test_timeline_row_checks_its_time():
    row = f"| 2026-12-03T14:07:22.418Z | agent | get_pod_logs: OOMKilled exit 137 | {EV_LOG} |"
    table = "| Time (UTC) | Source | What happened | Evidence |\n|---|---|---|---|\n" + row
    assert _reasons(table, section=4) == []


def test_numbers_in_tokenizes_payload_strings_and_values():
    found = numbers_in([{"a": 0.5, "b": "took 12 s at 2026-12-03T14:00:00Z", "c": True}])
    assert 0.5 in found.values and 12.0 in found.values
    assert len(found.instants) == 1
    assert 1.0 not in found.values  # booleans are not numbers


# --- citation syntax (Codex review: only bracket groups / the evidence cell count) ---------


def test_bare_id_is_not_a_citation():
    assert _reasons(f"- The pod restarted, see {EV_LOG}.") == ["no evidence id"]


def test_id_in_straight_quotes_does_not_count():
    assert _reasons(f'- Agent finding: "restarted [{EV_LOG}]".') == ["no evidence id"]


def test_escaped_brackets_are_not_a_citation():
    assert _reasons(f"- Text \\[{EV_LOG}\\].") == ["no evidence id"]


def test_table_row_cites_last_cell_only():
    header = "| Time (UTC) | Source | What happened | Evidence |\n|---|---|---|---|\n"
    forged = f"| 2026-12-03T14:07:22.418Z | agent | says {EV_LOG} |  |"
    assert _reasons(header + forged, section=4) == ["no evidence id"]
    many = f"| Cause set | x | {EV_LOG}, {EV_DOC} |"
    assert _reasons("| Field | Value | Evidence |\n|---|---|---|\n" + many, section=1) == []


def test_escaped_markdown_cannot_hide_a_number():
    assert _reasons(f"- It restarted \\*23\\* times [{EV_LOG}].") == [
        f"number 23 is not in the payload of {EV_LOG}"
    ]
    assert _reasons(f"- Escaped span \\`23\\` [{EV_LOG}].") == [
        f"number 23 is not in the payload of {EV_LOG}"
    ]


def test_numbers_in_our_code_spans_are_not_claims():
    assert _reasons(f"- Commit `1234567` applied [{EV_LOG}].") == []


def test_bold_label_lines_are_not_claims():
    assert _reasons("**What helped**", section=6) == []
    assert _reasons("**Refuted hypotheses**", section=5) == []


def test_unknown_label_may_hold_an_apostrophe():
    assert _reasons("- What didn't: unknown (nothing in the evidence stands out).", 6) == []


@pytest.mark.parametrize(
    "claim",
    ["a 90-minute window", "restarts:47 seen", "restarted 47times", "-5 pods", "5-10 retries",
     "version 1.2.3", "load 1e5 req"],
)  # fmt: skip
def test_numbers_glued_to_text_are_checked(claim):
    # review finding 2: each of these used to pass while citing a payload without the number
    assert _reasons(f"- The pod saw {claim} [{EV_LOG}].")


def test_clock_times_match_clock_times_in_the_payload():
    payloads = {EV_LOG: [{"result_summary": "deploy finished 14:05, pod OOMKilled"}]}
    md = _doc(4, f"- Deploy finished 14:05 [{EV_LOG}].")
    assert check(md, KNOWN, payloads) == []
    md = _doc(4, f"- Deploy finished 14:06 [{EV_LOG}].")
    assert check(md, KNOWN, payloads)


def test_whole_numbers_do_not_round_down_from_fractions():
    assert _reasons(f"- The pod restarted 0 times [{EV_ERR}].") == [
        f"number 0 is not in the payload of {EV_ERR}"
    ]


def test_summary_gets_no_unknown_exemption():
    md = "## 2. Summary\n\nRoot cause: unknown (alice was reckless).\n"
    assert [f.reason for f in check(md, KNOWN, PAYLOADS)] == ["no evidence id"]

from postmortem.citations import check

KNOWN = {"ev-0a7e4c19d58f", "ev-2b8e61f0c3a7"}


def _doc(section: int, body: str) -> str:
    return f"# Postmortem: inc-3f9a1c0b7e2d\n\n## {section}. Section\n\n{body}\n"


def test_sentence_without_evidence_id_fails():
    problems = check(_doc(2, "- The cart crashed."), KNOWN)
    assert len(problems) == 1
    assert "no evidence id" in problems[0]
    assert "The cart crashed." in problems[0]


def test_cited_sentence_passes():
    assert check(_doc(2, "- The cart crashed [ev-0a7e4c19d58f]."), KNOWN) == []


def test_second_sentence_in_a_line_needs_its_own_id():
    body = "- The cart crashed [ev-0a7e4c19d58f]. Then it recovered."
    assert len(check(_doc(4, body), KNOWN)) == 1


def test_unknown_evidence_id_fails():
    problems = check(_doc(5, "- Verified [ev-ffffffffffff]."), KNOWN)
    assert problems and "ev-ffffffffffff" in problems[0]


def test_unknown_value_sentence_is_exempt():
    assert check(_doc(2, "- Peak p95 latency: unknown (no trace query in evidence)."), KNOWN) == []


def test_fenced_code_is_skipped():
    assert check(_doc(5, "```diff\n-  memory: 96Mi\n+  memory: 128Mi\n```"), KNOWN) == []


def test_sections_six_to_eight_are_not_checked():
    assert check(_doc(6, "- Things went fine."), KNOWN) == []
    assert check(_doc(7, "- Suggestion: add an alert."), KNOWN) == []


def test_summary_is_checked():
    doc = "# Postmortem\n\n## 1. Summary\n\nIt broke [ev-0a7e4c19d58f]. It was fixed.\n"
    assert len(check(doc, KNOWN)) == 1


def test_timeline_rows_need_an_id_but_header_rows_do_not():
    table = (
        "| Time (UTC) | Source | What happened | Evidence |\n"
        "|---|---|---|---|\n"
        "| 2026-12-03T14:01:30.000Z | alert | Crash | ev-0a7e4c19d58f |\n"
        "| 2026-12-03T14:02:00.000Z | agent | Did a thing |  |"
    )
    problems = check(_doc(3, table), KNOWN)
    assert len(problems) == 1
    assert "Did a thing" in problems[0]


def test_quoted_text_is_one_unit():
    body = "- Alert summary “Pod is crash looping. Restarts high.” [ev-0a7e4c19d58f]."
    assert check(_doc(2, body), KNOWN) == []


def test_decimals_do_not_split_sentences():
    assert check(_doc(4, "- Score 0.81 at coverage 0.9 [ev-0a7e4c19d58f]."), KNOWN) == []

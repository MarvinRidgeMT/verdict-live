"""S4 behaviour: verdict box, derived numbers, Skeptic, provenance, fallback pipeline, JSON."""

import json
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from postmortem import derive, link_for
from postmortem.build import build_report
from postmortem.context import Ctx
from postmortem.load import load_run, reload
from postmortem.model import Fact
from postmortem.pipeline import generate
from postmortem.sections import provenance, safe, verdict_box
from postmortem.summary_llm import model_writer
from postmortem.tests.conftest import make_run_dir

SCHEMA = Path(__file__).resolve().parents[2] / "contracts" / "report.schema.json"
NOW = "2026-12-01T00:00:00.000Z"
TOP_LEVEL = {
    "incident_id", "run_id", "verdict", "summary", "impact", "timeline", "root_cause",
    "resolution", "follow_ups", "evidence_index", "claim_check", "generated_by",
}  # fmt: skip


def _lines(run_dir):
    return [json.loads(x) for x in (run_dir / "runlog.jsonl").read_text().splitlines() if x]


def _write_lines(run_dir, lines):
    (run_dir / "runlog.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))


def _edit(run_dir, name, **changes):
    doc = json.loads((run_dir / name).read_text())
    doc.update(changes)
    (run_dir / name).write_text(json.dumps(doc))


def _box(run_dir) -> dict[str, str]:
    facts = verdict_box(Ctx(load_run(run_dir)))
    return dict(f.text.rstrip(".").split(": ", 1) for f in facts)


def _tier0(run_dir):
    _edit(run_dir, "verdict.json", tier="0", decision="fixed")
    _write_lines(run_dir, [x for x in _lines(run_dir) if x["tier"] != "1" or not x["model"]])


# --- verdict box --------------------------------------------------------------------------


def test_verdict_box_tier0_fix(run_dir):
    _tier0(run_dir)
    box = _box(run_dir)
    assert box["Decision"] == "fixed (`fixed`)"
    assert box["Tier"] == "0"
    assert box["Outcome"] == "fixed"
    assert box["Frontier use"] == "0 in / 0 out tokens, $0.0000 (0 calls)"
    assert box["Time to healthy"] == "15 min 35 s"
    assert box["Verify"] == "passed (4 of 4 checks passed)"


def test_verdict_box_tier1_costs(run_dir):
    lines = _lines(run_dir)
    model_line = next(x for x in lines if x["model"])
    legacy = {**model_line, "component": "postmortem.write", "evidence_id": "ev-01d01d01d01d"}
    mine = {**model_line, "component": "report.write", "evidence_id": "ev-02d02d02d02d"}
    _write_lines(run_dir, [*lines, legacy, mine])
    box = _box(run_dir)
    assert box["Decision"] == "fixed (`fixed`)"  # a person approved, then verify passed
    assert box["Frontier use"] == "8412 in / 611 out tokens, $0.0573 (1 call)"
    assert box["Cause set"].startswith("`memory_limit_too_low` 0.81, `cpu_limit_too_low` 0.12")
    assert box["Cause set"].endswith("at 90% coverage")


def test_coverage_interval_shown_and_claim_checked(run_dir):
    """A verdict with a calibration's coverage range shows it next to the target, in the box
    and in the root-cause facts, and its numbers pass the claim check (they are in verdict.json)."""
    interval = {"low": 0.8047, "high": 0.9722, "quantiles": [0.05, 0.95], "n_calibration": 30}
    _edit(run_dir, "verdict.json", coverage_interval=interval)
    spread = "with 30 calibration cases, actual coverage is likely between 80% and 97%"
    assert _box(run_dir)["Cause set"].endswith(f"at 90% target coverage ({spread})")
    result = generate(load_run(run_dir), now=NOW)
    assert result.doc["claim_check"] == {"passed": True, "failures": []}
    assert f"The cause set is a conformal set at 90% target coverage; {spread}" in result.markdown


def test_legacy_postmortem_model_lines_not_counted(run_dir):
    lines = _lines(run_dir)
    model_line = next(x for x in lines if x["model"])
    legacy = {**model_line, "component": "postmortem.write", "evidence_id": "ev-03d03d03d03d"}
    _write_lines(run_dir, [*lines, legacy])
    assert len(Ctx(load_run(run_dir)).frontier_lines()) == 1


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("signature OK", "valid"),
        ("unsigned", "unsigned"),
        ("signature INVALID", "invalid"),
        ("signed but not checked (verdict_common.signing not installed)", "unchecked"),
    ],
)
def test_outcome_and_provenance_cases(run_dir, monkeypatch, status, expected):
    import postmortem.sections as sections

    monkeypatch.setattr(sections, "signature_status", lambda doc: status)
    ctx = Ctx(load_run(run_dir))
    assert provenance(ctx) == expected
    assert _box(run_dir)["Outcome"] == "fixed"  # operational outcome never depends on it
    assert _box(run_dir)["Provenance"] == expected
    doc = generate(load_run(run_dir), now=NOW).doc
    assert doc["verdict"]["fields"]["provenance"] == expected
    assert doc["verdict"]["fields"]["outcome"] == "fixed"


def test_provenance_not_applicable_without_apply(run_dir):
    (run_dir / "apply.json").unlink()
    (run_dir / "verify.json").unlink()
    assert provenance(Ctx(load_run(run_dir))) == "not_applicable"
    assert _box(run_dir)["Outcome"] == "not applied"


def _ask_human(run_dir):
    pending = {"policy": "interactive", "required": True, "approved": None, "by": None, "at": None}
    _edit(
        run_dir,
        "verdict.json",
        decision="ask_human",
        fix=None,
        gate=None,
        verify=None,
        verify_evidence_id=None,
        approval=pending,
    )
    doc = json.loads((run_dir / "verdict.json").read_text())
    doc.pop("outcome", None)
    (run_dir / "verdict.json").write_text(json.dumps(doc))


def test_ask_human_two_causes_without_fix(run_dir):
    _ask_human(run_dir)
    for name in ("apply.json", "verify.json", "approval.json"):
        (run_dir / name).unlink()
    box = _box(run_dir)
    assert box["Decision"] == "asked a human (`ask_human`)"
    assert box["Outcome"] == "no fix"
    assert box["Time to healthy"] == "unknown"


def test_agent_claiming_fixed_without_evidence_is_flagged(run_dir):
    doc = json.loads((run_dir / "apply.json").read_text())
    doc["outcome"] = "apply_failed"
    (run_dir / "apply.json").write_text(json.dumps(doc))
    report = build_report(load_run(run_dir), now=NOW)
    assert any("reported `fixed`, but the evidence shows" in f.text for f in report.went_badly)


# --- derived numbers ------------------------------------------------------------------------


def test_derive_line_reused_on_rerun(run_dir):
    first = Ctx(load_run(run_dir)).derive_ev()
    second = Ctx(load_run(run_dir)).derive_ev()
    assert first == second
    assert sum(1 for x in _lines(run_dir) if x["component"] == "report.derive") == 1


def test_derive_tampered_values_not_reused(run_dir):
    first = Ctx(load_run(run_dir)).derive_ev()
    lines = _lines(run_dir)
    for x in lines:
        if x["evidence_id"] == first:
            x["extra"]["values"]["cause_count"]["value"] = 23
    _write_lines(run_dir, lines)
    assert Ctx(load_run(run_dir)).derive_ev() != first


def test_derive_values(run_dir):
    values = derive.compute(Ctx(load_run(run_dir)))
    assert values["time_to_healthy"]["value"] == 935
    assert values["time_to_healthy"]["display"] == "15 min 35 s"
    assert values["frontier"]["value"]["tokens_in"] == 8412
    assert values["verify_checks"]["value"] == {"passed": 4, "total": 4}
    assert values["cause_count"]["value"] == 2


# --- Skeptic ----------------------------------------------------------------------------------


def test_skeptic_refutations_listed(run_dir):
    lines = _lines(run_dir)
    base = next(x for x in lines if x["model"])
    structured = {
        **base,
        "component": "tier1.skeptic",
        "model": None,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0.0,
        "evidence_id": "ev-5c5c5c5c5c5c",
        "result_summary": "refuted 1 cause",
        "extra": {"refuted": [{"cause": "cpu_limit_too_low", "reason": "no throttling seen"}]},
    }
    plain = {**structured, "evidence_id": "ev-5d5d5d5d5d5d", "extra": {}}
    plain["result_summary"] = "bad_image_tag refuted: image pulled fine"
    _write_lines(run_dir, [*lines, structured, plain])
    report = build_report(load_run(run_dir), now=NOW)
    texts = [f.text for f in report.refuted]
    assert texts[0] == "Refuted by the Skeptic: `cpu_limit_too_low` (“no throttling seen”)."
    assert texts[1] == "Skeptic: “bad\\_image\\_tag refuted: image pulled fine”."


# --- safe rendering -----------------------------------------------------------------------------


def test_untrusted_text_escaped():
    text = safe("<script>x</script> a|b\nc [x](http://e.x) [ev-0a7e4c19d58f] `code` *em*")
    assert "<script>" not in text and "&lt;script&gt;" in text
    assert "\n" not in text
    assert "\\|" in text and "\\[x\\]" in text and "\\[ev-0a7e4c19d58f\\]" in text
    assert "\\`code\\`" in text and "\\*em\\*" in text


# --- pipeline -----------------------------------------------------------------------------------


def _writer(sentences):
    return lambda facts: [Fact(text, ids) for text, ids in sentences]


def test_model_summary_kept_when_valid(run_dir):
    bundle = load_run(run_dir)
    ok = [("The cart service ran out of memory.", ("ev-0a7e4c19d58f",))]
    result = generate(bundle, summary_writer=_writer(ok), now=NOW)
    assert result.doc["generated_by"] == "model_summary"
    assert result.doc["claim_check"] == {"passed": True, "failures": []}
    assert result.doc["summary"][0]["text"] == "The cart service ran out of memory."


def test_fallback_on_invented_number(run_dir):
    bundle = load_run(run_dir)
    bad = [("Errors peaked at 23% on the frontend.", ("ev-2b8e61f0c3a7",))]
    result = generate(bundle, summary_writer=_writer(bad), now=NOW)
    assert result.doc["generated_by"] == "code_fallback"
    assert result.doc["claim_check"]["passed"] is False
    (failure,) = result.doc["claim_check"]["failures"]
    assert failure["reason"] == "number 23% is not in the payload of ev-2b8e61f0c3a7"
    logged = [x for x in _lines(run_dir) if x["component"] == "report"]
    assert len(logged) == 1 and logged[0]["ok"] is False and logged[0]["tool"] == "claim_check"
    assert logged[0]["extra"]["event"] == "claim_check_failed"
    assert logged[0]["extra"]["sentence"].startswith("Errors peaked at 23%")
    assert "23%" not in result.markdown.split("## 3.")[0]


def test_fallback_hides_agent_claims(run_dir):
    bad = [("It broke at 99 ms.", ("ev-2b8e61f0c3a7",))]
    result = generate(load_run(run_dir), summary_writer=_writer(bad), now=NOW)
    assert "Agent finding:" not in result.markdown
    assert "Agent findings: 2 not shown because the claim check failed" in result.markdown


def test_summary_with_brackets_rejected(run_dir):
    forged = [("Fixed [ev-0a7e4c19d58f] fast.", ("ev-0a7e4c19d58f",))]
    result = generate(load_run(run_dir), summary_writer=_writer(forged), now=NOW)
    assert result.doc["generated_by"] == "code_fallback"
    assert "brackets" in result.doc["claim_check"]["failures"][0]["reason"]


def test_first_run_and_rerun_match(run_dir):
    first = generate(load_run(run_dir), now=NOW)
    count = len(_lines(run_dir))
    second = generate(load_run(run_dir), now=NOW)
    assert first.markdown == second.markdown
    assert first.doc == second.doc
    assert len(_lines(run_dir)) == count, "rerun added report.source/report.derive lines"
    assert first.doc["generated_by"] == "code"


def _both_fixtures(tmp_path):
    return [make_run_dir(tmp_path / "plain"), make_run_dir(tmp_path / "human", human=True)]


def test_every_number_in_a_code_report_is_cited(tmp_path):
    for folder in _both_fixtures(tmp_path):
        assert generate(load_run(folder), now=NOW).doc["claim_check"]["passed"] is True


def test_report_json_top_level_fields(run_dir):
    doc = generate(load_run(run_dir), now=NOW).doc
    assert TOP_LEVEL <= set(doc)
    assert doc["run_id"] == "run-8c41e07b2a9d"
    assert set(doc["verdict"]["fields"]) >= {"decision", "outcome", "tier", "provenance"}
    assert isinstance(doc["evidence_index"], dict)
    entry = next(iter(doc["evidence_index"].values()))
    assert set(entry) == {"component", "tool", "args_digest", "runlog", "line_no"}


def _validator():
    return Draft202012Validator(json.loads(SCHEMA.read_text()), format_checker=FormatChecker())


def test_report_json_validates_schema(tmp_path):
    for folder in _both_fixtures(tmp_path):
        doc = generate(load_run(folder), now=NOW).doc
        assert list(_validator().iter_errors(doc)) == []


def test_report_schema_rejects_missing_and_extra_fields(run_dir):
    doc = generate(load_run(run_dir), now=NOW).doc
    missing = {k: v for k, v in doc.items() if k != "claim_check"}
    extra = {**doc, "surprise": 1}
    assert list(_validator().iter_errors(missing))
    assert list(_validator().iter_errors(extra))


def test_evidence_index_relative_link_in_split_layout(run_dir):
    agent = run_dir.parent / "run-8c41e07b2a9d"
    agent.mkdir()
    for name in ("verdict.json", "evidence.json", "runlog.jsonl"):
        (run_dir / name).rename(agent / name)
    result = generate(load_run(agent), now=NOW)
    entry = next(iter(result.doc["evidence_index"].values()))
    assert entry["runlog"] == "../run-8c41e07b2a9d/runlog.jsonl"
    assert "(../run-8c41e07b2a9d/runlog.jsonl#L" in result.markdown


def test_link_for_points_at_report():
    assert link_for("inc-3f9a1c0b7e2d") == "runs/inc-3f9a1c0b7e2d/report.md"


def test_markdown_sections_in_order(run_dir):
    md = generate(load_run(run_dir), now=NOW).markdown
    heads = [x for x in md.splitlines() if x.startswith("## ")]
    assert heads == [
        "## 1. Verdict",
        "## 2. Summary",
        "## 3. Impact",
        "## 4. Timeline",
        "## 5. Root cause",
        "## 6. Resolution",
        "## 7. Follow-ups",
        "## 8. Evidence index",
    ]


# --- model route ----------------------------------------------------------------------------------


class FakeRun:
    def __init__(self, stdout: str):
        self.stdout, self.calls = stdout, []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=self.stdout, stderr="")


def test_claude_route_argv_env_and_is_error(run_dir, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-test-not-real")
    ok = {
        "is_error": False,
        "structured_output": {
            "sentences": [{"text": "It ran out of memory.", "evidence_ids": ["ev-0a7e4c19d58f"]}]
        },
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }
    runner = FakeRun(json.dumps(ok))
    bundle = load_run(run_dir)
    facts = model_writer(bundle, route="claude_code", runner=runner)(
        [Fact("x.", ("ev-0a7e4c19d58f",))]
    )
    assert facts == [Fact("It ran out of memory.", ("ev-0a7e4c19d58f",))]
    argv, kwargs = runner.calls[0]
    assert isinstance(argv, list) and kwargs.get("shell") is not True
    for flag in ("-p", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert "ANTHROPIC_API_KEY" not in kwargs["env"]
    assert kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-test-not-real"
    assert kwargs["input"] and kwargs["timeout"] == 120
    logged = [x for x in _lines(run_dir) if x["component"] == "report.write"]
    assert logged[-1]["ok"] is True and logged[-1]["tier"] == "platform"
    assert logged[-1]["tokens_in"] == 100

    failed = FakeRun(json.dumps({"is_error": True, "result": "Not logged in", "usage": {}}))
    assert model_writer(reload(bundle), route="claude_code", runner=failed)([]) == []
    assert _lines(run_dir)[-1]["ok"] is False


def test_claude_route_missing_binary_falls_back(run_dir):
    def missing(argv, **kwargs):
        raise FileNotFoundError("claude")

    assert model_writer(load_run(run_dir), route="claude_code", runner=missing)([]) == []


def test_ask_human_report_passes_its_own_claim_check(run_dir):
    # Regression (agent e2e): empty "What helped" printed an uncited placeholder.
    _ask_human(run_dir)
    for name in ("apply.json", "verify.json", "approval.json"):
        (run_dir / name).unlink()
    lines = [x for x in _lines(run_dir) if not x["component"].startswith(("gate", "verify"))]
    _write_lines(run_dir, lines)
    result = generate(load_run(run_dir), now=NOW)
    assert result.doc["claim_check"]["passed"] is True
    assert "What helped: unknown (nothing in the evidence stands out)." in result.markdown


def test_skeptic_rounds_as_s2_logs_them(run_dir):
    lines = _lines(run_dir)
    base = {**next(x for x in lines if x["model"]), "model": None, "tokens_in": 0}
    base.update(tokens_out=0, cost_usd=0.0, component="tier1.skeptic")
    empty = {**base, "evidence_id": "ev-5e5e5e5e5e5e", "extra": {"refuted": [], "accepted": True}}
    corrected = {
        **base,
        "evidence_id": "ev-5f5f5f5f5f5f",
        "result_summary": "answer changed to memory_limit_too_low",
        "extra": {"event": "self_correction", "refuted": []},
    }
    _write_lines(run_dir, [*lines, empty, corrected])
    texts = [f.text for f in build_report(load_run(run_dir), now=NOW).refuted]
    assert texts == [
        "The Skeptic changed the answer: “answer changed to memory\\_limit\\_too\\_low”."
    ]


# --- review findings (code-reviewer, 2026-12-01) --------------------------------------------


def _approval(run_dir, **changes):
    doc = json.loads((run_dir / "approval.json").read_text())
    doc.update(changes)
    (run_dir / "approval.json").write_text(json.dumps(doc))


def test_names_with_periods_do_not_split_sentences(run_dir):
    _approval(run_dir, by="J. Smith")
    doc = json.loads((run_dir / "verdict.json").read_text())
    doc["approval"]["by"] = "J. Smith"
    doc["gate"]["reasons"] = ["Patch touches a Secret. Refused by policy."]
    (run_dir / "verdict.json").write_text(json.dumps(doc))
    result = generate(load_run(run_dir), now=NOW)
    assert result.doc["claim_check"]["passed"] is True
    assert "`J. Smith`" in result.markdown


@pytest.mark.parametrize(
    ("summary", "tool"),
    [("deploy finished 14:05, pod OOMKilled", "get_events"), ("found OOMKilled", "top_5_errors")],
)
def test_clock_times_and_digits_in_tool_names_do_not_crash(run_dir, summary, tool):
    lines = _lines(run_dir)
    extra = {**lines[3], "evidence_id": "ev-aaaaaaaaaaaa", "tool": tool, "result_summary": summary}
    _write_lines(run_dir, [*lines, extra])
    assert generate(load_run(run_dir), now=NOW).doc["claim_check"]["passed"] is True


def test_unknown_agent_ids_are_dropped_not_fatal(run_dir):
    doc = json.loads((run_dir / "verdict.json").read_text())
    doc["route"] = {"tier": "1", "rule": "memory", "evidence_ids": ["ev-ffffffffffff"]}
    (run_dir / "verdict.json").write_text(json.dumps(doc))
    result = generate(load_run(run_dir), now=NOW)
    assert result.doc["claim_check"]["passed"] is True
    assert "ev-ffffffffffff" not in result.markdown


def test_injected_markup_in_target_route_and_revert_flag_is_inert(run_dir):
    doc = json.loads((run_dir / "verdict.json").read_text())
    doc["route"] = {"tier": "<img src=x onerror=alert(1)>", "rule": "x"}
    (run_dir / "verdict.json").write_text(json.dumps(doc))
    apply = json.loads((run_dir / "apply.json").read_text())
    apply.update(reverted=True, back_to_prefix_state="[ev-0a7e4c19d58f] <b>")
    (run_dir / "apply.json").write_text(json.dumps(apply))
    md = generate(load_run(run_dir), now=NOW).markdown
    assert "<img" not in md and "<b>" not in md
    assert "back to the pre-fix state: “\\[ev-0a7e4c19d58f\\] &lt;b&gt;”" in md

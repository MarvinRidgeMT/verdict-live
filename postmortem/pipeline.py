"""Build, check, and fall back: the one way a report gets made (S4 claim-check rules).

1. Build the report (a model may have written the summary) and render it.
2. Re-read the run log (the build appended report.source / report.derive lines) and run the
   claim check over sections 1-6 against this run's ids and their payloads.
3. On any failure: log one `report` run-log line per failed sentence (tool `claim_check`,
   `extra.event = "claim_check_failed"`), rebuild from code only (template summary, agent
   findings withheld), check again, and mark it `generated_by: code_fallback`. A code-only
   report that fails the check is a bug: ReportBug, nothing written.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any

from postmortem.build import SummaryWriter, build_report
from postmortem.claimcheck import Failure, check
from postmortem.load import RunBundle, reload
from postmortem.model import Report
from postmortem.payloads import claim_payloads
from postmortem.render import to_json, to_markdown
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest, utc_now_iso

MAX_LOGGED_SENTENCE = 500


class ReportBug(RuntimeError):
    """The code-only report failed the claim check: a bug in this package, not in the run."""

    def __init__(self, failures: list[Failure]):
        self.failures = failures
        listed = "\n".join(f"  section {f.section}: {f.reason}: {f.sentence!r}" for f in failures)
        super().__init__(f"code-only report failed the claim check:\n{listed}")


@dataclass(frozen=True)
class Generated:
    report: Report
    markdown: str
    doc: dict[str, Any]


def _failures(report: Report, markdown: str, bundle: RunBundle) -> list[Failure]:
    snapshot = reload(bundle)
    known = {x["evidence_id"] for x in snapshot.runlog}
    rejected = [Failure(2, sentence, reason) for sentence, reason in report.summary_problems]
    return rejected + check(markdown, known, claim_payloads(snapshot))


def _log_failure(bundle: RunBundle, failure: Failure) -> None:
    t0 = time.perf_counter()
    sentence = failure.sentence[:MAX_LOGGED_SENTENCE]
    append_runlog(
        bundle.runlog_path,
        run_id=bundle.run_id,
        incident_id=bundle.incident_id,
        component="report",
        tier="platform",
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        tool="claim_check",
        args_digest=args_digest({"sentence": sentence}),
        ok=False,
        result_summary=f"claim_check_failed: {failure.reason}"[:300],
        evidence_id=new_id("ev"),
        extra={
            "event": "claim_check_failed",
            "section": failure.section,
            "sentence": sentence,
            "reason": failure.reason,
        },
    )


def generate(
    bundle: RunBundle, *, summary_writer: SummaryWriter | None = None, now: str | None = None
) -> Generated:
    now = now or utc_now_iso()
    report = build_report(bundle, now=now, summary_writer=summary_writer)
    markdown = to_markdown(report)
    failures = _failures(report, markdown, bundle)
    if not failures:
        by = "model_summary" if report.summary_by_model else "code"
        return Generated(report, markdown, to_json(report, {"passed": True, "failures": []}, by))
    for failure in failures:
        _log_failure(bundle, failure)
    report = build_report(reload(bundle), now=now, code_only=True)
    markdown = to_markdown(report)
    again = _failures(report, markdown, bundle)
    if again:
        raise ReportBug(again)
    claim_check = {"passed": False, "failures": [asdict(f) for f in failures]}
    return Generated(report, markdown, to_json(report, claim_check, "code_fallback"))

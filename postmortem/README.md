# postmortem/: the incident report (S4, extends ADD-08)

One report per incident: a blameless postmortem with a merged timeline, where every sentence points at the run-log line it comes from. It replaces both the "cited report" and the ADD-08 postmortem.

```bash
make report RUN=<run_id>                 # runs/<incident_id>/report.md + report.json
make report RUN=<run_id> NO_LLM=1        # template summary, no model call (eval, CI)
make report RUN=<run_id> NO_MEMORY=1     # skip the incident-memory hand-off
uv run python -m postmortem --run runs/<run_id> --route api   # model summary via the API key route
```

The agent writes the report itself when it finishes (`agent/report/__init__.py`), with the template summary; `make report` rebuilds it with the model-written summary.

Exit codes: `0` written (also when the claim check failed and the code-only fallback was written; a warning says so) · `2` bad or missing input · `3` internal error (a bug).

## Sections

1. **Verdict**: decision, outcome, tier, route, cause set with coverage, frontier tokens and list-price cost, time to healthy, verify result, provenance (signatures).
2. **Summary**: 2–3 sentences, written by a model from the report's own facts (`claude -p`), or a template.
3. **Impact**: services, symptom, start and end, duration, peak error rate and p95 latency.
4. **Timeline**: alerts, human messages and voice notes (ADD-01, with confirmed / contradicted / unverifiable), agent steps, gate decisions, approval, verify and undo, in UTC order. Each row has an evidence id.
5. **Root cause**: the cause set and why, the human decision when there was more than one cause, the agent's cited findings, and what the Skeptic refuted.
6. **Resolution**: gate, approval, apply-and-check, verify, signatures, durable and scope checks, the diff, then what helped and what didn't.
7. **Follow-ups**: rule-based suggestions, marked `Suggestion:`.
8. **Evidence index**: every cited id → component, tool, args digest, run-log line.

## The claim check

Sections 1–6 are checked before anything is written (`claimcheck.py`):

- Every sentence (every table row) cites at least one id, in brackets `[ev-…]` (a row: in its last cell). An id inside quoted text doesn't count.
- Every cited id is a line in this run's `runlog.jsonl`: the right incident and the right run id.
- Every number, time and date in the sentence appears in what a cited id vouches for (`payloads.py`), allowing for rounding (`18.4%` matches 0.18412). A run-log line vouches for its summary, `extra` and time, never for its token counts or cost.
- `<Label>: unknown.` claims nothing and needs no id.

Numbers the report computes (durations, token sums, counts) are logged in one `report.derive` line (`derive.py`), so sentences can cite them too. Facts read straight from a file (alerts in `incident.json`, outcomes in `apply.json`) cite a `report.source` line holding the file's sha256.

If the check fails, each failed sentence is logged (`component: report`, `tool: claim_check`, `extra.event: claim_check_failed`), the report is rebuilt from code only (template summary, the agent's free-text findings withheld) and marked `generated_by: code_fallback`.

## What it reads

The run folder `runs/<run_id>/` (verdict.json, evidence.json, runlog.jsonl), then the incident folder `runs/<incident_id>/` (incident.json, apply.json, verify.json, approval.json, human_evidence.json). Verdict contract 1.0 (0.1 runs still render). Every file must resolve under `runs/` and outside `results/`, `faults/ground_truth/`, `faults/heldout/` and `faults/.runs/`. The Skeptic's refutations come from `tier1.skeptic` run-log lines (`extra.refuted`); routing from `verdict.route`.

## Incident memory and the approval page

- Memory: `report.json` goes to `evidence.memory:add_incident` (Abhinav's API, the only function this package imports; it upserts by `incident_id`). If it is missing or fails, or the run is outside the runs dir (`VERDICT_RUNS_DIR`, default `runs/`), or `VERDICT_MEMORY=off` (set for every test session), the report waits in `<runs root>/memory_pending.jsonl`, one entry per incident; load the queue with `make evidence-memory-load`.
- Approval page: link `postmortem.link_for(incident_id)` → `runs/<incident_id>/report.md`. The page isn't on any branch yet (request in `docs/platform/requests.md`).

## Golden tests

`tests/fixtures/golden/<case>/run/` + `expected.md`: `tier0-fix`, `tier1-fix`, `two-fault-ask-human`, `human-input`. They are synthetic, contract-shaped runs until S1–S3 record real train runs. Regenerate with `REPORT_REGEN=1 uv run pytest postmortem/tests/test_golden.py` and review the diff.

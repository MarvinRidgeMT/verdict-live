# postmortem/ (ADD-08, owner Sid)

Turns one incident folder into a blameless postmortem with a merged timeline.

```bash
make postmortem RUN_DIR=runs/<incident_id>             # writes postmortem.md + postmortem.json
make postmortem RUN_DIR=runs/<incident_id> NO_MEMORY=1 # skip the incident-memory write
uv run python -m postmortem --run-dir runs/<incident_id> --llm-summary  # model-written summary
```

Exit codes: `0` written · `1` citation check failed (no postmortem files written) · `2` bad or missing input · `3` internal error.

## What it reads

| File | Needed | Used for |
|---|---|---|
| `incident.json` | yes | alerts (timeline, start, symptom, services) |
| `verdict.json` | yes | cause set, coverage, decision, fix diff, the agent's cited claims |
| `runlog.jsonl` | yes | agent tool calls, gate refusals, approvals, verify rows, tokens and cost, evidence index |
| `evidence.json` | no | spanmetrics peaks: facts `metric.error_rate` (`value.peak`, a ratio) and `metric.latency_p95` (`value.peak_ms`) |
| `apply.json`, `verify.json` | no | outcome, failed checks, revert, signatures (ADD-06), `durable` / `scope` results (ADD-02) |
| `human_evidence.json` | no | ADD-01: human messages and voice-note segments with confirmed / contradicted / unverifiable |
| `approval.json` | no | the human decision: `{incident_id, approved, by, at, choice?, evidence_id?}` |

Anything it can't find prints as `unknown`; it never fills in a time or number. It refuses to read from `faults/ground_truth/`, `faults/heldout/`, `faults/.runs/` and `results/`.

## How citations work

Every sentence in sections 1 to 5 ends with the evidence ids it rests on, and each id must be a line in `runlog.jsonl`. Facts that come straight from a file with no id of its own (alerts in `incident.json`, outcomes in `apply.json`) get one: reading the file writes a `postmortem.source` run-log line holding the file's sha256, reused on reruns. `postmortem/citations.py` checks the rendered Markdown before anything is written. A sentence passes uncited only if it says `<Label>: unknown.`; ids inside quoted text don't count.

The summary comes from a template. With `--llm-summary` (or `VERDICT_POSTMORTEM_LLM=1`), a model (`claude-opus-5-5`, effort low) writes it from the section 2–5 facts as structured output. Its text is kept only if every sentence cites ids from those facts and passes the same check; otherwise the template stays. The call is logged as `postmortem.write` with tokens and cost.

## Incident memory and the approval page

- Memory: `postmortem.json` goes to `$VERDICT_MEMORY_API` (`module:function`, default `sie.memory:add_incident`). Until that exists it waits in `runs/memory_pending.jsonl`, one entry per incident. The setting names code to import, so set it only from the operator's environment.
- Approval page: link `postmortem.link_for(incident_id)` → `runs/<incident_id>/postmortem.md`.

Golden tests: `postmortem/tests/fixtures/golden/<case>/run/` + `expected.md`; regenerate with `POSTMORTEM_REGEN=1 uv run pytest postmortem/tests/test_golden.py` and review the diff.

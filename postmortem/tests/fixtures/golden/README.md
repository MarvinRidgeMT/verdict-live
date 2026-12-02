# Golden cases (synthetic)

| Case | Story | Human input |
|---|---|---|
| `tier1-fix` | Tier 1 (no playbook), two causes, Skeptic refutes one, a person approves, verify passes | none |
| `tier0-fix` | Tier 0 playbook, one cause, auto-approved by policy, zero frontier tokens, verify passes | none |
| `two-fault-ask-human` | two faults at once (two targets), the agent asks a person, nothing applied | none |
| `human-input` | as `tier1-fix`, plus ADD-01 human messages (confirmed / contradicted) | **synthetic** `human_evidence.json` |
| `live-oom-reverted` | **recorded** live train run on kind-verdict, 2026-12-01 (`make e2e EVIDENCE=mock AGENT=mock`, from #20): real incident, alerts, verify (failed) and revert; mock evidence and mock Tier 0 agent; live two-folder layout. Expected **code_fallback** (see `expect_fallback.txt`) | none |
| `live-oom-reverted-human` | same recording | **synthetic** `human_evidence.json` laid over it |

The first four are **not** recordings: they are contract-shaped runs built from `contracts/examples/`
(verdict and evidence contract 1.0) until S1–S3 record real train runs. Replace them with
recorded train incidents (`runs/<run_id>/` plus the incident folder's files, flattened into
`<case>/run/` after one `make report`, so its `report.source` / `report.derive` lines exist),
and regenerate `expected.md` with `REPORT_REGEN=1`. Train faults only.

The `live-*` cases keep the live layout (`run/run-<id>/` agent files, `run/inc-<id>/` incident
files); their `verdict.json` was migrated from contract 0.1 to 1.0 (same decision, no gate: the
mock agent had none). Lines from other runs in the run log (incident builder, a later verify)
are kept but not citable.

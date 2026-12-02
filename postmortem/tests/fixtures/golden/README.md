# Golden cases

| Case | Source | Human input |
|---|---|---|
| `live-oom-reverted` | **recorded** live train run on `kind-verdict`, 2026-12-01 (`make e2e EVIDENCE=mock AGENT=mock`, default train variant): real incident, alerts, verify and revert; mock evidence and mock Tier 0 agent | none |
| `live-oom-reverted-human` | same recording | **synthetic** `human_evidence.json` (draft ADD-01 shape) laid over it |
| `contract-example` | `contracts/examples/` plus run-log lines for every cited id (Tier 1, gate refusal, verified fix) | none |
| `contract-example-human` | same + `fixtures/human/` | **synthetic** |

The live folder is assembled: the pipeline wrote `verdict.json`, `evidence.json` and part of
the run log to `runs/<run_id>/`, and `incident.json`, `apply.json`, `verify.json` and the rest
to `runs/<incident_id>/`. The two run logs were merged in timestamp order. No fault id appears
in either folder (checked). `verify.json` is trimmed to the fields `contracts/verify.schema.json`
allows (`history`, `reason`, `targets`, `timeout_s`, `window_s` removed; the postmortem doesn't read
them and CI's contract check rejects them; see the request in `docs/platform/requests.md`). Replace the synthetic human input with ADD-01 recordings when they
exist, and regenerate `expected.md` with `POSTMORTEM_REGEN=1`. Train faults only.

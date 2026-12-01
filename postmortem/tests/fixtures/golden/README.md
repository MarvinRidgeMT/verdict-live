# Golden cases

| Case | Source | Human input |
|---|---|---|
| `contract-example` | `contracts/examples/` (one incident id), plus run-log lines for every cited id | none |
| `contract-example-human` | same + `fixtures/human/` | **synthetic** `human_evidence.json` in the draft ADD-01 shape |

These are **not** recordings. Add recorded train incidents here as `<case>/run/` (a copy of
`runs/<incident_id>/` after one `python -m postmortem` run, so its `postmortem.source` lines
exist) and generate `expected.md` with `POSTMORTEM_REGEN=1`. Train faults only.

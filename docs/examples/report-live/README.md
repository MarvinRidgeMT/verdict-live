# Sample report from a real agent run (2026-12-01)

`report.md` / `report.json` were written by the S0 agent (`python -m agent`, PR #30) through its
report seam, then rebuilt with `make report RUN=run-1aba22b1e36f`, on the **recorded train incident**
`docs/examples/oom-train/` (an OOM in cartservice captured from the live kind-verdict cluster).

How it was made, offline:

1. `runs/inc-3f9a1c0b7e2d/` ← `docs/examples/oom-train/incident.json` + `logs/`
2. `python -m integration.mocks.evidence --incident … --run-dir runs/run-1aba22b1e36f --logs files` (mock
   evidence: Abhinav's extractor isn't merged, so there are no spanmetrics peaks → "unknown")
3. `python -m agent --incident … --run-dir runs/run-1aba22b1e36f --approval-policy auto-approve-if-gate-passes`
4. `make report RUN=run-1aba22b1e36f` (the model summary needs `claude -p` signed in; here it wasn't, so the
   template summary stands and the failed call is logged as `report.write`)

Why it's not a fresh live injection: the fault injector (P2, `anish/faults`) isn't merged into
this branch. What the run shows: S1's router is still a stub (every incident goes to Tier 1), and
Tier 1 stopped at sign-in, so the agent asked a human with no cause set. Every sentence still
passed the claim check (`report.json` → `claim_check.passed: true`).

`verdict.json` and `runlog.jsonl` are the run's own files. The links in report.md's evidence index
point at `../run-1aba22b1e36f/runlog.jsonl`, the layout under `runs/`. Checked: no fault-variant string
appears in any file here.

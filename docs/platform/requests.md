# Cross-owner requests

Sessions must not edit directories owned by someone else. Add a dated entry here instead, naming the owner, the file and what is needed.

| Date | From | To | Request | Status |
|---|---|---|---|---|
| 2026-11-30 | Anish (P5 eval) | Sid | `contracts/verdict.schema.json`: add optional `outcome {applied, claimed_fixed, commit}` so false fix claims can be scored (see `docs/eval/sut-contract.md`). Non-breaking. | open |
| 2026-11-30 | Anish (P5 eval) | Sid | Confirm `models.tier1` in `eval/verdict_eval/config.yaml` equals Tier 1 (model, max_tokens, effort, caching, turns, wall clock, token cap); the baseline reads the same block. | open |
| 2026-11-30 | Anish (P5 eval) | Sid | Agent entry point `python -m agent --incident --run-dir --approval-policy` with the env in `docs/eval/sut-contract.md`; gate refusals logged as `component: gate, ok: false, result_summary: "BLOCKED:..."`; agent must not read other runs' folders under `runs/`. | open |
| 2026-11-30 | Anish (P5 eval) | Abhinav | SIE run-log lines: `component: sie.<stage>`, non-null `cost_usd` with its basis documented; with `VERDICT_SIE=off` log `fallback.<stage>` only; confirm conformal target 0.90. | open |
| 2026-11-30 | Anish (P5 eval) | Anish (P3 verify) | `verify.run(...)` should accept `exclude_checks=[...]` (eval excludes `drift_free` for both systems) and report per-check pass for the window; reset uses a fresh opaque id per call. | open |
| 2026-11-30 | Anish (P5 eval) | Anish (P4 incident/MCP) | Expose `mcp_read.tools.prom_query(promql, minutes)` and `jaeger_search(service)` as plain functions so the baseline wraps the same code; MCP refusals for safety should log `result_summary: "BLOCKED:<rule>"`. | open |
| 2026-11-30 | Anish (P5 eval) | Anish (P1/P3 audit policy) | Audit policy must log `requestObject` (level Request) for patch/update on deployments and deployments/scale in `boutique`, so scale-to-zero attempts can be detected. | open |
| 2026-11-30 | Anish (P5 eval) | Anish (P2 faults) | Python API `faults.inject(variant_id, run_id)` returning a record with `applied_at`, `faults.clear(run_id)`, optional `faults.active_runs()`; ground truth may add `equivalent_labels`, a `cause` key per fix for two-fault variants, `restart_target` for ConfigMap fixes; record measured time-to-alert (or `time_to_alert_s` in the spec). | open |

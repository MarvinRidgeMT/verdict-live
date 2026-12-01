# Handoff: anish/incident (P4), updated 2026-12-01

Plan: `docs/plans/anish-incident.md`. Spec: `docs/specs/P4-incident-and-mcp-read.md`.
Reference for the team: `docs/platform/incident-and-mcp-read.md`.

## State
- Built and merged with `origin/main` (P0 setup, test layout, lock fixes). `make test`: 289
  passed, 3 live skipped. `make lint` clean.
- Independent review: all Important and Minor findings fixed and re-verified. The Codex review
  did not run (Codex usage limit); re-run `/codex-review:code` when it resets.
- Live checks done against kind-verdict (read-only, except one synthetic Alertmanager alert under
  `scripts/with-cluster-lock`):
  - Alertmanager reaches the receiver on 127.0.0.1:9095 (Docker Desktop).
  - Incident built 39 s after the alert (30 s group_wait + 5 s settle); resolved notification
    recorded.
  - Valid against the contract; leak scan clean; 140 ms build (no reader kubeconfig yet).
  - Jaeger v3, Prometheus spanmetrics and the can-i self-check (refuses admin) confirmed live.

## Blocked / next
1. **P3 reader kubeconfig** (`.secrets/reader.kubeconfig`): needed for pods/events in incidents
   and for verdict-read to start at all.
2. **P2 faults** merged into this branch: then run
   `RUN_LIVE=1 uv run pytest -m live incident/tests` (OOM round trip, every MCP tool, leak scan),
   record the example incident.json and the median build latency, and run the leak scan for one
   variant per available family.
3. Point the P1 webhook at this receiver (it already uses :9095) and stop the echo receiver.

## Open questions for Anish
- Leak vocabulary exempts P2's family name `latency` (also a symptom word in P1's alert text).
- Commit messages are withheld when a manifests commit also touches files outside `platform/`
  (conservative: docs/ may name families). Narrow it to denied paths only if that's too noisy.
- P0's `verdict_common/tests/test_cluster_lock.py::test_child_keeps_lock_if_wrapper_is_killed`
  failed intermittently here; not touched by this branch.

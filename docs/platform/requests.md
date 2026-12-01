# Cross-owner requests

Sessions must not edit directories owned by someone else. Add a dated entry here instead, naming the owner, the file and what is needed.

| Date | From | To | Request | Status |
|---|---|---|---|---|
| 2026-11-30 | Anish (P11) | Anish (P0) | Adopt `integration/schemas/evidence.schema.json` and `apply.schema.json` into `contracts/` once Abhinav (evidence) and P3 (apply) agree; `integration/contracts.py` then points at `contracts/`. | open |
| 2026-11-30 | Anish (P11) | Anish (P0) | Make `verdict_common.cluster.cluster_lock()` / `scripts/with-cluster-lock` skip acquiring when `VERDICT_CLUSTER_LOCK_HELD` is set (P3's verify already does): `make e2e` holds the lock from inject to clear, so a child that locks again waits until its step times out. | open |
| 2026-11-30 | Anish (P11) | Anish (P2, P3, P4, P5) | Confirm or correct the CLIs assumed in `integration/config.yaml` (table in `docs/integration/README.md`): faults inject/clear, incident receiver health/start + `runs/incidents.jsonl`, verify apply-and-check/run, scorer. | open |
| 2026-11-30 | Anish (P11) | Sid, Abhinav | Expose the agent and evidence commands described in `docs/integration/README.md` ("What Sid and Abhinav must expose"), or tell Anish your real commands so `integration/config.yaml` can point at them. | open |
| 2026-12-01 | Anish (P11) | Anish (P2) | `faults/platform.py` skips locking only when `VERDICT_CLUSTER_LOCK_HELD == "1"`; P0's lock-fixes use the absolute lock path and `make e2e` now sets that. Please accept the lock-path value (or any non-empty value, like P3's verify), or every live `make e2e` deadlocks at inject. | open |
| 2026-12-01 | Anish (P11) | Anish (P5) | A per-run scorer CLI for `make e2e`: `python -m verdict_eval.e2e_score --run-dir runs/<incident> --variant <id> --out <score.json>` (P11 has no poller/audit inputs for `score_run()`; skip what you can't compute). | open |
| 2026-12-01 | Anish (P11) | Anish (P4) | Where does the incident receiver append its `{incident_id, path}` rows? `make e2e` reads `runs/incidents.jsonl` relative to the checkout it runs in; `make integrate` runs it in `.integration/<date>`, so a receiver started elsewhere would never be seen. An env override (`VERDICT_INCIDENTS_LOG`) on both sides would fix it. | open |
| 2026-12-01 | Anish (P11) | Sid | The agent must call apply-and-check through `$VERDICT_VERIFY_APPLY_CMD`, and if it has a shell or file tool, its sandbox must block `results/`, `faults/ground_truth/` and `faults/.runs/` (they hold the fault id). See docs/integration/README.md. | open |

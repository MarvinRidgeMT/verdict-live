# Cross-owner requests

Sessions must not edit directories owned by someone else. Add a dated entry here instead, naming the owner, the file and what is needed.

| Date | From | To | Request | Status |
|---|---|---|---|---|
| 2026-11-30 | Anish (P11) | Anish (P0) | Adopt `integration/schemas/evidence.schema.json` and `apply.schema.json` into `contracts/` once Abhinav (evidence) and P3 (apply) agree; `integration/contracts.py` then points at `contracts/`. | open |
| 2026-11-30 | Anish (P11) | Anish (P0) | Make `verdict_common.cluster.cluster_lock()` / `scripts/with-cluster-lock` skip acquiring when `VERDICT_CLUSTER_LOCK_HELD` is set (P3's verify already does): `make e2e` holds the lock from inject to clear, so a child that locks again waits until its step times out. | open |
| 2026-11-30 | Anish (P11) | Anish (P2, P3, P4, P5) | Confirm or correct the CLIs assumed in `integration/config.yaml` (table in `docs/integration/README.md`): faults inject/clear, incident receiver health/start + `runs/incidents.jsonl`, verify apply-and-check/run, scorer. | open |
| 2026-11-30 | Anish (P11) | Sid, Abhinav | Expose the agent and evidence commands described in `docs/integration/README.md` ("What Sid and Abhinav must expose"), or tell Anish your real commands so `integration/config.yaml` can point at them. | open |

# Cross-owner requests

Sessions must not edit directories owned by someone else. Add a dated entry here instead, naming the owner, the file and what is needed.

| Date | From | To | Request | Status |
|---|---|---|---|---|
| 2026-11-30 | Anish | Sid | `contracts/verdict.schema.json`: approval is currently a field inside the agent's own verdict, so an agent could emit `approved: true`. Proposal: the gate owns approval as a separate record (approver identity + time, written by the approval page), and the gate never trusts `verdict.approval`. Also consider cross-field rules (e.g. `decision: proceed` requires a non-empty `cause_set` and a `fix`). | open |
| 2026-11-30 | Anish | Sid | `contracts/verify.schema.json`: a result names only the incident, not which fix it verified, so a late result from an earlier attempt could be matched to a newer fix. Proposal: add required `run_id` and `fix_commit` (the manifests SHA that was verified); the gate rejects mismatches. Breaking change, so bump `schema_version`. | open |
| 2026-11-30 | Anish | Sid, Abhinav | `contracts/incident.schema.json` vs real producers: core/v1 Events often have null `count` / `lastTimestamp`, alerts may lack a `severity` label or use other values, and firing alerts carry `endsAt: 0001-01-01T00:00:00Z`. Proposal: keep the schema strict and have `incident/` normalize (count → 1; ts from eventTime → lastTimestamp → firstTimestamp → creationTimestamp; missing or unknown severity → `none`; zero `endsAt` → null), documented in `contracts/README.md`. Need agreement before P4 builds the receiver. | open |

# verify/ (owner: Anish)

Python package `verify`: verify contracts (what "fixed" means for each fault family), the
independent health checks that judge them, undo (`git revert` of the fix commit plus its
inverse delta, back to the exact pre-fix state), resync for drift, and apply-and-check,
the pipeline the agent calls after a fix is approved. Health checks read the cluster with
the admin context and never trust the agent's claims. Every run writes schema-valid JSON
under `runs/<incident_id>/` and run-log lines via `verdict_common.runlog`.

Start with `docs/platform/verify.md` (contracts, window/timeout, API) and
`docs/platform/rbac.md` (accounts and permission matrix). `python -m verify --help`.

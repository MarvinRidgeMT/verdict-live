# Runbook: misconfigured probe (playbook `probe_restore`)
**Signal:** repeated `Unhealthy` probe failures, with no OOM, missing-env or image-pull signal on the workload.
**Fix:** restore the container's liveness, readiness and startup probes from the parent of the newest window commit that changed them, only if that commit changed nothing else. Drift is re-synced.
**Step down when:** no window commit changed the probes, or the commit touched other fields.
**Verify:** contract `bad_probe`.

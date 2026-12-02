# Runbook: container OOMKilled (playbook `oom_raise_limit`)
**Signal:** `lastState.terminated.reason == OOMKilled`, restarts rising (≥ 2 in 10 min), OOMKilled seen in the window.
**Fix:** raise `resources.limits.memory` to `min(1Gi, max(2 × current, 1.5 × peak working set, request, prev_good))`, rounded up to whole Mi. The request is never lowered.
- `prev_good`: the limit before the window commit that lowered it, when there is one.
- **Why the two floors beyond the spec's formula:** a limit below the request is invalid, and a commit that just cut the limit tells us the old value worked.
- The OOM-killed pod is rarely scraped, so the peak comes from any pod of the Deployment over 30 min, including the old ReplicaSet's.
**Step down to Tier 1 when:** Prometheus is unreachable; restarts or OOMKilled can't be confirmed; the current limit is already at the 1Gi ceiling; the limit was changed out of band *during* the incident.
**Verify:** contract `oom`.

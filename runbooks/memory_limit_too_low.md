---
cause: memory_limit_too_low
---
# Container OOMKilled: memory limit below working set

## Symptoms
- Pod restarts with last state `terminated`, reason `OOMKilled`, exit code 137.
- `KubePodCrashLooping` or restart alerts on one service; callers see `Unavailable` / connection reset while it restarts.
- Memory usage climbs to the limit just before each kill.

## Checks
1. Read the container's `last_state.terminated.reason` and `resources.limits.memory`.
2. Compare the limit with the working set before the kill (container_memory_working_set_bytes).
3. Check recent manifest commits that changed `resources` for this Deployment.

## Fix
Raise `resources.limits.memory` on the Deployment (and the request if it is above the new limit) to at least 1.5x the observed working set, in Git. Do not delete pods.

## References
- https://kubernetes.io/docs/tasks/configure-pod-container/assign-memory-resource/
- https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/

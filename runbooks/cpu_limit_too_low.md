---
cause: cpu_limit_too_low
---
# CPU throttling from a CPU limit that is too low

## Symptoms
- Latency rises on one service with no errors; p99 grows under normal load.
- container_cpu_cfs_throttled_periods_total rises; CPU usage sits flat at the limit.
- No restarts and no OOMKilled.

## Checks
1. Read `resources.limits.cpu` for the slow service.
2. Compare throttled periods with total periods over the window.
3. Check recent commits that lowered the CPU limit.

## Fix
Raise `resources.limits.cpu` on the Deployment in Git to a value above observed peak usage.

## References
- https://kubernetes.io/docs/tasks/configure-pod-container/assign-cpu-resource/
- https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/

---
cause: rollout_strategy_blocks
---
# Rollout setting stops new pods from rolling out

## Symptoms
- A changed Deployment never gets new pods; `spec.paused` true or maxUnavailable/maxSurge both zero.
- No pod-level errors; the Deployment's observed generation lags or progress condition stalls.

## Checks
1. Read `spec.paused` and `spec.strategy` of the Deployment.
2. Check recent commits to the strategy fields.

## Fix
Restore the rollout strategy (unpause, sane maxSurge/maxUnavailable) in Git.

## References
- https://kubernetes.io/docs/concepts/workloads/controllers/deployment/

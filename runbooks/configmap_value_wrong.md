---
cause: configmap_value_wrong
---
# Wrong ConfigMap value consumed by a workload

## Symptoms
- Errors start after pods restart, not when the ConfigMap changed.
- Logs show bad config values (parse errors, wrong host, wrong flag).
- A recent commit edited a ConfigMap the Deployment mounts or reads via envFrom.

## Checks
1. Find which ConfigMaps the Deployment consumes.
2. Diff the ConfigMap against the last healthy commit.

## Fix
Correct the ConfigMap value in Git, then let the consuming Deployment roll (restart annotation).

## References
- https://kubernetes.io/docs/concepts/configuration/configmap/

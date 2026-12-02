---
cause: unschedulable_resources
---
# Pods Pending: requests no node can satisfy

## Symptoms
- New pods stay `Pending`; condition PodScheduled False, reason `Unschedulable`.
- Events `FailedScheduling` with `Insufficient memory` or `Insufficient cpu`.

## Checks
1. Read the pod's resource requests and the FailedScheduling message.
2. Compare with node allocatable capacity.
3. Check recent commits that raised requests.

## Fix
Reduce `resources.requests` on the Deployment in Git to fit the node.

## References
- https://kubernetes.io/docs/concepts/scheduling-eviction/kube-scheduler/
- https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/

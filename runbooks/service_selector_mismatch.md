---
cause: service_selector_mismatch
---
# Service selector matches no pods

## Symptoms
- Callers get `connection refused` / `no healthy upstream` for one Service while its pods are Running and Ready.
- The Service has zero endpoints.

## Checks
1. Compare the Service's `spec.selector` with the pod labels.
2. Check recent commits to the Service.

## Fix
Correct the Service selector in Git.

## References
- https://kubernetes.io/docs/concepts/services-networking/service/
- https://kubernetes.io/docs/tasks/debug/debug-application/debug-service/

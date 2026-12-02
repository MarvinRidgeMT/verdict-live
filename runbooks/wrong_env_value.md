---
cause: wrong_env_value
---
# Environment variable present but wrong (address, port, format)

## Symptoms
- Callers or the service itself log `connection refused`, `no such host` or parse errors naming a host:port.
- The service may run but its requests to a dependency fail; the dependency itself is healthy.
- A recent commit edited an `*_ADDR` or similar value.

## Checks
1. Find the host:port in the error lines and compare with the dependency's Service name and port.
2. Diff the Deployment's `env` values against the last healthy commit.

## Fix
Correct the `env` value on the Deployment in Git.

## References
- https://kubernetes.io/docs/tasks/inject-data-application/define-environment-variable-container/
- https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/

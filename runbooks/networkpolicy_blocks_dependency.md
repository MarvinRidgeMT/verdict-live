---
cause: networkpolicy_blocks_dependency
---
# NetworkPolicy drops traffic to a dependency

## Symptoms
- Callers log timeouts or `connection refused`/`deadline exceeded` to one dependency; that dependency is Running and Ready.
- Errors start right after a NetworkPolicy change; the dependency's own logs are quiet (it sees no traffic).

## Checks
1. List NetworkPolicies selecting the dependency's pods and their ingress rules.
2. Check recent commits that touched NetworkPolicies.

## Fix
Correct the NetworkPolicy so the callers' pods may reach the dependency's port, in Git.

## References
- https://kubernetes.io/docs/concepts/services-networking/network-policies/

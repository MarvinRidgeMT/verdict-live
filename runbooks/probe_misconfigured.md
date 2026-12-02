---
cause: probe_misconfigured
---
# Readiness or liveness probe checks the wrong port/path or is too aggressive

## Symptoms
- Events `Unhealthy` with `Readiness probe failed` or `Liveness probe failed`; pods not Ready.
- Liveness failures cause restarts (`Killing ... failed liveness probe`) while the program logs look healthy.
- Service endpoints drop to zero though containers run.

## Checks
1. Read the probe spec (port, path, periodSeconds, timeoutSeconds, failureThreshold).
2. Compare the probe port with the container port the program listens on.
3. Check recent commits that touched probes.

## Fix
Restore the probe settings on the Deployment in Git.

## References
- https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/

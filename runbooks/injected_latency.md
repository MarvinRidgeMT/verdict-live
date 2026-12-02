---
cause: injected_latency
---
# Configured artificial delay slows a service

## Symptoms
- Latency rises on one service and everything that calls it; no errors at first, then deadline exceeded upstream.
- Traces show time spent inside that service's server span.
- The Deployment has an `EXTRA_LATENCY` (Online Boutique) or similar delay setting.

## Checks
1. Find the service with the largest self time in traces.
2. Read its env for delay settings and recent commits that added them.

## Fix
Remove the delay setting from the Deployment in Git.

## References
- https://github.com/GoogleCloudPlatform/microservices-demo

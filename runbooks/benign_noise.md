---
cause: benign_noise
---
# Alerts or error logs with no user impact

## Symptoms
- Error-looking log lines or a short alert, but request success rate and latency stay normal.
- No restarts, no pending pods, no recent manifest change linked to the service.

## Checks
1. Check golden signals (error rate, latency) for the service and its callers.
2. Check whether the lines also appear in a healthy baseline.

## Fix
Change nothing. Record the noise and, if repeated, tune the alert.

## References
- https://sre.google/sre-book/monitoring-distributed-systems/

---
cause: missing_env_var
---
# Program exits because a required environment variable is missing

## Symptoms
- CrashLoopBackOff shortly after start, exit code 1 or 2, no OOMKilled.
- First error log line names an environment variable (e.g. `environment variable X not set`, `missing required env`).
- Started right after a manifest change to the Deployment's `env`.

## Checks
1. Read the first error line of the previous container's log.
2. Diff the Deployment's `env` list against the last healthy commit.
3. Confirm the variable name the program expects (spelling matters).

## Fix
Restore the missing `env` entry on the Deployment in Git (`git revert` of the commit that removed it when there is one).

## References
- https://kubernetes.io/docs/tasks/inject-data-application/define-environment-variable-container/

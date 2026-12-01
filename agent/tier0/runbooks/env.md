# Runbook: missing environment variable (playbook `env_restore`)
**Signal:** CrashLoopBackOff, and the crash log names a missing variable:
- Go services: `environment variable "X" not set`
- recommendationservice: `X environment variable not set`

**Fix:** restore the container's `env` list from the parent of the newest window commit that removed the variable.
- Only when that parent has the variable and the two versions differ only in this container's `env`.
- Drift (live differs from Git HEAD) is re-synced instead.

**Step down when:** no source has the variable, or the commit changed more than `env`.
**Verify:** contract `crashloop_env`.

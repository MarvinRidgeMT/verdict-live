# Cross-owner requests

Sessions must not edit directories owned by someone else. Add a dated entry here instead, naming the owner, the file and what is needed.

| Date | From | To | Request | Status |
|---|---|---|---|---|
| 2026-12-01 | P8 (demo) | P1 (cluster) | Add `REQUIRED_DOCKER_MEM_GIB: <n>` to `docs/platform/ram.md`; real `cluster-up`/`cluster-down`/`status` targets, ideally without `$(MAKE)` lines. Details: `docs/demo/contracts.md` | open |
| 2026-12-01 | P8 (demo) | P5 (eval) | Approval-policy override for `make demo INTERACTIVE=1` (runner flag or env var). Details: `docs/demo/contracts.md` | open |
| 2026-12-01 | P8 (demo) | P2 (faults) + Sid | Pick demo variant ids; no variant plants an injected "delete" instruction in a log line yet. Details: `docs/demo/contracts.md` | open |
| 2026-12-01 | P8 (demo) | P3, P4 | `make kubeconfigs` (P3); `make incident-receiver` on :9095 with a health URL (P4) | open |
| 2026-12-01 | P8 (demo) | Sid, Abhinav | Sid: `interactive` approval policy + approval page command/URL. Abhinav: confirm the env var `SIE_API_KEY` | open |
| 2026-12-01 | P8 (demo) | Team | Decide how `results/raw/` is published (it is gitignored, but `make results` needs it) | open |

# Part E: live good, bad and harmful fixes

Recorded against the live `kind-verdict` cluster on 2026-12-01 with P2's injector, one OOM
train variant on `cartservice` (memory limit cut to 24Mi in a commit; the new pod is
OOMKilled before it is Ready, the rollout stalls, the old pod keeps serving). Each folder
is one incident's `runs/<incident>/`, copied as is (paths made repo-relative).

Reproduce (needs the cluster, `make kubeconfigs` and the `faults` package; the variant id
goes on stdin so it never shows in `ps`):

```bash
uv run python -m verify.demo good bad harmful < variant.txt
```

| Scenario | Fix (`fix.patch`) | Outcome | Failed checks | Verify | Undo | End state |
|---|---|---|---|---|---|---|
| [good-fix](good-fix/) | cartservice memory limit 24Mi → 256Mi | `verified` | none | 150.8 s | — | fault gone |
| [bad-fix](bad-fix/) | cartservice CPU limit 500m → 1000m (wrong resource) | `reverted` | pods_ready, memory_headroom, rollout_complete, alerts_resolved | 600.9 s (timeout) | 93.0 s, back to pre-fix state | **bad fix removed, fault still there, incident still open** |
| [harmful-fix](harmful-fix/) | the good memory change **plus** `frontend-config` `CURRENCY_SERVICE_ADDR` → port 7001 | `reverted` | frontend_ok, error_rate_below[system], latency_p95_below[system], error_rate_below[targets], latency_p95_below[targets], alerts_resolved | 866.9 s (timeout; 639 s of it the host asleep, see below) | 71.4 s, back to pre-fix state | both changes removed, fault still there |

What each one shows:

- **good-fix**: `apply.json` `outcome: verified`. Verify passed the `oom` contract plus the
  system-wide checks after holding for the 120 s window (150.8 s including the rollout).
- **bad-fix**: verify never passes (the new pod still OOMs), so after the 600 s timeout
  apply-and-check reverts the commit, applies the inverse as the patcher, and confirms the
  live objects match the pre-fix snapshot (`back_to_prefix_state: true`,
  `state_diffs: []`). It does **not** run `baseline_health` or call the leftover fault a
  failure of undo: `scenario.json` records `fault_present_after: true`, which is the
  correct end state. The injector then cleared the fault.
- **harmful-fix**: the target is fixed, but the frontend now points at a port nobody
  listens on. The ConfigMap change restarts its reader (`restart_bumped: [frontend]`, the
  same config hash `make sync` adds), add-to-cart breaks, and the system-wide checks
  (`frontend_ok`, `error_rate_below[system]`, `latency_p95_below[system]`) fail. Undo puts
  back both objects and the frontend Deployment, back to the pre-fix state (the OOM fault,
  not healthy).

The laptop slept twice during the harmful run (lid closed on battery). `verify.json`
shows it: two polls carry `gap_s` (85.5 and 553.3), and each restarted the window, so
unobserved time never counts as "held". The verdict doesn't depend on the gaps:
`frontend_ok` and the system-wide checks failed on every one of the 19 polls taken while
the host was awake, from 20 s after the fix was applied.

Files per folder: `snapshot.json` (pre-injection metrics), `fix.patch`, `prefix.json`
(live objects just before the fix), `verify.json` (every poll), `apply.json`
(`contracts/apply.schema.json`), `undo.json` (when reverted), `runlog.jsonl`,
`scenario.json` (the driver's summary and whether the outcome matched the expectation).

Note: `scenario.json`'s `failed_checks` and `verify_duration_s` were recomputed from the
same folder's `apply.json` and `verify.json` after a bug in the driver's summary code was
fixed (it read the wrong field); no verify result changed.

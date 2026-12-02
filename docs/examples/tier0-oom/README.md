# Live Tier 0 OOM fix (Dec 2 gate), run-15950a4bfd51, 2026-12-01

`make e2e FAULT=<oom train variant, commit-injected> EVIDENCE=mock AGENT=real` with
`python -m agent ... --sie off` (rules-only routing; there are no SIE class scores yet).

1. **Route:** Tier 0, `oom_raise_limit`.
2. **Fix:** cartservice `limits.memory` 24Mi → 256Mi, the limit before the commit that cut it.
3. **Gate:** S0 stub, floor only. **Approval:** auto-approve-if-gate-passes.
4. **Apply:** P3 apply-and-check committed and applied the fix.
5. **Verify:** `oom` passed all 14 checks.

**Frontier tokens: 0, $0.**

Files: incident, evidence (mock), verdict, run log, patch, apply/verify receipts. No fault id or ground truth.

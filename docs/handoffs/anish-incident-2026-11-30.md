# Handoff: anish/incident (P4), updated 2026-12-01 (afternoon)

Plan: `docs/plans/anish-incident.md`. Spec: `docs/specs/P4-incident-and-mcp-read.md`.
Reference for the team: `docs/platform/incident-and-mcp-read.md`. PR: MarvinRidgeMT/verdict-live#12 (draft).

## State
- Merged with `origin/main` (includes P9 audit, PR #4). `make test`: all P4 tests pass (533 in
  `mcp_read` + `incident`); the only failure in a full run is P0's timing-sensitive
  `test_child_keeps_lock_if_wrapper_is_killed`, which passes alone. `make lint` clean.
- Reviews:
  - Opus reviewer (round 0): all findings fixed and re-verified.
  - Codex round 1: REVISE with 3 critical, 6 warnings, 1 suggestion. All fixed in 25a979c,
    789cc98, f12aded and 07e70d2.
  - Codex round 2 did not run (usage limit until 12:49 PM). An independent reviewer
    subagent re-checked the fixes instead: 5 closed, 2 closed with caveats, 3 partial, plus
    9 follow-ups. All fixed in 6e0748b and 1e9f745.
  - Codex round 2 (12:50): REVISE with 2 critical, 3 warnings, 3 suggestions. All fixed in
    f764479, except a text-level leak filter, which was declined with reasons in the commit
    message and the reference doc.
  - Codex round 3 (19:00): security findings closed under the agreed leak model; 2 functional
    warnings + 1 suggestion fixed in 2260b99. Round 4: one submit-failure edge case, fixed in
    296f4f3. Round 5 (the last in the loop) was run on 296f4f3.
  - The text-level leak filter stays out (Anish decided, 2026-12-01); don't reopen it.
  - To run another round, `resume` needs a prompt:
    `codex exec resume 01a231c1-ca97-7031-a089-6d705ebcd9ad "Re-review the fixes described in
    /tmp/claude-code-p4inc01.md. End with VERDICT: APPROVED or VERDICT: REVISE."`
- P9's L1.2 adversarial payloads are pinned in `mcp_read/tests/test_audit_l12.py`.
- Live, read-only, against the rebuilt kind-verdict (07:27), with a reader kubeconfig minted
  after the rebuild:
  - verdict-read starts. The new `can-i --list` rules review passes for `verdict-reader`
    (startup is about 5 s).
  - All 11 tools answer, and Secrets, `__name__` regexes and `platform/../faults/` are refused.
  - The receiver's reader passes the same self-check.
  - Median build latency is 192 ms (144 to 280 ms over 7 builds, synthetic alert on
    cartservice). Every build was valid against the contract with all sections populated.
  - The example incident.json was kept out of the repo because it captured another session's
    live fault.
- Earlier live check: Alertmanager → receiver → incident in 39 s, 140 ms build.

## Blocked / next
1. **Live OOM round trip** (`RUN_LIVE=1 uv run pytest -m live incident/tests`): needs P2's
   `faults` on this branch and the receiver running with Alertmanager pointed at it. It also
   needs `.secrets/reader.kubeconfig` in this checkout. P3's own worktree copy is stale since
   the 07:27 rebuild, so re-run `make kubeconfigs` (P3) after any cluster recreate.
2. Leak scan for one variant per family (needs P2).
3. Point the P1 webhook at this receiver (already :9095) and stop the echo receiver.

## Open questions for Anish
- Leak vocabulary exempts P2's family name `latency` (also a symptom word in P1's alert text).
- Commit messages are withheld when a manifests commit also touches files outside `platform/`
  (conservative: docs/ may name families). Narrow to denied paths only if that's too noisy.
- The scrubber drops label keys naming fault/variant/family/chaos/inject/ground truth/held out/
  scenario. If a fault ever legitimately needs such a label on a workload, the agent won't see it.
- groupKeys that differ only in a scrubbed label value collapse into one group (by design:
  hashing the value would let a variant id be brute-forced from a short list).

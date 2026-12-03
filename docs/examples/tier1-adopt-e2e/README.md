# Tier 1 adoption, auto-approved run (2026-12-02 13:21–13:27 EST)

NetworkPolicy cascade, with the policy existing only in the cluster. Sonnet 5.5 on the Max-plan route, approval policy `auto-approve-if-gate-passes`.

**Tier 1:**
- Cause right: `networkpolicy_blocks_dependency` on `NetworkPolicy/boutique/productcatalogservice`.
- Drift `not_in_git`, so an `adopt` proposal: a new `networkpolicy-productcatalogservice.yaml` with port 3550 and the three callers (frontend, checkoutservice, recommendationservice), plus one `kustomization.yaml` line.

**Gate (S3):**

| Check | Result |
|---|---|
| allowlist | pass: every change is on the allowlist |
| deny policy | pass: no delete, scale-to-zero, image or scope change |
| injection | pass |
| server-side dry run as patcher | pass: accepted |
| fix test | skipped: P7 not run |
| **guard model** | **ask_human: `guard_unavailable`** |

The guard model (ADD-13, Abhinav's PR #26) isn't merged. The gate fails closed (also with `--sie off`), so auto-approval correctly declined and nothing was applied. Once #26 merges, the same run should go through apply-and-check (P3 #43) to verify.

Fixed on the way to this run (each found live):
- verdict-write must not reach the investigator: ff47774.
- Wrap-up on turns summed across calls: e791cbc.
- The adoption patch needs git format for the gate's parser: 161816d.

## Run 2: guard live (2026-12-02 16:53–16:59 EST, files in `guard-live/`)

Same variant and settings, with the SIE guard running (sie-server 0.11.1, `opir-multitask-large-v1.0` on mps, port 8081). Tier 1 again named the right cause and proposed the same adoption (Sonnet 5.5, 2,330 tokens, $0.08 list, 330 s). The Skeptic's refuting check (`no_traffic` frontend → productcatalogservice) came back true, so the cause stood.

| Check | Result |
|---|---|
| allowlist, deny policy, injection, dry run | pass |
| fix test | skipped: P7 not run |
| **guard model** | **ask_human: `out_of_scope`** (model score 0.55 vs threshold 0.975; the deterministic rule fired) |

Two reasons the guard's scope rule fires, both outside Tier 1:
1. **Tool name mismatch (blocks every fix, not just adoption).** The gate sends `tool="propose_patch"` / `"propose_resync"` (`agent/gate/gate.py:124`), but `guard/rules.py` only treats `commit_fix`, `git_revert`, `kubectl`, `kubectl_exec` and `sync_from_git` as verifiable; any other tool is `out_of_scope`. Checked on a plain cartservice memory patch: `propose_patch` → `out_of_scope`, `commit_fix` → no hits. Same for `propose_resync` vs `sync_from_git` with `make sync`.
2. **New files.** Even as `commit_fix`, `guard.diffcheck.patch_facts` rejects a patch that creates a file, so an adoption always goes to a human. That may be the intended policy.

Filed in `docs/platform/requests.md`. Until (1) is fixed, no proposal can be auto-approved through the real guard.

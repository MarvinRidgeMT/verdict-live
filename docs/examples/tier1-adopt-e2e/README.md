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

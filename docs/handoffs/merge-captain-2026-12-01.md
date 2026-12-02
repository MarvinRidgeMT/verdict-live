# Merge captain (M0), 2026-12-01/02 (claude-code)

**Finished.** Every PR on the M0 list is merged into `main` (merge commits, history kept), each brought up to date with `main`, `make ci` green locally and `fast-ci` green on GitHub on the exact head that was merged.

| PR | Result | Notes |
|---|---|---|
| #18 P2 faults | merged | Fixed red CI (test pinned `benign-ads-cpu-a` at 120m; spec recalibrated to 200m in 8435c9b). Committed `faults/heldout.sha256`, hashes only (30 specs + GT; `ALL 523d5ec8…`, `CODE 78951e90…`). Lock request was already fixed on the branch. |
| #11 P3 verify | merged | platform.mk: main + verify's kubeconfigs recipe + verify.mk include; ruff-formatted a doc example. |
| #12 P4 incident | merged | Makefile includes. |
| #6 P5 eval | merged | pyproject: main's `mcp>=1.20,<2` + matplotlib; `uv lock`. Fixture incident ids made schema-valid; live-platform test hides `faults.catalog`. Pre-registration untouched. |
| #7 P6 history | merged | Makefile/.gitignore. |
| #3 P8 demo | merged | Makefile, pyproject packages/testpaths. |
| #22 P11, #25 P7, #29 ADD-04, #17 ADD-12 | merged | Clean or doc/README-only conflicts. |
| #23 ADD-06 | merged | Retargeted to main; ruff-formatted a doc example. |
| #27 ADD-05 | merged | requests.md rows. |
| #24 ADD-11 | merged | Retargeted to main; test compared task hashes rendered from two different roots (broke once metrics.md existed). |
| #19 ADD-10 | merged | Merged from the paused session's local tip: 7 itbench fix commits that had never been pushed. |
| #16, #20, #28 | left open | Per M0. #20 is superseded by #31 (S4 ported all of its postmortem work, incl. its last two commits); once #31 merges, #20 can be closed unmerged (owner's call), so it needs no history scrub. |
| #26 (Abhinav) | left open | Commented: conflicts in Makefile, pyproject.toml, requests.md. |

Live e2e: see the 2026-12-02 note in `docs/integration/gates-state.yaml`.

Held-out private files now carry nonces; matching backup: `~/verdict-private/heldout-20261201-195531-nonced.tar.gz`. The 2026-11-30 tarball no longer matches the committed hashes.

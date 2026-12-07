# Submission checklist (tick on Dec 6 and 7)

Each item names the command or place that proves it. Tick it only after running that command
and reading its output. Owner is who does it; "all" means the whole team checks.

**Deadline:** submit by **December 7, 11:59 PM IST** (December 7, 1:29 PM EST). The
organizers' December 6 email says entries can be edited until “midnight tonight, 7th December”
and the event is announced in GMT+5:30; use this earlier cutoff even though the generic Geek
Space event page currently displays a later application date. Submission form:
https://spaces.geekroom.co.in/hackathons/infer-a-thon-superlinked

| # | Item | Proof | Owner | Done |
|---|---|---|---|---|
| 1 | No secrets anywhere in history, on every branch and PR ref | `make prepublic-scan` exits 0 (guards + gitleaks over all refs). Run it **before** the repo is made public | Anish | [x] |
| 2 | Run folders and raw results are scrubbed before they are published | `make scrub-check` exits 0 | Anish | [x] |
| 3 | Repo is public | open `https://github.com/MarvinRidgeMT/verdict-live` in a private window | Anish | [ ] |
| 4 | LICENSE is MIT | `head -1 LICENSE` shows "MIT License" | all | [x] |
| 5 | README opens with the four lines, and the republish line is verbatim | `uv run pytest tests/test_readme_structure.py` passes | Anish | [x] |
| 6 | Held-out revealed and hashes verified | `make reveal-heldout` (on/after Dec 6) and `make heldout-verify` both pass | Anish | [x] |
| 7 | Pre-registration commit is linked from the README, and it predates the first baseline run | `78c99b2` committed 2026-12-02 23:13:25 EST; first baseline row started 2026-12-03 04:44:16Z (23:44:16 EST) | Anish | [x] |
| 8 | Every README number comes from results/ | `make readme-check` exits 0 (README and storyboard) | Anish | [x] |
| 9 | Failures section complete, every link opens | failures block links every miss to its exact published `results/raw/runs.jsonl` row; `make readme-check` passes; click three links on GitHub | Anish | [ ] |
| 10 | Results regenerate | Fresh clone: `make results-check` exits 0 in 5.6 s; 144 scored rows reproduce byte-for-byte | Anish | [x] |
| 11 | Demo runs from a fresh clone | `git clone` into a new folder, then `make demo`; exit 0 (or 3 with the reason written down) | Anish | [ ] |
| 12 | README humanized and plain | final manual plain-language pass complete; structure test passes | Anish | [x] |
| 13 | Video under 4 minutes, uploaded, linked from the README | video length < 4:00; link opens logged out | Anish | [ ] |
| 14 | Team names match Luma | names on the Luma registration = names in README "Team" | all | [ ] |
| 15 | Submitted before the deadline | submission confirmation saved (screenshot or email) | Anish | [ ] |

## Report back after submitting

- The four lines as submitted.
- Any number that could not be sourced from `results/`.
- Anything on this list left unticked, and why.

# Submission checklist (tick on Dec 6 and 7)

Each item names the command or place that proves it. Tick it only after running that command
and reading its output. Owner is who does it; "all" means the whole team checks.

**Deadline:** Dec 7. Exact time and time zone: ____ (copy from the Luma event page; don't assume).

| # | Item | Proof | Owner | Done |
|---|---|---|---|---|
| 1 | No secrets anywhere in history, on every branch and PR ref | `make prepublic-scan` exits 0 (guards + gitleaks over all refs). Run it **before** the repo is made public | Anish | [ ] |
| 2 | Run folders and raw results are scrubbed before they are published | `make scrub-check` exits 0 | Anish | [ ] |
| 3 | Repo is public | open `https://github.com/MarvinRidgeMT/verdict-live` in a private window | Anish | [ ] |
| 4 | LICENSE is MIT | `head -1 LICENSE` shows "MIT License" | all | [x] |
| 5 | README opens with the four lines, and the republish line is verbatim | `uv run pytest tests/test_readme_structure.py` passes | Anish | [ ] |
| 6 | Held-out revealed and hashes verified | `make reveal-heldout` (on/after Dec 6) and `make heldout-verify` both pass | Anish | [ ] |
| 7 | Pre-registration commit is linked from the README, and it predates the first baseline run | README Proof line and Results section carry the SHA; `git log --format='%h %ci' <sha> -1` is earlier than the first run in `results/raw/manifest.jsonl` | Anish | [ ] |
| 8 | Every README number comes from results/ | `uv run python scripts/readme_numbers.py check --strict` exits 0; same with `--readme docs/demo/storyboard.md` | Anish | [ ] |
| 9 | Failures section complete, every link opens | failures block filled; `results/runs/` published (it's gitignored today, see `docs/README-sources.md`); click three links on GitHub | Anish | [ ] |
| 10 | Results regenerate | `make results-check` from a fresh clone exits 0 | Anish | [ ] |
| 11 | Demo runs from a fresh clone | `git clone` into a new folder, then `make demo`; exit 0 (or 3 with the reason written down) | Anish | [ ] |
| 12 | README humanized and plain | humanizer pass done on the final text; four lines readable in 20 seconds by someone outside the team | Anish | [ ] |
| 13 | Video under 4 minutes, uploaded, linked from the README | video length < 4:00; link opens logged out | Anish | [ ] |
| 14 | Team names match Luma | names on the Luma registration = names in README "Team" | all | [ ] |
| 15 | Submitted before the deadline | submission confirmation saved (screenshot or email) | Anish | [ ] |

## Report back after submitting

- The four lines as submitted.
- Any number that could not be sourced from `results/`.
- Anything on this list left unticked, and why.

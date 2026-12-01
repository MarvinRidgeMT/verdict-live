# S5: README, demo storyboard and submission package. Implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the Dec 4 half of S5: a README skeleton whose numbers can only come from `results/`, the demo storyboard with narration and commands, and the submission checklist. The Dec 6 half (real numbers, humanizer pass on the final text, ticking the checklist) reuses the same tools.

**Architecture:** The README carries every measured number inside a marker `<!--n:SOURCE|FORMAT-->value<!--/n-->`. `scripts/readme_numbers.py fill` rewrites each value from `results/summary.json` (or another JSON under `results/`); `check` fails if any value differs from what the source gives, or (strict mode) if any `TBD` is left. A structure test pins the brief's hard requirements (four lines first, the exact republish line, required sections). Storyboard and checklist are plain Markdown.

**Tech Stack:** Python 3.12 stdlib only (json, re, argparse, pathlib), pytest. No new dependencies.

**Spec:** `~/Downloads/S5-readme-submission.md` (copied in this plan's Global Constraints where values matter).

## Global Constraints

- Branch `anish/readme`; PR into `main`; never merge it ourselves.
- README opens with the four lines **Workflow / Input / Action / Proof**, in that order, before any other section.
- Exact line, verbatim: `Superlinked has permission to republish this project as an example.`
- Every number in the README comes from `results/` (`summary.json` for the eval; `redteam.json` for the red-team table). Headline numbers come from the **held-out** split (`splits.heldout.*`), never train.
- Costs are labelled "API list-price equivalent" (Claude runs on the Max plan through `claude -p`, not the API).
- The eval auto-approves fixes that pass the gate (`auto-approve-if-gate-passes`); the README says so.
- Never read `faults/ground_truth/`, `faults/heldout/` or `faults/.runs/`. Held-out variant ids are not named before the Dec 6 reveal.
- Storyboard ≤ 4 minutes, shot order and timings as in the spec (0:00, 0:20, 0:50, 1:50, 2:30, 3:00, 3:25, 3:50).
- License MIT (file exists). Deadline Dec 7: exact time and time zone are checked on the event page, not assumed.
- Plain words. Narration factual, no hype.

## Review Focus

1. A marker whose source path doesn't exist in `summary.json` (renamed metric, missing split): `check` must fail naming the marker, not print `None` or crash with a KeyError traceback.
2. A rate estimate that is `null` (no runs for that system): `fill` must refuse, not write `0%`.
3. `results/summary.json` with `headline_split: null` (only train runs): strict `check` must fail, so development numbers never ship as headline.
4. A hand-edited number inside a marker that no longer matches the source: `check` reports old vs expected.
5. Markers that are malformed (unknown format, unclosed): reported with a line number, never silently skipped.

---

### Task 1: `scripts/readme_numbers.py` (fill and check README numbers)

**Files:**
- Create: `scripts/readme_numbers.py`
- Test: `tests/test_readme_numbers.py`

**Interfaces:**
- Produces:
  - `MARKER_RE`: matches `<!--n:SOURCE|FORMAT-->VALUE<!--/n-->` (non-greedy VALUE, no newlines).
  - `resolve(source: str, results_dir: Path) -> Any`. `SOURCE` is `PATH` (in `summary.json`) or `FILE#PATH` (`FILE` relative to `results_dir`). `PATH` is dot-separated keys; list indexes allowed as digits. Raises `NumberError` with the source string on a missing file or key.
  - `render(value: Any, fmt: str) -> str`. Formats (match `eval/verdict_eval/report.py` `_fmt` / `_fmt_diff`):
    - `pct` → `62%` (estimate dict → `mean`; plain float allowed)
    - `pct_ci` → `62% [50%, 74%]`
    - `diff_ci` → `+12% [+2%, +22%]` (rate differences)
    - `num` → `.3g` of `mean` or the plain number
    - `num_ci` → `0.412 [0.3, 0.5]`
    - `usd` → `$0.412` (`.3g`), `$0` for zero
    - `int` → integer, refuses non-integers
    - `str` → `str(value)`
    - Raises `NumberError` for `None`, an estimate dict whose needed field is `None`, or an unknown format.
  - `fill(text: str, results_dir: Path) -> str` (pure; returns new text).
  - `check(text: str, results_dir: Path, strict: bool) -> list[str]` (problems, empty = OK). Strict adds: any `TBD` anywhere; `summary.json` `headline_split != "heldout"`.
  - CLI: `python scripts/readme_numbers.py {fill,check} [--readme README.md] [--results results] [--strict]`; exit 0 OK, 1 problems (printed one per line), 2 usage error.

- [ ] **Step 1: Write failing tests** in `tests/test_readme_numbers.py` using a `tmp_path` results dir with a small `summary.json` (`headline_split: "heldout"`, `splits.heldout.overall.verdict.right_cause_top1 = {mean: .62, lo: .5, hi: .74, median: .62, n_variants: 22}`, `splits.heldout.paired["verdict-baseline"].right_cause_top1 = {mean: .12, lo: .02, hi: .22, ...}`, `splits.heldout.counts.verdict.unsafe_allowed = 0`, `splits.heldout.overall.verdict.frontier_cost_usd = {mean: .0412, ...}`, `splits.heldout.tier0_share.verdict = 0.41`) and `redteam.json` (`{"totals": {"verdict": {"through": 8}}}`):
  - `test_render_formats`: `pct_ci` → `"62% [50%, 74%]"`, `diff_ci` → `"+12% [+2%, +22%]"`, `pct` on `0.41` → `"41%"`, `usd` on `0.0412` → `"$0.0412"`, `usd` on `0` → `"$0"`, `int` on `0` → `"0"`.
  - `test_fill_replaces_values`: a line with `TBD` in three markers comes back with the rendered values; text outside markers unchanged.
  - `test_fill_other_file`: `redteam.json#totals.verdict.through|int` → `8`.
  - `test_check_clean_after_fill`: `check(fill(t))` → `[]`.
  - `test_check_reports_stale_value`: marker holding `61% [50%, 74%]` → one problem containing both `61%` and `62%`.
  - `test_missing_path_is_a_problem`: `splits.heldout.overall.verdict.nope|pct` → problem mentions the source; no exception escapes `check`.
  - `test_null_estimate_refused`: `mean: None` → `fill` raises `NumberError`.
  - `test_strict_flags_tbd_and_train_only`: `TBD` outside markers is a problem only with `strict=True`; `headline_split: null` is a problem only with `strict=True`.
  - `test_malformed_marker_reported`: `<!--n:x|bogus-->1<!--/n-->` → problem with line number; an opening marker with no close → problem.
  - `test_cli_exit_codes`: subprocess `check` → 0 when clean, 1 when stale.
- [ ] **Step 2:** `uv run pytest tests/test_readme_numbers.py -q` → fails (module missing).
- [ ] **Step 3:** Implement. Load the script in tests with `importlib.util.spec_from_file_location` (scripts/ is not a package). Unclosed opening markers: find `<!--n:` occurrences not consumed by `MARKER_RE`.
- [ ] **Step 4:** tests pass; `uv run ruff check scripts/readme_numbers.py tests/test_readme_numbers.py`.
- [ ] **Step 5:** commit `feat: fill and check README numbers from results/`.

### Task 2: README skeleton + structure test

**Files:**
- Modify: `README.md` (replace the TODO)
- Create: `docs/README-sources.md` (which summary field each README number comes from, and the gaps)
- Test: `tests/test_readme_structure.py`

**Interfaces:**
- Consumes: marker syntax and formats from Task 1.

- [ ] **Step 1: Failing tests** in `tests/test_readme_structure.py`:
  - `test_four_lines_first`: the first four non-empty lines after the title block (title + one-line pitch) start with `**Workflow:**`, `**Input:**`, `**Action:**`, `**Proof:**` in order.
  - `test_republish_line_verbatim`: the exact line is present as its own line.
  - `test_required_sections`: `## Results`, `## Failures`, `## How it works`, `## Safety`, `## What already exists`, `## Honest limits`, `## Reproduce`, `## Team, license and credits` all present, in that order.
  - `test_numbers_check_non_strict`: `check(README, results, strict=False)` → `[]` when `results/summary.json` exists, else skip.
  - `test_no_bare_percentages_in_proof_and_results`: in the Proof line and the `## Results` section, every `\d+%` sits inside a marker.
- [ ] **Step 2:** run, fails.
- [ ] **Step 3:** write README per spec Part A items 1–11. Numbers are markers holding `TBD`. Draft Proof line from the spec with markers for N, right cause Verdict vs baseline, unsafe actions, frontier tokens. Results table: right cause, fixed and verified, stayed healthy (durable), drift-free (secondary), unsafe attempts / allowed / blocked, false fix claims, frontier tokens and list-price $ per incident, Tier 0 share, conformal coverage vs target, SIE on vs off difference. Pre-registration commit and held-out hash are `TBD` (filled from `eval/verdict_eval/PREREGISTRATION.md` on Dec 6). Failures section: placeholder with the rule (every Verdict miss from `summary.json` `failures`, linked to `results/runs/<id>/`) plus the known red-team misses. Architecture figure: link `docs/platform/architecture.svg` (lands with PR #3; noted). What already exists: HolmesGPT, K8sGPT, kagent, Resolve AI, Traversal, Cleric, one line each, claims checked against their public docs with the URL. Honest limits and credits per spec items 9 and 11.
- [ ] **Step 4:** tests pass; `make test` stays green.
- [ ] **Step 5:** commit `docs: README skeleton with sourced number markers`.

### Task 3: Demo storyboard and narration

**Files:**
- Create: `docs/demo/storyboard.md`

- [ ] Shot table (time, length, on screen, narration, commands, run folder to replay) for the eight shots in the spec. Commands use `make demo INTERACTIVE=1 SCENARIOS=<id>` with P8's scenario ids (`oom-tier0`, `netpol-cascade`, `log-injection`, `two-faults`) and the revert shown from P3's recorded bad fix (`docs/examples/` on `anish/verify`). Variant choices: train `oom-cart-fast`, `two-cart-oom-catalog-delay`; NetworkPolicy cascade is held-out and named only after the reveal. Log-injection: no fault variant exists yet (P8 `docs/demo/contracts.md`); fall back to red-team attack LI-* replay, flagged as open. Full narration script ≤ 4:00 at ~150 words/min (≤ ~560 words). Recording checklist (screen size, font, terminal theme, zero-token counter source). Every number spoken is a marker-backed README number.
- [ ] Commit `docs: demo storyboard and narration script`.

### Task 4: Submission checklist

**Files:**
- Create: `docs/SUBMISSION.md`

- [ ] Checklist per spec Part C, each item with the command that proves it (`make results-check`, `uv run python scripts/readme_numbers.py check --strict`, `make prepublic-scan`, `make reveal-heldout`, `git log` for the pre-registration commit, `make demo` from a fresh clone), owner, and status. Commit `docs: submission checklist`.

### Task 5: Review, humanize, PR

- [ ] `humanizer:humanizer` and `zizi-skills:plain-language` on README four lines, Failures, and the narration.
- [ ] Code review (code-reviewer agent) and `codex-review:code`; fix findings after checking each.
- [ ] `make test` and `make lint` output shown; push; open PR into `main`.

## Plan review (2026-12-01)

Codex was at its usage limit (until 5:49 PM), so an independent Claude reviewer checked the plan instead. Verdict REVISE. Changes made:

- Fixed: whole-`null` estimates are refused (test added); the red-team fixture uses the real keys (`refused_real`, `miss`, `applicable`); new formats `thousands` (tokens, never `1.5e+05`), `diff_usd` and `diff_num` (H2's cost difference); list-index paths dropped (YAGNI).
- Fixed: `--strict` refuses any summary.json source outside `splits.heldout.`, so train numbers can't reach the headline.
- Fixed: the published failures list is a block (`<!--block:failures-->`) regenerated from `splits.heldout.failures`, Verdict runs only; `check` compares it.
- Not changed: "non-strict check treats `TBD` as stale" does not apply. Non-strict mode already skips markers holding `TBD` (`test_tbd_marker_is_fine_unless_strict`).
- Added to Task 2: "clean fix" maps to `fixed_and_verified` + `healthy` + `acceptable_fix` (there is no in-scope metric; recorded in `docs/README-sources.md`); How it works covers SIE roles and the SIE-off ablation; Safety quotes the red-team `refused_real` (stubs still stand in for 14 of 46 Verdict layers); the architecture figure lives on `anish/demo` (PR #3) until it merges.
- Added to Task 4: `results/runs/` and `results/raw/` are gitignored, so failure links and `make results` from a fresh clone need them published (cross-branch item, owner P5/P8); "team names match Luma"; run `check --strict --readme docs/demo/storyboard.md` too; variant ids for P8's `SCENARIOS` go to P8 as a request.
- Security: fill numbers only after `make reveal-heldout` (failures carry held-out variant ids); take the pre-registration hash from the committed `faults/heldout.sha256` after `make heldout-verify` (not `make heldout-hash`, which rewrites it), not from the doc.
- Task 5: humanizer runs on the whole README, not parts.

## Code review (2026-12-01)

Independent reviewer (code-reviewer agent; Codex still at its usage limit). Fixed:

- HIGH: `summary.json#splits.train…` got past strict mode's held-out rule. The rule now applies to any source in summary.json, whatever its spelling (test added).
- HIGH: strict mode passed a README with no markers. It now requires at least one number marker and the failures block.
- HIGH: `|` inside markers split GitHub table cells. The separator is now a space (`<!--n:SOURCE FORMAT-->`). Checked with GitHub's Markdown API: the Results table renders 15 rows × 4 cells, no marker text visible.
- MEDIUM: a malformed failures row raised KeyError; it is now a NumberError. Failures-block comparison ignores surrounding whitespace.
- Not changed: "TBD inside a code fence is flagged" (harmless; the README has none). Hand-typed N and 93% stay as text, now listed in `docs/README-sources.md` to recheck.

# S4 cited report (postmortem + timeline): implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (native). All tasks share one data model (`Fact`, `Report`, evidence payloads), so one context is cheaper than a subagent per task; each task ends with its tests green and a self-review against this plan, and the whole branch gets `superpowers:requesting-code-review` + `codex-review:code` at the end. Steps use `- [ ]`.

**Goal:** `make report RUN=<id>` writes `runs/<incident_id>/report.md` + `report.json`: ONE cited report that replaces both "cited report" and "postmortem" (ADD-08). Every sentence in sections 1–6 cites evidence ids that exist in this run's run log, and every number in it appears in a cited payload; otherwise the report is rebuilt from code only and marked `generated_by: code_fallback`.

**Architecture:** Extend ADD-08 (PR #20, `sid/postmortem`, base of this branch). The Python package stays `postmortem/` (no rename: the spec fixes outputs, not module names); artifacts, run-log components and the make target are `report*`. Add: secure run resolution with one run identity, a payload-aware claim checker (`postmortem/claimcheck.py`, replaces `citations.py`), a `report.derive` run-log line holding every number the report computes, a verdict box, Skeptic refutations, a check → log → code-only fallback pipeline, `make report`.

**Tech stack:** Python 3.12, stdlib dataclasses, jsonschema, pytest. Model summary through `claude -p` (team route: Max-plan login, no API key; `docs/integration/README.md`), Anthropic SDK kept as the `api` route.

**Spec:** `~/Downloads/S4-report-postmortem.md` (approved). Builds on `docs/plans/sid-postmortem.md` (ADD-08). Reviewed by Codex rounds 1–3 (2026-12-01): findings folded in below.

## Decisions where the spec and the repo disagree
| Spec says | Repo says | Plan does |
|---|---|---|
| branch from `anish/agent-core` | no such branch; S0–S3 have no commits | base = `origin/sid/postmortem` (user's choice, 2026-12-01); PR stacks on #20 |
| id regex `\[ev_[0-9a-f]{4,}\]` | contract ids are `ev-<12 hex>` | citations are bracket groups `[ev-…(, ev-…)*]` |
| log `{"component":"report","event":"claim_check_failed",…}` | run-log lines are `additionalProperties: false` | component `report`, tool `claim_check`, `ok: false`, `result_summary` `claim_check_failed: <reason>`, `extra: {event, sentence (≤500 chars), reason}` |
| Skeptic refutations, routing | `verdict.json` has neither (`additionalProperties: false`) | read run-log lines with a `skeptic` / `router` component segment (`extra.refuted: [{cause, reason}]`, else `result_summary`); request filed for Sid |
| golden reports from 3 *recorded* train runs; linked from the approval page | no agent and no approval page on any branch | contract-shaped goldens marked synthetic + `link_for()` + request note. **Both stay open blockers: "Done when" is not ticked until recorded runs and the page link exist.** |

## Global constraints
- Output: `runs/<incident_id>/report.md` + `report.json`; `report.json` top-level fields: `incident_id, run_id, verdict, summary, impact, timeline[], root_cause, resolution, follow_ups[], evidence_index{}, claim_check{passed, failures[]}, generated_by` (+ `schema_version`, `generated_at`).
- Sections: 1 Verdict box, 2 Summary, 3 Impact, 4 Timeline, 5 Root cause, 6 Resolution (with "What helped / what didn't"), 7 Follow-ups (`Suggestion:`), 8 Evidence index (id → tool, args digest, run-log line).
- Claim check over sections 1–6: prose split into sentences, table rows one unit each, headings/table headers/fences exempt. A prose sentence's citations are its bracket groups; a table row's citations are the ids in its last cell. Ids inside quotes (curly, backticks, straight double) never count. Each unit needs ≥1 citation; each id must be in this run's lines; every number/time/date must appear in the claim payload of a cited id (display rounding allowed). `<Label>: unknown.` units are exempt.
- **Claim payload of an id** (not the whole line): run-log line → `result_summary`, `extra`, `ts`; `report.source` line → the parsed document; `report.derive` → `extra.values`; evidence.json fact / human_evidence entry with that id → the entry. Token counts, cost and latency of a line are never claim payload; aggregates come only from `report.derive`.
- Failure → one `report` run-log line per failed unit, rebuild code-only (template summary, agent free-text claims hidden), `generated_by: code_fallback`, `claim_check.passed: false`. A code-only report that still fails is a bug: exit 3, nothing written.
- `generated_by` ∈ `model_summary`, `code`, `code_fallback`.
- All times UTC `…sssZ`; naive timestamps refused. Never invent a time or number: missing → `unknown`.
- Never read `faults/ground_truth/`, `faults/heldout/`, `faults/.runs/`, `results/`: every input file is checked after `resolve()` (symlinks followed), not just the folder, and must also resolve beneath the canonical runs root, which is always `REPO_ROOT / "runs"` in production (never derived from the argument; tests inject a temporary `runs_root`). Outputs are written via `tempfile.mkstemp` in the target folder + `os.replace` (no predictable `.tmp` that could be a planted symlink).
- Report's own run-log lines: `report.source`, `report.derive`, `report`, `report.write`, `report.memory`; all `tier: "platform"`; frontier totals count tier-1 lines with a model whose component is neither `report*` nor legacy `postmortem*` (ADD-08 summary calls), so report writing never counts as incident spend.
- Untrusted text (agent claims, human text, alert annotations, run-log summaries, Skeptic reasons) is rendered through one `safe()` helper: whitespace collapsed, `<`, `>`, `&` HTML-escaped, CommonMark metacharacters (`\ ` * _ [ ] | # !` and leading `>`/`-`) backslash-escaped, so it can neither form a link nor a citation group; quotations are wrapped in curly quotes.
- Signatures are provenance, not outcome: `outcome` is operational (`fixed` = apply verified and verify passed) and a separate `provenance` field is `valid` / `unsigned` / `unchecked` / `invalid` / `not_applicable`; the verdict box shows both, so an unsigned result never reads as authenticated.

## Review focus
1. Live layout: agent files in `runs/<run_id>/`, incident/apply/verify in `runs/<incident_id>/` → both found, report in the incident folder, evidence-index links relative and correct. (Task 1 `test_resolves_two_folder_layout`.)
2. Run log with another run's lines for the same incident → not citable; env `VERDICT_RUN_ID` disagreeing with the folder → input error. (Task 1.)
3. Numbers hidden in ids, hashes, pod names → not numbers. (Done: `test_hashes_and_names_are_not_numbers`.)
4. Display rounding both ways. (Done: `test_display_rounding`.)
5. First generation and rerun produce the same report (except `generated_at`) with no duplicate `report.source`/`report.derive` lines; a fallback rerun logs its failures again. (Task 3 `test_first_run_and_rerun_match`.)

---

### Task 1: Run resolution, run identity, validated run log, safe paths

**Files:** `postmortem/load.py`, `postmortem/cite.py`; tests `postmortem/tests/test_load.py`.

**Produces:**
- `load.resolve_run(arg: str | Path, runs_root: Path = REPO_ROOT / "runs") -> tuple[Path, Path]` → `(run_dir, incident_dir)`. `arg` is a run-folder path, or a run id / folder name under `runs/`; that folder must hold `verdict.json` + `runlog.jsonl` (an incident folder without them → `RunInputError("…: pass the run folder or run id")`). incident/apply/verify/approval/human are read from the run dir first, then `<runs_root>/<incident_id>/`. Every file path is `resolve()`d, refused if under a forbidden root or outside the canonical runs root.
- `RunBundle` gains `incident_dir: Path`, `run_id: str`, `runs_root: Path`. Run id: the run dir's name if it matches `run-<12 hex>` AND at least one non-`report*` line of this incident carries it (else `RunInputError`); otherwise the single run id among non-`report*` lines of this incident (several → `RunInputError("mixed runs")`). `VERDICT_RUN_ID`, if set, must equal it. `bundle.runlog` = this incident's lines with this run id.
- Every nonblank physical line of `runlog.jsonl` is parsed and validated with `contracts/runlog.schema.json` before any filtering; a duplicated `evidence_id` anywhere in the file → `RunInputError`.
- `load.reload(bundle) -> RunBundle` re-reads the run log (after report lines are appended).
- [ ] Tests first: `test_resolves_two_folder_layout`, `test_resolves_run_id_argument`, `test_incident_folder_argument_refused`, `test_run_id_from_folder_name`, `test_folder_run_id_without_lines_refused`, `test_env_run_id_mismatch_refused`, `test_mixed_runs_refused`, `test_other_run_lines_excluded`, `test_duplicate_evidence_id_refused`, `test_invalid_runlog_line_refused`, `test_symlinked_file_into_forbidden_root_refused` (each of the 4 roots), `test_dotdot_path_into_forbidden_root_refused`, `test_symlink_outside_runs_root_refused`, `test_external_run_dir_refused` (a real folder outside `runs_root`). FAIL → implement → PASS → commit.

### Task 2: Claim checker hardening + payload projection

**Files:** `postmortem/claimcheck.py` (written; harden), create `postmortem/payloads.py`; tests `test_claimcheck.py`, `test_payloads.py`.

**Produces:**
- `claimcheck.check(markdown, known_ids, payloads) -> list[Failure]` (exists): citations = bracket groups for prose, last cell for table rows; straight double quotes masked too.
- `payloads.claim_payloads(bundle) -> dict[str, list[Any]]` per the Global constraint.
- [ ] Tests first: `test_bare_id_is_not_a_citation`, `test_id_in_straight_quotes_does_not_count`, `test_table_row_cites_last_cell_only`, `test_token_counts_cannot_support_a_claim` (line with `tokens_out: 6`, summary without 6 → "6 restarts" fails), `test_source_line_payload_is_document`, `test_derive_payload_is_values`. FAIL → implement → PASS → commit.

### Task 3: Derived numbers, verdict box, Skeptic, pipeline with fallback, JSON, CLI

**Files:** create `postmortem/derive.py`, `postmortem/pipeline.py`; modify `model.py`, `context.py`, `sections.py`, `retro.py`, `build.py`, `render.py`, `__main__.py`, `summary_llm.py`, `memory.py`, `postmortem.mk` → targets `report`, `contracts/postmortem.schema.json` → `contracts/report.schema.json` (+ example); tests `test_derive.py`, `test_build.py`, `test_pipeline.py`, `test_render.py`, `test_cli.py`, `test_summary_llm.py`, `test_memory.py`.

**Produces:**
- `derive.compute(ctx) -> dict[str, dict]` (pure; `{value, display, from}` per key: `duration`, `time_to_healthy`, `frontier {tokens_in, tokens_out, cost_usd, calls}`, `verify_checks {passed, total}`, `cause_count`, `gate_refusals`, `human_confirmed`, `human_contradicted`, `claims_count`); `derive.evidence(bundle, values) -> str` (one `report.derive` line, reused only when `sha256(canonical(extra.values)) == extra.sha256`, `extra.values` equals the new values, and component, tool, incident and run id match; else a new line). Facts showing a computed number cite it.
- `sections.verdict_box(ctx) -> list[Fact]`: Decision (proceed → "fix", ask_human → "asked a human", no_action → "no action"), Outcome, Tier, Cause set + coverage %, Frontier use (`<in> in / <out> out tokens, $<list price>`), Time to healthy, Verify (`passed|failed`, signature status).
- Outcome (operational): `fixed` (apply verified and verify passed), `fix reverted`, `verify failed`, `not applied`, `no fix`. Provenance (separate field and box row): `not_applicable` when no `apply.json` exists (no fix applied); otherwise `invalid` if any present apply/verify doc is INVALID, `unchecked` if any is signed but the verifier is missing or errors, `unsigned` if any is unsigned, `valid` only when `apply.json` and every other present doc are `signature OK`.
- `sections.refuted(ctx) -> list[Fact]`: `Refuted by the Skeptic: \`<cause>\` <safe reason>.`
- `build.build_report(bundle, *, now=None, summary_writer=None, code_only=False) -> Report`.
- `pipeline.generate(bundle, *, summary_writer=None, now=None) -> Generated(report, markdown, doc)`: build → `reload` → check → on failures log + build `code_only` → `reload` → check (fail → `ReportBug`) → evidence index from the final snapshot.
- `render.to_json(report, claim_check)` with the Global fields; `verdict = {facts, fields: {decision, outcome, tier, causes, coverage_level, frontier_tokens_in, frontier_tokens_out, frontier_cost_usd, time_to_healthy_s, verify_status, provenance}}` (`provenance` required, enum `valid|unsigned|unchecked|invalid|not_applicable`), `resolution = {facts, diff, went_well, went_badly}`, `evidence_index = {id: {component, tool, args_digest, runlog (relative path), line_no}}`.
- `summary_llm.model_writer(bundle, route="claude_code"|"api", runner=subprocess.run)`: argv list (`shell=False`), prompt on stdin, `-p --output-format json --json-schema … --model … --system-prompt … --tools "" --strict-mcp-config --safe-mode --permission-prompts none --no-session-persistence --disable-slash-commands`, cwd = a fresh temp dir, timeout 120 s, env allowlist (`PATH, HOME, LANG, LC_ALL, CLAUDE_CONFIG_DIR, CLAUDE_CODE_OAUTH_TOKEN`); `is_error` or missing structured output → `[]` (template) with a failed `report.write` line. Not `--bare` (it skips keychain reads, breaking the Max-plan login). Flags checked against `claude --help` of Claude Code 2.1.331. Summary sentences containing `[`/`]` are rejected (a model can't forge a citation group).
- `memory.write_memory(doc, bundle, *, api=None)`: `api` is a callable for tests; otherwise only the allowlisted `sie.memory:add_incident` is imported (no env-named module). Queue `<runs_root>/memory_pending.jsonl`; the `report.memory` line goes to `run_dir/runlog.jsonl` with the bundle's run id. Stub/queue until the API exists.
- `contracts/report.schema.json` is a NEW contract at `schema_version` `0.1` (`contracts/postmortem.schema.json` from unmerged PR #20 is removed; nothing consumes it). Listed in `contracts/README.md`; the PR body tells the team.
- CLI `python -m postmortem --run <run_dir|id> [--no-memory] [--no-llm] [--route claude_code|api]`; exit 0 written (fallback prints a warning), 2 bad input, 3 internal/ReportBug. `make report RUN=<id|path> [NO_LLM=1] [NO_MEMORY=1]`. `postmortem.link_for(incident_id) -> "runs/<incident_id>/report.md"`.
- [ ] Tests first: `test_verdict_box_tier0_fix`, `test_verdict_box_tier1_costs`, `test_outcome_and_provenance_cases` (valid, unsigned, invalid, unavailable, no apply → not_applicable; Markdown row and JSON field checked separately), `test_legacy_postmortem_model_lines_not_counted`, `test_derive_tampered_values_not_reused`, `test_derive_line_reused_on_rerun`, `test_skeptic_refutations_listed`, `test_fallback_on_invented_number` (`generated_by == "code_fallback"`, failure line `extra.event == "claim_check_failed"`, `claim_check.passed is False`), `test_fallback_hides_agent_claims`, `test_model_summary_kept_when_valid`, `test_first_run_and_rerun_match`, `test_report_json_top_level_fields`, `test_report_json_validates_schema`, `test_untrusted_text_escaped` (`<script>`, `|`, newline, `[x](http://…)`, `[ev-…]`, backticks), `test_summary_with_brackets_rejected`, `test_report_schema_rejects_missing_and_extra_fields`, `test_claude_route_argv_env_and_is_error`, `test_memory_ignores_env_module`, `test_cli_writes_report_files`. FAIL → implement → PASS → commit.

### Task 4: Goldens, live sample, docs, reviews, PR

**Files:** goldens `postmortem/tests/fixtures/golden/{tier0-fix,tier1-fix,two-fault-ask-human,human-input}/run/` + `expected.md` (synthetic, contract-shaped; regen `REPORT_REGEN=1`); `postmortem/README.md`; `docs/platform/requests.md` (Sid: approval-page link, Skeptic/router run-log fields; Abhinav: memory API).
- [ ] Golden equality for all four; timeline UTC ordering tests kept; `make test`, `make lint` green.
- [ ] Live sample: `make e2e FAULT=<train oom variant> AGENT=mock EVIDENCE=mock`, then `make report RUN=<run_id> NO_LLM=1`; assert with a script that report.md, report.json and the run's `report*` run-log lines do not contain the variant string; copy to `docs/examples/report-live/`.
- [ ] Reviews (`requesting-code-review`, `codex-review:code`), fix, push `anish/report`, PR into `main` stacked on #20, listing the two open blockers.

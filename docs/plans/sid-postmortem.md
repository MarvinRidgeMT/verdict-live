# ADD-08 Postmortem + merged timeline: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (native, one reviewer at the end) — tasks share one data model, so a single context is cheaper than per-task subagents. Steps use `- [ ]`.

**Goal:** `python -m postmortem --run-dir runs/<incident_id>` writes `postmortem.md` + `postmortem.json` from the run folder, every factual sentence citing an evidence id, with one merged UTC timeline.

**Architecture:** New package `postmortem/` (Sid's area). `load` reads the run folder, `cite` gives every source document a run-log evidence id, `timeline` merges four sources, `build` fills the 8 sections from evidence (code only; the summary has an optional model writer), `render` makes Markdown + JSON, `citations` refuses to write if a sentence in Summary or sections 2–5 lacks a known id, `memory` hands `postmortem.json` to the incident memory API.

**Tech stack:** Python 3.12, stdlib dataclasses, jsonschema (already a dep), anthropic (already a dep, optional path only), pytest.

**Spec:** `~/Downloads/08-postmortem-timeline.md` (ADD-08). Inputs: `contracts/*.schema.json`, `integration/schemas/evidence.schema.json` (anish/integration), `contracts/apply.schema.json` (anish/verify), ADD-01 `human_evidence.json` (draft, not on any branch yet).

## Global constraints
- All times UTC ISO 8601 with `Z`; a timestamp without an offset is an input error, not "assume UTC".
- No invented times or numbers: anything not in the inputs renders as `unknown`.
- Every sentence in Summary and sections 2–5 cites `[ev-<12 hex>]`, and the id exists in `runlog.jsonl`; otherwise exit 1, nothing written.
- Opaque ids only (`verdict_common.ids.new_id("ev")`); never read `faults/ground_truth/`, `faults/heldout/`, `faults/.runs/`, `results/`.
- Every tool/model call that matters writes a run-log line via `append_runlog` (components `postmortem.source`, `postmortem.write`, `postmortem.memory`).
- Don't edit Anish's or Abhinav's directories; cross-owner needs go in `docs/platform/requests.md`.

## Missing upstream pieces (decided defaults)
| Piece | Status 2026-12-01 | What this plan does |
|---|---|---|
| Sid's agent / cited report | not on any branch | consume `verdict.json` (its `claims` are the cited report) |
| ADD-01 `human_evidence.json` | not built | consume a pinned subset (below), optional file |
| Incident memory API (Abhinav) | not built | call `$VERDICT_MEMORY_API` (`module:function`, default `sie.memory:add_incident`); if missing, queue to `runs/memory_pending.jsonl` and say so |
| Approval page (Sid) | not built | `postmortem.link_for(incident_id)` + request note; no page change possible |
| ADD-06 signatures / ADD-02 durable+scope | not built | optional fields: `signature OK` / `signature INVALID` / `unsigned` / `not checked`; durable/scope `unknown` when absent |

Pinned `human_evidence.json` subset (sent to Abhinav as a request): `timeline[]: {ts, source: human|alert|agent, text, evidence_id, channel?: chat|voice|screenshot, claim_ids?: [ev]}`; `claims[]: {evidence_id, kind, quote, check: {status: confirmed|contradicted|unverifiable}}`. Only `source == "human"` timeline rows are used (alerts come from `incident.json`).

## Review focus
1. Alerts with `ends_at: null` and duplicate alerts across `incident.json` and human timeline → no duplicate rows, end time `unknown` unless verify passed.
2. Timestamps with `+05:30` offsets or no `Z` from human input → converted to UTC, or rejected if naive.
3. `apply.json` absent (ask_human, no fix) → Resolution says no fix was applied, cited to the verdict.
4. Run log with a line for another incident id → ignored.
5. Rerunning the CLI on the same folder → same `postmortem.json` (except `generated_at`), no duplicate `postmortem.source` lines.

---

### Task 1: Load + cite + timeline
**Files:** create `postmortem/__init__.py`, `postmortem/load.py`, `postmortem/cite.py`, `postmortem/timeline.py`; tests `postmortem/tests/test_load.py`, `test_timeline.py`, fixtures `postmortem/tests/fixtures/example/` (copied from `contracts/examples/`, one incident id).
**Produces:**
- `load.RunBundle` (frozen dataclass): `run_dir, incident, verdict, runlog: list[dict]` (only this incident's lines, each with `line_no`), `evidence|None, apply|None, verify|None, human|None, approval|None`. `load.load_run(run_dir: Path) -> RunBundle`; raises `load.RunInputError` when incident/verdict/runlog missing or schema-invalid.
- `load.parse_utc(ts: str) -> datetime` (aware UTC; `ValueError` on naive), `load.iso(dt) -> str` (`...sssZ`).
- `cite.source_evidence(bundle, doc: str) -> str`: run-log line `component=postmortem.source, tool=read.<doc>, tier=platform`, `extra.sha256` of the file; reuses an existing line with same tool+sha256.
- `timeline.TimelineRow(ts: datetime, source: str, text: str, evidence_id: str, check: str|None)`; `timeline.build_timeline(bundle) -> list[TimelineRow]`: alerts (start, and end if set) cite `source_evidence(...,"incident")` or a matching `alert.*` evidence fact; human rows from `human`; agent rows from run-log lines (component not `verify*`/`postmortem*`); gate refusals = `component` starts with `gate` and `ok == false`; approval row from approval record; verify rows from `verify.run` / `verify.apply_and_check` / `verify.undo` lines. Sort by (ts, source order alert<human<agent<gate<approval<verify).
- [ ] Tests first: loader rejects missing verdict and naive timestamps; offset `+05:30` → UTC; rows sorted; human claim row shows `contradicted`; foreign-incident run-log line ignored; source line reused on rerun. Run `uv run pytest postmortem -q` (FAIL), implement, PASS, commit `feat(postmortem): load run folder and merge timeline`.

### Task 2: Build sections + citation check + render
**Files:** create `postmortem/model.py`, `postmortem/build.py`, `postmortem/followups.py`, `postmortem/citations.py`, `postmortem/render.py`; tests `test_build.py`, `test_citations.py`, `test_render.py`.
**Produces:** `model.Fact(text: str, evidence_ids: tuple[str, ...])`; `model.Postmortem` with `incident_id, generated_at, summary: list[Fact], impact, timeline, root_cause, resolution, went_well, went_badly: list[Fact]`, `diff: str|None`, `follow_ups: list[Fact]` (text starts `Suggestion:`), `evidence_index: list[{evidence_id, tool, component, line_no}]`. `build.build_postmortem(bundle, summary_writer=template_summary) -> Postmortem`. `render.to_markdown(pm) -> str`, `render.to_json(pm) -> dict`. `citations.check(markdown: str, known_ids: set[str]) -> list[str]` (problems; empty = OK) over Summary + sections 2–5: table rows and prose sentences need ≥1 id, ids must be known, sentences containing `unknown` exempt, fenced code skipped. `CitationError`.
Rules pinned: impact peaks from evidence facts `metric.error_rate` / `metric.latency_p95` (else `unknown`); end = verify `ended` only if apply outcome `verified`; frontier tokens/cost = sum over run-log lines with `tier == "1"` and `model` set; follow-ups map every `faults/causes.yaml` label (OOM → memory alert at 80% of limit) plus drift (`drift_free` failed or a refusal mentioning drift) → Git-only changes.
- [ ] Tests first: a sentence without an id fails; an unknown id fails; `unknown` sentence passes; >1 cause says so and shows the human decision; missing apply → "no fix applied"; follow-up tagged `Suggestion:`. Implement, PASS, commit.

### Task 3: CLI, memory, approval link, schema
**Files:** `postmortem/__main__.py`, `postmortem/memory.py`, `postmortem/summary_llm.py` (optional model writer, `VERDICT_POSTMORTEM_LLM=1`, logs `postmortem.write`; output rejected → template), `contracts/postmortem.schema.json` + `contracts/examples/postmortem.example.json` (DRAFT), `postmortem/postmortem.mk` included from `Makefile` (`make postmortem RUN_DIR=...`), `pyproject.toml` packages + testpaths, `docs/platform/requests.md` notes (Abhinav: human_evidence subset + memory API; Sid: approval-page link).
**Produces:** CLI exit 0 ok, 1 citation failure, 2 input error; `memory.write_memory(pm_json: dict, run_dir: Path) -> str` (`"api"` or `"queued"`); `postmortem.link_for(incident_id) -> str`.
- [ ] Tests first: CLI writes both files; citation failure writes nothing and exits 1; memory falls back to queue with a run-log line; postmortem.json validates against its schema. Commit.

### Task 4: Golden tests + live run
- [ ] Record one live train incident (mock evidence/agent from anish/integration, real faults/incident/verify) under `scripts/with-cluster-lock`; copy its `runs/<id>/` to `postmortem/tests/fixtures/live-oom/`. Second fixture = same folder + a contract `human_evidence.json` (marked synthetic until ADD-01 fixtures exist).
- [ ] Golden: `postmortem.md` for both fixtures equal checked-in files (with `generated_at` pinned). Run `make test`, `make lint`.
- [ ] Review (requesting-code-review, then codex-review:code), fix, push `sid/postmortem`, open PR.

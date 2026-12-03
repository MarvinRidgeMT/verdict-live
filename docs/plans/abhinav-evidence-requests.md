# Plan: evidence run-log lines + open requests to Abhinav

Owner: Abhinav · branch `abhinav/evidence-requests`, cut from `abhinav/evidence-live` (PR #58,
on #55). No cluster on this machine. SIE spend: none expected (cached calls, fake client).

## Task 1: run-log lines the eval can score (requests.md row "SIE run-log lines", P5)

What the eval parses (`eval/verdict_eval/score.py runlog_cost`, `docs/eval/sut-contract.md`):
every line whose `component` starts with `sie.` is one SIE call (its `cost_usd` summed into
`sie_cost_usd`); any `sie.*` line in a `VERDICT_SIE=off` run marks it *contaminated*; any other
line with `model` set is priced as a **frontier** call (a model with no price stops scoring).
Fallbacks: `component: fallback.<stage>`, `model: null`, `cost_usd: 0`.

Today (pipeline on `docs/examples/oom-train`, with a run log):

| run | components |
|---|---|
| `VERDICT_SIE=off` | `evidence.rules` x25 (one per fact); no `fallback.*` |
| SIE on (cached) | `sie.evidence` x26 (one per fact, cost 0) + `sie.<job>` per uncached call |
| SIE on, decide off | same as on; no `fallback.decide` |

Gaps: (1) fact lines are `sie.*` with SIE on, so the eval counts 26 fake SIE calls; renaming them
alone would break scoring, because `log.entities` / `class.decide` fact lines carry an SIE model
name and would be priced as frontier calls. (2) No `fallback.<stage>` lines, off or on.

Fix (tests first, fake client, checked with the eval's own `runlog_cost`):
- Fact lines: `component: evidence`, `model: null` in both modes (only `sie.<job>` lines are
  model calls).
- `sie.log_fallback(stage, reason)` writes `fallback.<stage>` through the same run context as
  `sie.<job>` lines. Logged only where SIE would have been called: `extract` (error lines
  present), `decide`, `classify`, `rerank` (runbook search), `memory` (index has candidates),
  `group` (firing alerts). Off: one line per such stage. On: one line per stage that fell back
  (error, refused, budget, job turned off). `--no-runlog`: none.
- `docs/evidence/README.md`: the `cost_usd` basis (credits x $0.00001; else reported tokens x
  `prices.yaml`; else ceil(chars/4) estimated; decide reports no credits; cache hits cost $0 and
  write no line) and the `sie.<job>` / `fallback.<stage>` names.
- Conformal target: `evidence/conformal.py` fits with `alpha=0.1`, i.e. 0.90.

Not changed, reported: `guard/` logs `sie.guard` with `cost_usd` fixed at 0 (hosted price not
wired); the agent's gate never calls the guard with SIE off, so no contamination.

## Task 2: human_evidence.json (row 87, ADD-01): skipped (decided with Abhinav)

No spec says who writes it and its input (`runs/<incident_id>/human/`) has no producer yet.
Leave row 87's human part open with that note; file one request to Anish (cc Sid) for the ADD-01
spec, who writes `human/thread.jsonl` / `transcript.json` and when, and confirmation that
`human_evidence.json` is written before the agent runs, next to evidence.json.

Answered by Anish (2026-12-02): the spec is `claude/add-prompts/01-messy-input-lane.md` (path as Anish gave it; not on any branch visible here yet); a person drops the files into `runs/<incident>/human/` via a future `python -m evidence.human attach <incident> <files…>` (plus `manifest.json` with SHA-256s, in `evidence/`). ADD-01 is **on hold**: not built.

## Task 3: close requests addressed to Abhinav

- P8 `SIE_API_KEY`; P11 commands (`integration/config.yaml` real cmd + run on the example);
  ADD-06 hash chain (only `append_runlog` writes run logs in evidence/ and guard/;
  `make audit-verify RUN=...` on fresh on/off runs). Shared rows ("Sid, Abhinav"): close
  Abhinav's part only.
- S0 contract v1.0 (two rows): our `class.decide` has subject `Incident` and no `score`, but the
  contract example and Tier 0 routing (`agent/tier0/facts.py decide_score`) read it by the
  target Deployment with a `score`, so today the agent never sees it. Fix: subject = top cause's
  Deployment, `score` = confidence in the label (act: top cause p; escalate by veto: the vetoing
  answer's P; escalate by rule: 1 - top p). Then close.
- Incident schema vs producers (Anish): draft a reply (evidence reads Event `count`, alert
  `severity`; never Event timestamps or `endsAt`); ask Abhinav before marking it agreed.
- Update "SIE run-log lines" and row 87 after Tasks 1 and 2.

## Done when

`uv run pytest -q evidence guard` passes; `make lint` passes; no new failures vs
`abhinav/evidence-live` in `make test` (by test id, `VERDICT_SIE=off`); PR into main built on #58
and #55, label `ready-to-integrate`.

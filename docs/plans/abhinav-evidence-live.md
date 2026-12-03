# Plan: evidence pipeline live check (A1–A5) + S4 requests

Owner: Abhinav · branch `abhinav/evidence-live` (cut from `abhinav/sie-core`, PR #55, not yet merged).
Budget: under $0.50 of SIE spend. No cluster, no kubectl on this machine.

## Part 1: live check on `docs/examples/oom-train/incident.json`

1. `make evidence-decide-test`: do the questions in `evidence/decide_questions.yaml` get sensible
   answers in the shape A0 found (`noul` = P(yes), see `docs/evidence/sie-smoke.md`)?
2. `make evidence-try` (SIE on) vs `make evidence-try-off` (rules only): validate both against
   `contracts/evidence.schema.json`; compare facts, `class.fault_cause`, `class.decide`, runbook
   hits, groups, `sie_cost_usd_est`; check every fact's `evidence_id` has a run-log line.
   Also one cold run (empty `VERDICT_SIE_CACHE`) for the true per-incident cost.
3. Every SIE step that failed or fell back: find the cause, fix it in `evidence/`, unit test with
   the fake client (test first).
4. Write `docs/evidence/live-check.md`. Calibration needs `data/history` from the cluster: blocked,
   not faked.

Found so far (first live run):

| step | what happened | cause | fix |
|---|---|---|---|
| decide | every call fails, route falls back to rules silently | state is ~2,100 chars; GLiNER2.5-Decide reads 512 tokens and the questions take 174, so `system_one` (`overflow_policy: error`, set by the SDK) refuses with `RequestError code=INPUT_TOO_LONG` | compact, deduplicated state (templates appear once, no derived entity lines, highest-signal facts first) under a char budget; `sie.SieInputTooLong` for that error code; one retry with a halved state; the fallback reason goes to `extra.notes` |
| extract | SIE entities replace the rule entities and lose `grpc_code=Unavailable` / `connection refused` on the frontend line | snake_case labels (`error_message`) read worse than natural ones, and SIE output overwrites rules | send natural-language labels and map them back; merge SIE with rule entities (dedupe by label + text), so SIE can add but never remove |

## Part 2: requests from S4 (ADD-08) in `docs/platform/requests.md`

5. Memory API (row 88), decided with Abhinav: **no `sie` package**. Add
   `evidence.memory.add_incident(report_json)` (upsert by `incident_id`) and
   `evidence.memory.load_pending(path)` + `make evidence-memory-load` (loads
   `runs/memory_pending.jsonl` once; idempotent because it upserts; the queue file is left alone).
   Runtime entries go to their own store (`.cache/evidence/memory-incidents.json`), not the
   train-only `memory.json` that `make evidence-calibrate` rewrites, and `lookup()` does not read
   them yet (held-out runs must not see each other). Store only opaque id, cause, service and a
   short signature. File a request to Anish: change `API` in `postmortem/memory.py` to
   `evidence.memory:add_incident`, and pin `_resolve` to None in `postmortem/tests` (4 tests in
   `test_cli.py` assume no API is installed; checked with a throwaway stub). Fallback if no answer
   by Dec 5: thin `sie/memory.py` shim.
6. `metric.error_rate` / `metric.latency_p95` (row 87, metrics part): the incident snapshot has no
   metrics (`contracts/incident.schema.json` is closed and has no such field; only an alert's
   text and one trace duration). So no facts from rules; file a request to Anish naming the
   missing fields, units, aggregation and source series (`docs/platform/metrics.md`).

## Done when

`UV_NO_SYNC=1 uv run pytest -q evidence guard` passes; `make lint` passes; no new failures in
`make test` vs the base branch (both runs with `VERDICT_SIE=off`, so no billed calls); live-check.md
written; PR into main from `abhinav/evidence-live`, built on PR #55, label `ready-to-integrate`.

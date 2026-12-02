# Plan: `abhinav/sie-core` (A0 — SIE client + smoke test of every model)

Owner: Abhinav. Spec: A0 in START-HERE (approved; no brainstorming).

## Starting point (main @ 39a63f0, 2026-12-02)

Most of A0 is already on main from commit `acc0e25` ("A0-A5 evidence pipeline"):
`evidence/{sie,config,smoke}.py`, `models.yaml`, `prices.yaml`, cache + ledger + budget guard +
`VERDICT_SIE=off` + run-log lines, `make sie-smoke` / `make sie-cost`, and unit tests in
`evidence/tests/test_sie.py`. `sie-sdk` is already a dependency (marker `python >= 3.12`),
and `evidence` is already in pytest `testpaths`. PR #26 (guard) is merged.

What is missing:

1. No model has been called live: every job in `models.yaml` is `verified: false`.
2. Ids/call types that disagree with the current docs (checked 2026-12-02):
   - `sparse_alt`: docs id is `prithivida/Splade_PP_en_v2`, not the bare name.
   - `relex` needs `options.relation_labels`; `guard` needs `options.classification_task`.
     `sie.extract()` cannot pass `options`.
   - `guard_second` (Qwen3Guard-Gen-4B) is served through chat completions, not `generate`.
3. Smoke test has no cold-start / warm-median timings, no output shapes, no `sie-smoke.md`.
4. Missing unit tests: the API key never reaches the ledger, cache, run log or output;
   one live `encode` returning 1024 dims.

## Tasks

1. Tests first (`evidence/tests/test_sie.py`, `test_smoke.py`): `extract(options=...)` passed
   through and part of the cache key; `chat()` returns the message text and counts
   `prompt_tokens`; key never written anywhere; smoke report rendering with the fake client;
   live encode (marked `live`, skipped without a key).
2. `evidence/sie.py`: `extract(..., options=)`, new `chat()` call type, `prompt_tokens` usage.
3. `evidence/models.yaml`: fix ids/call types above, add `docs` URL and documented `args` per job.
4. `evidence/smoke.py`: `report` command — per job one cold call + 3 warm calls (distinct
   Kubernetes-flavoured texts so nothing is cached), output shape, example output, estimated
   cost, a hard `--max-usd` stop (default 0.50); writes `docs/evidence/sie-smoke.json` and the
   generated part of `docs/evidence/sie-smoke.md`. `make sie-smoke-report`.
5. Run it live; fix ids that fail; set `verified: true` for those that pass.
6. Write the hand-written part of `sie-smoke.md`: how Decide and the guards are called and
   what they return (A1 and A6 depend on it).
7. `docs/platform/requests.md`: Intel-Mac `cryptography` wheel request.
8. `make test`, `make lint`; PR into `main`, label `ready-to-integrate`.

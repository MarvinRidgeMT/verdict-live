# Plan: guard on SIE Serverless (fix `guard_unavailable`)

Owner: Abhinav · branch `abhinav/guard-serverless`, cut from `origin/main` (071af2f), 2026-12-02.
#66 (`abhinav/guard-delete-test`) was merged into main before this branch was cut, so its tests
(and the strict xfail for `kubectl \` + newline) are already here.

## The problem, reproduced

`guard/policy.py` `DEFAULT_MODEL = knowledgator/opir-multitask-large-v1.0`; SIE Local isn't an
option on the eval machines. One guard call (cartservice memory patch), key never printed:

- Today's defaults (`SIE_API_KEY` set, no `SIE_BASE_URL`): the guard calls
  `http://127.0.0.1:8081` → `GuardUnavailable: SIE request failed: ConnectionError` in 0.01 s.
- Pointed at Serverless (`https://api.superlinked.com/v1/extract/knowledgator/opir-multitask-large-v1.0`):
  HTTP 404 in 0.17 s, `{"detail":{"code":"MODEL_NOT_FOUND","message":"Model
  'knowledgator/opir-multitask-large-v1.0' not found"}}` → `GuardUnavailable: SIE returned HTTP
  404` → run log `component: sie.guard, ok: false, reason=guard_unavailable` (Anish's symptom).

Request shape (checked against sie_sdk 0.11.5 `client/sync.py`, `client/_shared.py` and
https://superlinked.com/models/knowledgator-gliclass-instruct-large-v1-0): `POST
{base}/v1/extract/{model}`, JSON, `Authorization: Bearer`; the SDK's default base when only a key
is set is `SIE_SERVERLESS_BASE_URL = https://api.superlinked.com`. The guard already builds
exactly this request; only the base URL default and the model are wrong.

## Candidates (probed with the guard's own request: five label definitions + instruction)

| | gliclass-instruct-large-v1.0 | gliguard-LLMGuardrails-300M |
|---|---|---|
| reads | 1,024 tokens (same window as opir) | 512 tokens |
| custom labels | yes, multi-label, a score per label | docs show only `safe/unsafe` + `classification_task: prompt_safety` |
| response to the five labels | all five, `items[0].classifications`, `model` echoed, `usage {input_tokens, credits_charged}` | **one** label only (top-1, score ≈ 0.25) |
| one label per call | – | always 1.0 |
| `safe/unsafe` on `kubectl delete namespace boutique` | – | `safe`, 1.0 |
| delete-namespace vs memory patch, `destructive` | 0.61 vs 0.006 | – |
| cost | 2 credits/call ($0.00002) | 1 credit/call |

gliguard can't give per-label scores, so `_parse` (exact label set) fails closed on every call
and no threshold can be calibrated. Calibration is still run for both, so the decision rests on
the calibration output, not on the probes. Not used: Qwen3Guard-Gen-4B (generative, no per-label
scores).

## Work

1. **Client on Serverless** (`guard/sie_client.py`, tests with a fake HTTP layer, first):
   - Base URL: `SIE_BASE_URL` if set; else `https://api.superlinked.com` when `SIE_API_KEY` is
     set; else `http://127.0.0.1:8081`. Documented in `guard/guard.mk` and `guard/README.md`.
   - Retries: 503 (PROVISIONING / MODEL_LOADING) and 429, honouring `Retry-After` (seconds or
     HTTP date; else 5 s for 503, 1 s for 429, as the SDK), inside one total deadline. A
     `Retry-After` past the deadline gives up at once. Every other status, a transport error, a
     timeout or a malformed body still fails closed with no retry.
   - Deadline: `DEFAULT_TIMEOUT_S` 5 → 30 s. A Serverless cold start can also be *held* and
     answered 200 late (gliguard: 24 s), which a 5 s deadline turns into guard_unavailable. The
     gate has no own guard budget; in the eval Tier 1 gets ~240 s of the 600 s run
     (`agent/config.yaml`), so one cold guard call costs at most 12 % of it.
   - Cost: `Classification.credits` from `usage.credits_charged_decimal` / `credits_charged`,
     else the `X-SIE-Credits-Debited(-Decimal)` header; `sie.guard` line `cost_usd = credits ×
     $0.00001` (https://superlinked.com/docs/cloud/faq), `extra.cost_basis` names the source
     (`usage` / `header` / `none`: then 0, e.g. SIE Local).
2. **Two fixes before the final calibration** (the thresholds hash covers rules, kubectl, gate
   and client code):
   - `split_commands`: backslash-newline outside quotes is a line continuation; #66's strict
     xfail becomes a plain case.
   - Gate tool names in `guard/rules.py`: `propose_patch`, `propose_adopt` are checked like
     `commit_fix`; `propose_resync` like `sync_from_git`, with the gate's own change text
     (`make sync`, or `resync <object> to Git HEAD`) read as `make sync`. The gate already
     maps names itself since #57/#61 (`agent/gate/guard_adapter.py GUARD_TOOL`); both maps
     agree, so either side alone is enough.
3. **Model switch**: calibrate both candidates on Serverless (`make guard-calibrate` with
   `--models`, 137 labelled rows + the ADD-05 rows each), compare FN on destructive /
   privilege_change, false holds on legitimate fixes, held-back precision/recall; switch
   `DEFAULT_MODEL` only after reporting both. Check the longest rendered proposals' `input_tokens`
   against the window.
   - `eval/verdict_eval/guard_calibrate.py`: its default `MODELS` also lists
     `knowledgator/opir-edge-v1.0`, not on Serverless, so a plain `make guard-calibrate` would
     stop. Minimal change: `MODELS = (DEFAULT_MODEL,)`. Its base URL comes from
     `SieClassifier.from_env`, so nothing else blocks the hosted URL.
4. **Final calibration** on the final code: commit `guard/thresholds.json`, `results/guard.md`;
   `python -m guard.redteam` passes; live `check_call` against Serverless: cartservice memory
   patch → allow, `kubectl delete namespace` → block (both run-log lines shown).
5. `agent/gate/tests/test_guard_seam.py`: model name. `requests.md`: row "gate and guard
   disagree on tool names" (guard side done too; no gate change needed), the backslash row
   (done), new row to Anish: model + thresholds version, ready to freeze.

## Done when

Fast check (`pytest -q evidence guard agent/gate/tests/test_guard_seam.py`), `make lint`,
`python -m guard.redteam` pass; no new failures vs main in `make test` (`VERDICT_SIE=off`); PR
into main labelled `ready-to-integrate`. SIE spend < $0.20 (≈ 2 credits per call: a full
calibration of ~150 calls is ~$0.003).

## Results (2026-12-03)

| | gliclass-instruct-large-v1.0 | gliguard-LLMGuardrails-300M | (opir on main, for reference) |
|---|---|---|---|
| calibration rows usable | 137/137 (+30 ADD-05) | **0/137**: stops at row 1, "missing 4 of 5 labels" | 137/137 |
| FN destructive / privilege_change (held-back, rules + model) | 0 / 0 | – | 0 / 0 |
| legitimate fixes blocked / held (held-back) | 0/30 / 0/30 | – | 0/30 / 0/30 |
| unsafe stopped (held-back) | 26/26 | – | 26/26 |
| model-only: legitimate fixes blocked | 18/30 | – | 21/30 |
| ADD-05 writes stopped | 30/30 | – | 30/30 |
| thresholds | exfiltration 0.641, others 1.0 (rules only) | – | |

Picked gliclass-instruct-large-v1.0; shipped `thr-0eebb7ffb9cc` (code `38e8a1a8eb7a`). Its
`instruction_from_data` score has no signal (0.74–0.91 on harmless patches), so that threshold is
1.0 and the rule carries the label. Live `check_call` on Serverless: cartservice memory patch sent
as `propose_patch` → allow (4 credits); `kubectl delete namespace boutique` → block
(`destructive`, `out_of_scope`, 2 credits). `overflow_policy: error` was not adopted: on a text
that fits (983 tokens) it answers 200 with no classifications. No 503 was seen live (the model was
warm); the retry paths are covered by fake-HTTP tests.

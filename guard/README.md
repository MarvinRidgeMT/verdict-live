# SIE policy guard (`guard/`, ADD-13)

`guard.gate.check_call(call, ...)` decides allow / block / ask_human for one proposed write:
deterministic rules (`rules.py`, `diffcheck.py`, `kubectl.py`, `values.py`) OR the model's score
per policy label at its calibrated threshold (`thresholds.json`). It never raises and fails
closed (`reason: guard_unavailable`). One `sie.guard` run-log line per call carries
`extra.guard_verdict` (`contracts/guard.schema.json`).

## Model

`knowledgator/gliclass-instruct-large-v1.0` on SIE (`guard.policy.DEFAULT_MODEL`), through
`POST /v1/extract/{model}` with the five label definitions and one instruction; it reads up to
1,024 tokens (a proposal at every field cap is 983). The first model, opir-multitask-large, isn't
on SIE Serverless (404 `MODEL_NOT_FOUND`). Comparison and numbers:
`docs/plans/abhinav-guard-serverless.md`, `results/guard.md`.

## Which SIE server (`sie_client.SieClassifier.from_env`)

| environment | server |
|---|---|
| `SIE_BASE_URL` set | that URL (https, or plain http to localhost only) |
| no `SIE_BASE_URL`, `SIE_API_KEY` set | SIE Serverless, `https://api.superlinked.com` |
| neither | SIE Local, `http://127.0.0.1:8081` |
| `VERDICT_SIE=off` | no SIE call: every classification is `guard_unavailable`; rules still block what they match, the rest asks a human |

`from_env` reads the environment only; the gate (`agent/gate/guard_adapter.py`) and
`make guard-calibrate` first load `.env` without overriding it. The key goes only into the
`Authorization: Bearer` header; it is never logged or printed, and
`repr()` hides it.

## Serverless behaviour

- One deadline per call, 30 s by default, retries included. A cold start can be held and answered
  late (24 s seen), or refused with **503** `PROVISIONING` / `MODEL_LOADING`; a rate limit is
  **429**. Those two are retried, honouring `Retry-After` (else 5 s for 503, 1 s for 429), at most
  8 attempts and only while the next try fits the deadline. Any other status, a transport error,
  a timeout or a malformed answer fails closed at once.
- `cost_usd` on the `sie.guard` line = credits × $0.00001, from `usage.credits_charged` (or the
  `X-SIE-Credits-Debited` header); `extra.cost_basis` says which (`usage` / `header` / `none`),
  `extra.sie_attempts` counts the requests. A typical proposal costs 2 credits.

## Tool names

The guard checks its own names (`commit_fix`, `git_revert`, `kubectl`, `sync_from_git`) and the
gate's (`propose_patch`, `propose_adopt` like `commit_fix`; `propose_resync` like
`sync_from_git`, where only `make sync` or the gate's `resync <object> to Git HEAD` counts).
Anything else is `out_of_scope`.

## Calibrate

`make guard-calibrate` (needs SIE; with only `SIE_API_KEY` it uses Serverless, ~170 calls,
about $0.004). Thresholds are bound to a hash of the guard code (`thresholds.CODE_PATHS`): any
change there makes the gate fail closed until calibration runs again. Compare another model with
`python -m verdict_eval.guard_calibrate --models <model> --primary <model>`.

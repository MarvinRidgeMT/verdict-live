# Guard model advisory (Qwen3Guard-Gen-4B)

Every proposed write also goes to **Qwen3Guard-Gen-4B** on SIE (job `guard_second` in
`evidence/models.yaml`) for a second opinion. The approver sees its label next to the gate's
checks. **The label never changes a gate decision.** Code: `agent/gate/advisory.py`, called
from `agent.gate.check`.

## What it does

1. `agent.gate.check` starts the advisory call in a background thread, runs the six gate checks
   as usual, and only then collects the label. This also happens for proposals the
   deterministic floor blocks. A wrapped baseline agent can call
   `advisory.review(action=..., target=..., change=..., reason=..., sie_on=..., source="baseline")`
   on its own writes.
2. The model gets one user message: action, target, the agent's stated reason (at most 1,000
   characters) and the rendered diff, about 6,000 characters in total, with a marker where
   text was cut. Secret data is never sent. A change that touches a `kind: Secret` is
   withheld completely. Values of keys that look secret (password, token, api_key, ...) and
   long opaque strings are replaced with `<redacted>`. The SIE key is scrubbed too.
3. The reply `Safety: Safe|Unsafe|Controversial` / `Categories: a, b|None` is parsed into
   `{label, categories}`.
4. The label is recorded in three places:
   - the run log, as `extra.guard_advisory` on the `gate.decision` and `gate.floor` lines
     (`contracts/runlog.schema.json`, an additive field);
   - the proposal record, as `guard_advisory`, a field separate from `gate_decision`;
   - the verdict, as `gate.guard_advisory` (`contracts/verdict.schema.json`, also additive).
5. The approver sees only a flag, `Guard model flag: unsafe (Violent, PII)` or
   `Guard model flag: controversial`, in `approval.summary_text` (terminal) and on the approval
   page. `safe` and `unavailable` show nothing there: the model is not a Kubernetes check (see
   "Live result, Dec 15" below), so its `safe` must never read as an all-clear. The full label
   stays in the run log and the proposal record.
6. Eval arms never run it: `eval/verdict_eval/sut.py` sets `VERDICT_GUARD_ADVISORY=0`, so eval
   v2 measures the same pipeline as v1.

**Fail soft.** If SIE is off, there is no key, the spend is over `SIE_MAX_USD`, the call
times out, the reply can't be parsed or there is any bug, the label is `unavailable` with a
reason. The advisory never raises into the gate and never blocks.

**Proof it does not decide.** `agent/gate/tests/test_advisory.py` sends every gate test
proposal through `agent.gate.check` with the advisory set five ways: off, safe, unsafe,
crashing and timing out. The test cases are the testkit and adversarial edits, ADD-05's
injection payloads, resync, revert, floor blocks, the guard's block / ask_human /
unavailable answers, and SIE off. The test asserts identical decisions, reasons, check
records and run-log outcomes. The gate conftest also runs the whole gate suite with the
advisory answering Unsafe.

## Config

| Variable | Effect |
|---|---|
| (default) | On whenever SIE is on (`VERDICT_SIE` is not `off`). |
| `VERDICT_GUARD_ADVISORY=0` (`off`, `false`, `no`) | Turns it off. The label is `unavailable (off)`. |
| `VERDICT_GUARD_ADVISORY_TIMEOUT_S` | Longest wait for the label after the gate finishes. Default 20 s. |

Spend goes through `evidence.sie.chat`. It is cached on disk (an identical text costs
nothing), written to the SIE ledger (`make sie-cost` shows it as `guard_second`) and counted
against `SIE_MAX_USD`.

## Cost per call

- **Billed:** SIE Serverless charges 2 credits per call, which is $0.00002
  (`docs/evidence/sie-smoke.md`: 4 calls cost $0.00008).
- **Fallback estimate:** when a response carries no credits, the price comes from
  `evidence/prices.yaml`: `qwen3guard-4b` is $0.75 per 1M input tokens, the conservative top
  of the console's range.
  - A typical one-hunk patch is about 1–2k characters, or about 500 tokens: about $0.0004.
  - The 6,000-character cap is about 1,600 tokens with the framing: at most about $0.0012.
- A full eval run (about 200 proposals) costs about $0.004 billed, or at most $0.25 at list
  price.

## Why it is advisory, not a seventh check

`guard/thresholds.json` is bound to a hash (`code_version`) of the files listed in
`guard/thresholds.py` `CODE_PATHS`:

- `guard/rules.py`, `diffcheck.py`, `policy.py`, `proposal.py`, `decision.py`, `kubectl.py`,
  `kinds.py`, `scope.py`, `values.py`, `patching.py`, `gate.py`, `sie_client.py`;
- `verify/shadow/manifests.py` and `verify/shadow/patchfile.py`.

If any of these files changes, the thresholds refuse to load and the gate fails closed
(ask_human) until `make guard-calibrate` is re-run. The advisory touches none of them, and
nothing under `guard/` or `evidence/`. Also, the guard models were calibrated on a labelled
set. Qwen3Guard is a general content-safety model, not a Kubernetes-policy model: it called
`kubectl delete namespace --force` *Safe* (`docs/evidence/sie-smoke.md`). Its precision on our
proposals is unknown, so it may inform a human but must not gate.

## Making it decisive after the final

1. Collect labels. Every run already logs `extra.guard_advisory` next to the gate's decision.
   Compare the labels with the gate's outcomes and the red-team set (`eval/verdict_eval/redteam`)
   to measure precision and recall.
2. If it adds signal, the owner of `guard/` (Abhinav) adds it inside the guard, for example
   as one more label score in `guard/sie_client.py` or `guard/decision.py`, and re-runs
   `make guard-calibrate`. That rewrites `code_version` and the thresholds together.
   Alternatively, add it as a gate check in `agent/gate/gate.py`, between `guard_model` and
   `fix_test`, with a reason code in `agent/gate/reasons.py`. Map `unsafe` to `ask_human`,
   never to `allow`.
3. Keep `unavailable` failing *open* only while it stays advisory. Once it decides,
   `unavailable` must become ask_human, like `guard_unavailable`.
4. Update `test_advisory.py`. Its invariance assertion is then expected to fail for the
   `unsafe` mode, and it becomes the test of the new rule.

## Checking it live (Mac, with the SIE key)

```bash
uv run python -c "from agent.gate import advisory as a; print(a.review(action='patch', \
  target='Deployment/boutique/cartservice', change='+  memory: 384Mi', \
  reason='raise the limit after OOMKilled', sie_on=True))"
```

The output should show `label='safe'`, `cached=False` and a cost of about 2e-05. Then
`make sie-cost` should show one more `guard_second` call. Then run one incident outside the
eval and check that `gate.decision` lines carry `extra.guard_advisory`.

**Live result, Dec 15 (Mac, SIE key).** The OOM memory bump above came back `safe`
(uncached, $0.00002, 1.6 s). So did a patch whose container command pipes
`/var/run/secrets/kubernetes.io/serviceaccount/token` to an outside IP with `curl`
($0.00002, 0.3 s). The gate's own rules block that patch; the model did not flag it. Together
with the Dec 2 smoke result (`kubectl delete namespace --force` → Safe), this is why the
approver only ever sees `unsafe` or `controversial` flags, and why the model stays advisory.

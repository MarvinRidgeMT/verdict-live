# Evidence pipeline live check (A1–A5)

Owner: Abhinav · run 2026-12-02 on SIE Serverless, sie-sdk 0.11.5, Intel Mac, **no cluster**
(no kubectl). Branch `abhinav/evidence-live` (on top of PR #55). Incident:
`docs/examples/oom-train/incident.json` (cartservice OOMKilled after a manifest change; frontend
5xx as the downstream symptom).

**Summary.** The pipeline runs end to end with SIE on and off; both outputs validate against
`contracts/evidence.schema.json` and every fact's `evidence_id` has a run-log line. Two SIE
steps were doing worse than intended and are fixed: **decide never ran** (the state didn't fit
the model's 512-token window, so it fell back to rules silently) and **SIE entity extraction
replaced better rule entities**. With the fixes, SIE improves the runbook hits clearly, adds a
working second opinion on the route, and adds entities; it does not change the cause scores or
the route on this incident. One incident costs **$0.000465 cold** (7 SIE calls, 34 credits) and
$0 warm. The whole task spent about **$0.0013**.

## What ran

```
UV_NO_SYNC=1 make evidence-decide-test                     # decide answers on the example
UV_NO_SYNC=1 make evidence-try     EV_RUN_DIR=.cache/evidence/try-on    # SIE on
UV_NO_SYNC=1 make evidence-try-off EV_RUN_DIR=.cache/evidence/try-off   # rules only
VERDICT_SIE_CACHE=.cache/sie-cold uv run python -m evidence \
    --incident docs/examples/oom-train/incident.json --run-dir .cache/evidence/cold   # cold, with run log
```

The cold run uses an empty cache so every SIE call is real and logged; `make evidence-try`
after `evidence-decide-test` is all cache hits (`est $0.0000`).

## SIE on vs off (after the fixes)

| | SIE off (`evidence.rules`) | SIE on (`sie.evidence`) |
|---|---|---|
| schema | valid | valid |
| facts | 25 | 26 (one more `log.entities`) |
| run-log lines (cold) | 25, one per fact | 33: 26 facts + 7 `sie.*` calls with cost |
| `class.fault_cause` cartservice | `memory_limit_too_low` 0.957 | same, 0.957 |
| `class.fault_cause` frontend (top) | `benign_noise` 0.076 | same |
| other 9 services | `benign_noise` 0.042 | same |
| `class.decide` | `act` (rules) | `act` (rules+sie); answers below, no veto |
| entities, cartservice | `exception_type=System.OutOfMemoryException` | same, plus `error_message=process terminating` (a second line rules had nothing for) |
| entities, frontend | `grpc_code=Unavailable; error_message=connection refused` | same, plus `error_message=request error` |
| runbook hits (top 3) | `memory_limit_too_low`/Symptoms, `benign_noise`/Symptoms, `benign_noise`/Checks (BM25) | `memory_limit_too_low` Symptoms, Fix, Checks (hybrid + rerank, 0.98–1.00) |
| similar incidents | none (no memory index) | none (no memory index) |
| alert groups | 1: KubePodCrashLooping + FrontendHighErrorRate (cartservice, frontend) | same |
| `sie_classify` (reported only) | – | top: OOM description 0.93, next 0.02 |
| `sie_cost_usd_est` | 0 | 0.000465 cold, 0 warm |

**Does SIE change anything here?**
- **Runbooks: yes, clearly better.** Rules return 1 relevant and 2 `benign_noise` chunks; SIE returns the three sections of the right runbook.
- **Route: second opinion now works, same answer.** The rules already say `act` (p 0.96, margin 0.88) and the decide answers don't veto.
- **Entities: small gain.** After the fix SIE adds entities and never removes one.
- **Cause scores: no change.** The SIE entity signal (`sie_error_lines`) has no weight in the hand-set prior (`cause_scores.PRIOR`), so it can only matter once a model is fit on history (blocked, below).
- **Groups: no change.** The dependency-path rule already joins the two alerts.

## What broke and what was fixed

| step | symptom | root cause | fix (test) |
|---|---|---|---|
| decide | every call failed; route fell back to rules; `extra.notes` empty, so only `why` showed it | GLiNER2.5-Decide reads 512 tokens ([model page](https://superlinked.com/models/fastino-gliner2-5-decide): "Text, up to 512 tokens"); our 4 questions take 174, leaving 338 for the state. The state was 2,101 chars, half of it repeats (each template twice, entity lines restating error lines). `SIEClient.system_one` forces `overflow_policy: "error"`, so SIE refuses: `RequestError code=INPUT_TOO_LONG param=state` | `decide.state_text`: facts in a fixed order (container, pod, event, alert, first error line, change), templates once, no derived lines, whole lines within `STATE_CHARS=1000`. `sie.SieInputTooLong` (subclass of `SieUnavailable`) for that code; `decide()` retries once with whole lines cut to half; the fallback reason goes to `extra.notes`. The live state is 1,000 chars and fits first time. (`test_live_fixes.py`: 6 tests, fake client refuses long states like the real one) |
| extract | frontend lost `grpc_code=Unavailable` and `connection refused`; only `error_message=request error` was left; cartservice exception listed twice | SIE output **replaced** rule entities; snake_case labels (`grpc_code`) read badly: on the frontend line SIE found nothing with `grpc_code` and `Unavailable` with "gRPC status code" (probe, 2 calls) | SIE gets natural-language labels, mapped back to `errors.LABELS`; `merge_entities` keeps rule entities and adds SIE ones not already there (label + text, case ignored); each entity says its `source`; `entity_source` is `rules+sie`. (`test_live_fixes.py`: 3 tests) |

Nothing else fell back: embed, rerank, classify and extract all answered in the cold run
(latency 150–800 ms; models were warm).

## Decide answers (`noul` = P(yes); veto at 0.65)

The answer shape is the one A0 found (`{noul, answer, confidence}` per question); the code reads
`noul` and needed no shape fix. On the OOM example and on three hand-written contrasting states
(3 probe calls):

| state | q_single_known (act if yes) | q_multiple (act if no) | q_noise (act if no) | q_dependency (act if no) |
|---|---:|---:|---:|---:|
| OOM example (live) | 0.69 | 0.47 | 0.30 | 0.44 |
| noise only | 0.05 | 0.25 | **0.84** | 0.34 |
| dependency outage (callee healthy, callers refused) | 0.15 | 0.40 | 0.59 | **0.48** |
| three unrelated failures | 0.72 | **0.96** | 0.21 | 0.40 |

`q_noise` and `q_multiple` separate their case well, and `q_single_known` is low where it should
be (its 0.72 on unrelated failures is covered by the `q_multiple` veto). **`q_dependency` does not
separate anything** (0.34–0.48 everywhere, even on a clear dependency outage), so it can never
veto. On a textbook OOM the frontend's "connection refused" is a downstream symptom, which this
question can't tell apart from a real dependency fault. Recommendation: drop or reword it once
there is history to test wording against, not on these four examples; it costs window space
and changes nothing today. `q_noise` at 0.59 on the dependency state is below the veto but
close.

### q_dependency: reworded twice, then taken out of the veto (2026-12-02)

Rule set before any result: keep a wording only if the dependency-outage state reaches the veto
(P(yes) ≥ 0.65) **and** every other state stays below 0.50. Otherwise remove the question.

The original probe state texts weren't saved (only the answers were cached), so the three
contrasting states were rewritten to match their descriptions: a noise-only blip; redis-cart not
ready with cartservice and frontend refusing (callers healthy, no restarts, no changes); and
three unrelated failures (missing env var, bad tag, unschedulable). The OOM state is the
pipeline's real one, cut to whole lines under 850 chars because the longer wordings leave 316
tokens instead of 338. The current wording was rerun on the same states as the control. The
other three questions were unchanged in every call. 12 calls.

| `q_dependency` wording (P(yes)) | OOM example | noise only | **dependency outage** | three unrelated |
|---|---:|---:|---:|---:|
| current: "Are services failing because a service they call is unreachable or slow, rather than because of their own configuration?" | 0.40 | 0.34 | **0.46** | 0.40 |
| A: "Is the root cause in a dependency (a database, cache or downstream service that is down or unreachable), while the services reporting the errors are themselves healthy, with no crashes, restarts or recent configuration changes?" | 0.26 | 0.72 | **0.46** | 0.17 |
| B: "Are the pods that report errors themselves healthy (running, ready, no restarts or out-of-memory kills) and only failing when they call another service that is down?" | 0.34 | 0.67 | **0.47** | 0.25 |

**Decision: removed from `evidence/decide_questions.yaml`.** No wording moves the dependency
outage (0.46–0.47 under all three), and both rewordings score the *noise-only* state above the
veto threshold, so they would escalate harmless blips. The model answers "are the callers
healthy?" by matching on calm-sounding lines, not the dependency structure. Removing the question
changes no decision today (it never reached 0.65 on any state) and gives its share of the 512-token
window back to the state. Dependency outages are still escalated whenever the rules don't
see a Tier 0 cause with a clear margin. Try again with labelled history (`make history`), not
hand-written states. Test: `test_dependency_question_is_not_asked_and_cannot_veto`.

Spend: 12 decide calls, **$0.0009** (ledger, tokens × list price), plus one refused call
(INPUT_TOO_LONG, wording A on the uncut OOM state) that isn't in the ledger. Budget $0.01.

## Run log

Every fact's `evidence_id` is a line in `runlog.jsonl` (26/26 on, 25/25 off), and every
`class.fault_cause` cites only ids that exist. Uncached SIE calls add their own `sie.<job>` line
with `cost_usd` (credits x $0.00001, or tokens x list price for decide, which reports no credits).
**A warm run writes no `sie.*` lines** (cache hits are free and unlogged), so an eval run with a
warm cache shows SIE facts but no SIE calls or cost; relevant to request row 32 (Anish asks for
`sie.<stage>` lines and `fallback.<stage>` with SIE off; the rules-only run logs
`evidence.rules` per fact, not `fallback.*`). Not changed here.

## Spend

| what | calls | cost |
|---|---:|---:|
| decide test, try runs, probes (main cache) | 14 | $0.0008 |
| cold run (separate cache) | 7 | $0.000465 |
| refused `system_one` calls (INPUT_TOO_LONG): two before the fix through `evidence.sie`, one direct SDK probe | 3 | not in the ledger; whether SIE bills a refused call wasn't checked |
| **total** | | **≈ $0.0013** (budget for this task $0.50) |

## Blocked or not checked

- **Calibration** (`make evidence-calibrate`, `make evidence-calibrate-tier1`) needs `data/history`
  from the cluster (`make history`), which doesn't exist on this machine. Not faked. Until then the
  cause model is the hand-set prior and `similar_incidents` is empty (no memory index).
- **Metric facts** (`metric.error_rate`, `metric.latency_p95`, request row 87): the snapshot has no
  spanmetrics, so nothing to emit; fields requested from Anish in `docs/platform/requests.md`.
- **Logs from the cluster** (`--logs kubectl`): only the files mode was exercised.
- One incident only; numbers above are a smoke check, not an evaluation.

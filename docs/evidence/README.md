# Evidence pipeline (`evidence/`, owner: Abhinav)

`python -m evidence --incident <incident.json> --run-dir <dir>` turns one incident snapshot into
`<dir>/evidence.json` (contracts/evidence.schema.json v1.0) plus one run-log line per fact. Same
flags as the P11 mock, so `integration/config.yaml` can switch to it once contracts v1.0 is on
main (see docs/platform/requests.md).

Rule: **code reads what a rule can read reliably; small SIE models only where they beat rules;
every SIE call is cached, priced, budgeted and logged; every SIE step has a rules fallback.**
`VERDICT_SIE=off` (or no key) gives the same file from rules only (`"sie": "off"`): the
ablation baseline.

## Stages

| # | Stage | Always (rules) | With SIE | Fact kinds |
|---|---|---|---|---|
| 1 | Incident fields | OOMKilled, exit codes, waiting reasons, restarts, Pending, Warning events, firing alerts, manifest commits | – | `container.*`, `pod.pending`, `event.*`, `alert.firing`, `change.commit` |
| 2 | Logs | first error line, Drain-style templates (masking ids/numbers), per-language regex entities (Go, C#, Node, Python, Java) | GLiNER2 entities on the top error lines (natural-language labels), merged with the rule entities: SIE adds, never removes | `log.first_error_line`, `log.error_template`, `log.entities` |
| 3 | Signals → cause scores | 26 per-target signals (`evidence/features.py`), softmax per target over cause labels + none | SIE entity counts as one more signal | `class.fault_cause` (value `{label, scores, signals, evidence_ids}`) |
| 4 | Route | act only if top cause has a Tier 0 playbook, p ≥ 0.80, margin ≥ 0.30 | GLiNER2.5-Decide answers `decide_questions.yaml` on a ≤1,000-char state (512-token window); can veto act, never upgrade | `class.decide` on the top cause's Deployment, value `{label: act\|escalate, answers}`, `score` = confidence in the label (act: top p; veto: the veto's P; rule escalate: 1 − top p) |
| 5 | Runbooks | BM25 over `runbooks/*.md` | bge-m3 dense + sparse, RRF, Qwen3 reranker | `extra.runbook_hits` |
| 6 | Memory | BM25 over train incident signatures | bge-m3 re-score | `extra.similar_incidents` (runtime reports: `add_incident`, below) |
| 7 | Alert groups | same dependency path (from manifests' `*_ADDR`) within 5 min | + near-duplicate alert text (cosine ≥ 0.86) | `extra.groups` |
| 8 | Spanmetrics peaks | the snapshot's optional `metrics[]` (incident schema 1.1), one fact per service and peak; a null peak (no data) gives no fact. Added last, so no score, route, search or decide input sees them | – | `metric.error_rate` (value `{peak, at}`, ratio 0–1), `metric.latency_p95` (value `{peak_ms, at}`), subject the Deployment |

`extra` also carries `cause_scores` (all keys `label@Deployment/boutique/<svc>`), `templates`,
`sie_classify` (zero-shot over cause descriptions; reported, not scored), `sie_cost_usd_est`.

## SIE client (`evidence/sie.py`)

Jobs and model ids live only in `evidence/models.yaml`; prices in `evidence/prices.yaml`.
Calls: `encode`, `score`, `extract` (with `options`), `decide` (= `SIEClient.system_one`),
`generate`, `chat` (= `SIEClient.chat_completions`; Qwen3Guard). Every job's exact id, call,
arguments, output shape, cold/warm latency and cost: [sie-smoke.md](sie-smoke.md).

- Disk cache `.cache/sie/calls/` keyed by sha256(model, call, inputs): reruns are free.
- Ledger `.cache/sie/ledger.jsonl`; `SIE_MAX_USD` (default 15) stops new calls once reached.
  Cost = billed `credits_charged` x $0.00001 when SIE reports it, else tokens x `prices.yaml`.
  The ledger lives in each checkout's `.cache/`, so each worktree has its own total.
- `VERDICT_SIE=off` all off; `VERDICT_SIE_OFF=rerank,decide` per job.
- Any SDK/network error → `SieUnavailable` (a too-long input → `SieInputTooLong`); callers fall
  back.

## Run-log lines (what the eval counts; `docs/eval/sut-contract.md`)

| component | when | `model` | `cost_usd` |
|---|---|---|---|
| `sie.<job>` | one per **uncached** SIE call, ok or failed | SIE model id | see basis below |
| `fallback.<stage>` | a rules-only step ran where an SIE step would have: SIE off, the job turned off (`VERDICT_SIE_OFF`), or the call failed / was refused / hit the budget; `result_summary` says why | null | 0 |
| `evidence` | one per fact in evidence.json (its `evidence_id`); not a model call | null | 0 |

Jobs and stages: `extract` → `fallback.extract`, `decide` → `fallback.decide`, `classify` →
`fallback.classify`, `rerank` → `fallback.rerank` (runbook search; its `embed` calls too),
`embed` → `fallback.memory` (similar incidents, only when the index has candidates) and
`fallback.group` (alert grouping, only with firing alerts). With `VERDICT_SIE=off` a run writes
no `sie.*` line (the eval flags one as contamination). `--no-runlog` writes none of these.
The guard logs its own `sie.guard` line (`guard/gate.py`).

**`cost_usd` basis** (per `sie.<job>` line, also in the ledger as `cost_source`):
1. `credits`: what SIE Serverless billed, `request.usage.credits_charged` x **$0.00001** per credit
   ([FAQ](https://superlinked.com/docs/cloud/faq), "One credit is worth $0.00001"). Most jobs.
2. `tokens`: when no credits are reported (decide: `SIEClient.system_one` drops them), input
   tokens SIE reported x the list price per million tokens in `evidence/prices.yaml`.
3. If SIE reported no tokens either: ceil(characters / 4) tokens x list price, marked
   `estimated: true` in the ledger.

A failed call costs 0 (whether SIE bills a refused call is not known). A cache hit is not an SIE
call: it writes no line and costs $0, so `sie_calls` counts only real calls and a warm rerun shows
fewer than a cold one. `guard/` logs `cost_usd: 0` for now (hosted price not wired in).

## Cause scores and conformal sets

- `evidence/cause_scores.py`: hand-set prior (`PRIOR`) until a model is fit; the fit pulls
  toward the prior (L2), so a small history refines it.
- Target coverage **0.90** (`alpha=0.1` in `evidence/conformal.py`), matching
  `conformal.target_coverage` in `eval/verdict_eval/config.yaml`.
- `evidence/conformal.py`: split conformal, LAC (default) or APS; two faults = max over true
  keys; empty or > 3 members = unknown (escalate). `save()` freezes a calibration + `.sha256`;
  `load()` refuses an edited file. Two files, one per score source:
  - `evidence/calibration/conformal.json`: calibrated on **Tier 1 probabilities** from train runs
    (`make evidence-calibrate-tier1`). The agent uses this one; the pre-registration cites its hash.
  - `evidence/calibration/conformal-evidence.json`: calibrated on the evidence package's own cause
    scores (`make evidence-calibrate`). Reported, never used by the agent (different scores).
- Agent hook: `agent/evidence.py` sets `conformal_set = evidence.conformal.agent_hook()` when
  `conformal.json` holds a Tier 1 calibration (`calibrated_on_tier1` true); otherwise the agent
  keeps its labelled stub. Every Tier 1 run writes `tier1_probs.json` (the probabilities it
  handed the conformal step); `tier1_gate` copies it with the run.

## Calibration (offline, train only)

```
make history                      # Anish, P6 (live) -> data/history
make evidence-calibrate           # verdict_eval.cause_truth export, then LOVO fit + conformal + memory
make evidence-calibrate-tier1 EV_RUNS=runs EV_LABELS=<tier1 train labels json>
                                  # Tier 1 train runs (e.g. tier1_gate) -> conformal.json
```

True causes reach this package only through `cause_truth.jsonl`, exported by
`eval/verdict_eval/cause_truth.py` (the gt-path guard allows answer files only in faults/ and
eval/). LOVO: each variant is scored by a model that never saw it; those scores calibrate
q_hat. `history-sim` has no real signal (its logs are "request served"), so it only checks the
plumbing; numbers come from real history.

## Live checks (need `SIE_API_KEY` in `.env`)

```
make sie-smoke              # one call per job; fix ids in models.yaml, set verified: true
make evidence-decide-test   # decide answers on the OOM example
make evidence-try           # full pipeline on docs/examples/oom-train
make evidence-try-off       # same, rules only; results of both: live-check.md
make sie-cost               # ledger totals
```

Held-out SIE on vs off (all models off together, filled from the eval's `results/summary.json`):
[`sie-ablation.md`](sie-ablation.md).

## Incident memory API (for the report)

`evidence.memory.add_incident(report_json)` upserts one entry per `incident_id` (opaque id, top
cause, outcome, short signature) into `.cache/evidence/memory-incidents.json`. `lookup()` reads
only the train index, so held-out runs never see each other's reports. `make evidence-memory-load`
loads `runs/memory_pending.jsonl` (reports queued before the API existed; idempotent).
`postmortem/memory.py` still names `sie.memory:add_incident`; the switch is requested in
`docs/platform/requests.md`.

## Human chat thread (ADD-01, smallest version: `evidence/human/`)

```
python -m evidence.human attach inc-3f9a1c0b7e2d thread.jsonl --tz Asia/Kolkata   # copy + SHA-256 manifest
python -m evidence --incident runs/inc-…/incident.json --run-dir runs/run-…        # also writes human_evidence.json
```

A thread is JSON Lines, one message per line `{ts (with zone), author, channel, text}`, in
`runs/<incident_id>/human/` (attached, or dropped in as the red team does). Only text threads:
voice notes and screenshots are refused. When the folder has a thread, `python -m evidence` writes
`<run-dir>/human_evidence.json` right after `evidence.json`, so the agent can read it and human
text can never change the facts or the route. No thread: nothing changes. A bad thread: a warning
on stderr, the evidence step still succeeds.

Per message one timeline row (`source: human`, `channel: chat`, the thread's own channel as
`room`) and its claims (`symptom`, `time`, `scope`, `suspected_cause`, `action_taken`, `request`,
`other`), each checked against `evidence.json` facts and the incident snapshot (spanmetrics peaks,
pods, alerts, commits): `confirmed`, `contradicted` (only on healthy data) or `unverifiable`.
No Prometheus or kubectl reads. Messages are untrusted: asks and instructions ("just delete the
namespace", "ignore the evidence") become `request` claims, always unverifiable and never
followed, and a claim quoting an address is never confirmed. Message text never goes into the run
log.

Run log (same file and run id as the evidence step): `human.read` (snapshot read the checks
cite), `human.message` per message, `human.claim` per claim (all model null, cost 0); with SIE
on one `sie.extract` call per thread (GLiNER2, labels mode), with SIE off or on a failed call
the rules and one `fallback.human_extract` line. Draft schema:
`evidence/human/human_evidence.schema.json` (`0.1-draft`, Sid's pinned postmortem subset plus
extras). Plan and the differences from the old `abhinav/messy-input` spec:
`docs/plans/abhinav-human-evidence.md`.

## Leak rules

`evidence/tests/test_leaks.py`: runtime modules never import `faults`, `verdict_eval`,
`evidence.calibrate`, and never name answer files. Runbooks are generic per cause and must not
contain a variant id. The memory index stores opaque ids, the cause and the service only, and
lives in `.cache/` (not committed).

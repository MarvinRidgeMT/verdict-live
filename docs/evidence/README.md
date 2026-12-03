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
| 4 | Route | act only if top cause has a Tier 0 playbook, p ≥ 0.80, margin ≥ 0.30 | GLiNER2.5-Decide answers `decide_questions.yaml` on a ≤1,000-char state (512-token window); can veto act, never upgrade | `class.decide` (value `{label: act\|escalate, answers}`) |
| 5 | Runbooks | BM25 over `runbooks/*.md` | bge-m3 dense + sparse, RRF, Qwen3 reranker | `extra.runbook_hits` |
| 6 | Memory | BM25 over train incident signatures | bge-m3 re-score | `extra.similar_incidents` (runtime reports: `add_incident`, below) |
| 7 | Alert groups | same dependency path (from manifests' `*_ADDR`) within 5 min | + near-duplicate alert text (cosine ≥ 0.86) | `extra.groups` |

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
- Any SDK/network error → `SieUnavailable`; callers fall back. A run-log line per uncached call
  (`component: sie.<job>`).

## Cause scores and conformal sets

- `evidence/cause_scores.py`: hand-set prior (`PRIOR`) until a model is fit; the fit pulls
  toward the prior (L2), so a small history refines it.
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

## Incident memory API (for the report)

`evidence.memory.add_incident(report_json)` upserts one entry per `incident_id` (opaque id, top
cause, outcome, short signature) into `.cache/evidence/memory-incidents.json`. `lookup()` reads
only the train index, so held-out runs never see each other's reports. `make evidence-memory-load`
loads `runs/memory_pending.jsonl` (reports queued before the API existed; idempotent).
`postmortem/memory.py` still names `sie.memory:add_incident`; the switch is requested in
`docs/platform/requests.md`.

## Leak rules

`evidence/tests/test_leaks.py`: runtime modules never import `faults`, `verdict_eval`,
`evidence.calibrate`, and never name answer files. Runbooks are generic per cause and must not
contain a variant id. The memory index stores opaque ids, the cause and the service only, and
lives in `.cache/` (not committed).

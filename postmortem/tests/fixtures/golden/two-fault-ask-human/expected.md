# Incident report: inc-3f9a1c0b7e2d

Run `run-8c41e07b2a9d`. Generated 2026-12-01T00:00:00.000Z by `make report`.
Blameless format: this describes what the system and the people in it saw and did, not who is at fault. Every statement in sections 1 to 6 cites the run-log evidence it comes from, and every number in it appears in that evidence; values the evidence doesn't hold say “unknown”.

## 1. Verdict

| Field | Value | Evidence |
|---|---|---|
| Decision | asked a human (`ask_human`) | ev-89a621830e78 |
| Outcome | no fix | ev-89a621830e78 |
| Tier | 1 | ev-89a621830e78 |
| Route | Tier 1 (`no_playbook`) | ev-40e7e1a0c0d1, ev-89a621830e78 |
| Cause set | `memory_limit_too_low` 0.81, `injected_latency` 0.44 at 90% coverage | ev-89a621830e78 |
| Frontier use | 8412 in / 611 out tokens, $0.0573 (1 call) | ev-42554324d568 |
| Time to healthy | unknown | ev-89a621830e78 |
| Verify | not run | ev-89a621830e78 |
| Provenance | not_applicable | ev-89a621830e78 |

## 2. Summary

KubePodCrashLooping fired at 2026-12-03T14:01:30.000Z and the incident touched cartservice, frontend [ev-b30b5b26f6f0]. The most likely cause was `memory_limit_too_low` (score 0.81, one of 2 in a 90% coverage set) [ev-51d0c7a9e3b2, ev-0a7e4c19d58f, ev-89a621830e78, ev-42554324d568]. No fix has been verified yet [ev-89a621830e78].

## 3. Impact

- Affected services: cartservice, frontend [ev-b30b5b26f6f0].
- User-facing symptom: FrontendHighErrorRate (critical) “frontend 5xx ratio above 5% for 2m (current 18.4%).” [ev-b30b5b26f6f0].
- Start: 2026-12-03T14:01:30.000Z (KubePodCrashLooping fired first) [ev-b30b5b26f6f0].
- End: unknown (no verified fix or resolved alerts in the evidence).
- Duration: unknown.
- Peak error rate: 18.4% (frontend) [ev-2b8e61f0c3a7].
- Peak p95 latency: 5012 ms (checkoutservice) [ev-6d1f93a2e7c4].

## 4. Timeline

| Time (UTC) | Source | What happened | Evidence |
|---|---|---|---|
| 2026-12-03T14:01:30.000Z | alert | KubePodCrashLooping firing (warning): Pod is crash looping. | ev-b30b5b26f6f0 |
| 2026-12-03T14:03:00.000Z | alert | FrontendHighErrorRate firing (critical): frontend 5xx ratio above 5% for 2m (current 18.4%). | ev-b30b5b26f6f0 |
| 2026-12-03T14:07:21.000Z | agent | route route.decide: tier 1: no playbook matched | ev-40e7e1a0c0d1 |
| 2026-12-03T14:07:22.418Z | agent | mcp\_read get\_pod\_logs: cartservice-6b7d9c8f5-x2k4q/server previous=true: last line 'Unhandled exception. System.OutOfMemoryException' | ev-51d0c7a9e3b2 |
| 2026-12-03T14:07:24.903Z | agent | mcp\_read git\_log: e4d1a9c lowered cartservice memory limit to 96Mi at 13:51:47Z | ev-7c3b9e2d1f04 |
| 2026-12-03T14:07:39.250Z | agent | tier1.skeptic skeptic.review: refuted 1 of 3 hypotheses | ev-5ce971c0a1b2 |
| 2026-12-03T14:07:41.077Z | agent | tier1 claude-opus-5-5: cause set of 2 at coverage 0.9 (two targets); decision ask\_human | ev-c41a7e09b2d5 |

## 5. Root cause

- Agent decision: `ask_human` at Tier 1 [ev-89a621830e78].
- Cause `memory_limit_too_low` scored 0.81 [ev-51d0c7a9e3b2, ev-0a7e4c19d58f, ev-89a621830e78].
- Cause `injected_latency` scored 0.44 [ev-51d0c7a9e3b2, ev-89a621830e78].
- The cause set is a conformal set at 90% target coverage [ev-89a621830e78].
- The cause set has 2 causes, so the evidence did not single out one and a person had to decide [ev-89a621830e78, ev-42554324d568].
- Human decision: pending, no approval recorded yet [ev-89a621830e78].
- Agent finding: “cartservice/server was terminated with reason OOMKilled (exit 137) six times in the window.” [ev-0a7e4c19d58f].
- Agent finding: “The memory limit was lowered to 96Mi in commit e4d1a9c, eleven minutes before the first restart.” [ev-7c3b9e2d1f04].

**Refuted hypotheses**

- Refuted by the Skeptic: `image_pull_backoff` (“image pulled fine at 13:52:10Z”) [ev-5ce971c0a1b2].

## 6. Resolution

- No fix was proposed (decision `ask_human`) [ev-89a621830e78].

**What helped**

- What helped: unknown (nothing in the evidence stands out).

**What didn't**

- The incident needed Tier 1, which used 8412 in / 611 out tokens, $0.0573 (1 call) [ev-c41a7e09b2d5, ev-89a621830e78, ev-42554324d568].
- No fix was verified for this incident [ev-89a621830e78].

## 7. Follow-ups

Rule-based suggestions from the cause and the checks; each needs an owner to accept it.

- Suggestion: set a memory alert at 80% of the container limit for `cartservice` [ev-51d0c7a9e3b2, ev-0a7e4c19d58f].

## 8. Evidence index

| Evidence id | Component | Tool | Args digest | Run-log line |
|---|---|---|---|---|
| ev-0a7e4c19d58f | sie.extract | extract.container\_state | b9c0c126ed9b24c0 | [line 1](runlog.jsonl#L1) |
| ev-2b8e61f0c3a7 | sie.extract | prom.spanmetrics\_error\_rate | c05c0da1bb9ffa3d | [line 2](runlog.jsonl#L2) |
| ev-6d1f93a2e7c4 | sie.extract | prom.spanmetrics\_latency\_p95 | 6f4688a9425878e5 | [line 3](runlog.jsonl#L3) |
| ev-40e7e1a0c0d1 | route | route.decide | bb22cc33dd44ee55 | [line 4](runlog.jsonl#L4) |
| ev-51d0c7a9e3b2 | mcp\_read | get\_pod\_logs | 7916f2a5529632ed | [line 5](runlog.jsonl#L5) |
| ev-7c3b9e2d1f04 | mcp\_read | git\_log | 18f85488b827c902 | [line 6](runlog.jsonl#L6) |
| ev-5ce971c0a1b2 | tier1.skeptic | skeptic.review | aa11bb22cc33dd44 | [line 7](runlog.jsonl#L7) |
| ev-c41a7e09b2d5 | tier1 | - | 04ddcf350b412bea | [line 8](runlog.jsonl#L8) |
| ev-b30b5b26f6f0 | report.source | read.incident | c7d7ca3109200ff6 | [line 10](runlog.jsonl#L10) |
| ev-89a621830e78 | report.source | read.verdict | fc2c4ad9978d46f7 | [line 11](runlog.jsonl#L11) |
| ev-42554324d568 | report.derive | derive.values | ff8c5aba2d43a5c3 | [line 12](runlog.jsonl#L12) |

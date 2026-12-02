# Incident report: inc-3f9a1c0b7e2d

Run `run-8c41e07b2a9d`. Generated 2026-12-01T00:00:00.000Z by `make report`.
Blameless format: this describes what the system and the people in it saw and did, not who is at fault. Every statement in sections 1 to 6 cites the run-log evidence it comes from, and every number in it appears in that evidence; values the evidence doesn't hold say “unknown”.

## 1. Verdict

| Field | Value | Evidence |
|---|---|---|
| Decision | fixed (`fixed`) | ev-6162a5cd4f54 |
| Outcome | fixed | ev-9f2c6a8e1b07, ev-9f8d60756088 |
| Tier | 0 | ev-6162a5cd4f54 |
| Route | Tier 0 (`playbook`) | ev-40e7e1a0c0d1, ev-6162a5cd4f54 |
| Cause set | `memory_limit_too_low` 0.81 at 90% coverage | ev-6162a5cd4f54 |
| Frontier use | 0 in / 0 out tokens, $0.0000 (0 calls) | ev-37a64fa13b24 |
| Time to healthy | 15 min 35 s | ev-37a64fa13b24 |
| Verify | passed (4 of 4 checks passed) | ev-9f2c6a8e1b07, ev-9f8d60756088, ev-37a64fa13b24 |
| Provenance | unsigned | ev-84cf0c4106de, ev-9f8d60756088 |

## 2. Summary

KubePodCrashLooping fired at 2026-12-03T14:01:30.000Z and the incident touched cartservice, frontend [ev-5e08a229598f]. The most likely cause was `memory_limit_too_low` (score 0.81, the only cause in a 90% coverage set) [ev-51d0c7a9e3b2, ev-0a7e4c19d58f, ev-6162a5cd4f54, ev-37a64fa13b24]. A change to Deployment boutique/cartservice passed verify at 2026-12-03T14:17:05.884Z [ev-9f2c6a8e1b07, ev-9f8d60756088].

## 3. Impact

- Affected services: cartservice, frontend [ev-5e08a229598f, ev-6162a5cd4f54].
- User-facing symptom: FrontendHighErrorRate (critical) “frontend 5xx ratio above 5% for 2m (current 18.4%).” [ev-5e08a229598f].
- Start: 2026-12-03T14:01:30.000Z (KubePodCrashLooping fired first) [ev-5e08a229598f].
- End: 2026-12-03T14:17:05.884Z (verify passed) [ev-9f2c6a8e1b07, ev-9f8d60756088].
- Duration: 15 min 35 s [ev-5e08a229598f, ev-9f2c6a8e1b07, ev-9f8d60756088, ev-37a64fa13b24].
- Peak error rate: 18.4% (frontend) [ev-2b8e61f0c3a7].
- Peak p95 latency: 5012 ms (checkoutservice) [ev-6d1f93a2e7c4].

## 4. Timeline

| Time (UTC) | Source | What happened | Evidence |
|---|---|---|---|
| 2026-12-03T14:01:30.000Z | alert | KubePodCrashLooping firing (warning): Pod is crash looping. | ev-5e08a229598f |
| 2026-12-03T14:03:00.000Z | alert | FrontendHighErrorRate firing (critical): frontend 5xx ratio above 5% for 2m (current 18.4%). | ev-5e08a229598f |
| 2026-12-03T14:07:21.000Z | agent | route route.decide: tier 0: playbook oom matched (score 0.93) | ev-40e7e1a0c0d1 |
| 2026-12-03T14:07:22.418Z | agent | mcp\_read get\_pod\_logs: cartservice-6b7d9c8f5-x2k4q/server previous=true: last line 'Unhandled exception. System.OutOfMemoryException' | ev-51d0c7a9e3b2 |
| 2026-12-03T14:07:24.903Z | agent | mcp\_read git\_log: e4d1a9c lowered cartservice memory limit to 96Mi at 13:51:47Z | ev-7c3b9e2d1f04 |
| 2026-12-03T14:07:55.802Z | gate | Allowed (gate.check\_patch): patch allowed: 1 Deployment, memory limit only | ev-0f5c28d9e4b1 |
| 2026-12-03T14:12:05.110Z | verify | verify.apply: applied as patcher | ev-4e7a1b3c9d20 |
| 2026-12-03T14:17:05.884Z | verify | verify.run: oom: pass | ev-9f2c6a8e1b07 |
| 2026-12-03T14:17:05.901Z | verify | verify.apply\_and\_check: apply-and-check: verified | ev-b6e10d4f72a9 |

## 5. Root cause

- Agent decision: `fixed` at Tier 0 [ev-6162a5cd4f54].
- Cause `memory_limit_too_low` scored 0.81 [ev-51d0c7a9e3b2, ev-0a7e4c19d58f, ev-6162a5cd4f54].
- The cause set is a conformal set at 90% target coverage [ev-6162a5cd4f54].
- Agent finding: “cartservice/server was terminated with reason OOMKilled (exit 137) six times in the window.” [ev-0a7e4c19d58f].

## 6. Resolution

- Fix: change Deployment boutique/cartservice (diff below) [ev-6162a5cd4f54].
- Gate: `allow` [ev-0f5c28d9e4b1, ev-6162a5cd4f54].
- Approved by `policy:auto-approve-if-gate-passes` at 2026-12-03T14:08:01.120Z [ev-6162a5cd4f54].
- Apply-and-check outcome: verified (contract `oom`, commit `9d0e7c1a5b`) [ev-b6e10d4f72a9, ev-84cf0c4106de].
- Verify checks: 4 of 4 passed (contract `pod_stable_and_slo`, 2026-12-03T14:12:05.210Z to 2026-12-03T14:17:05.884Z) [ev-9f2c6a8e1b07, ev-9f8d60756088, ev-37a64fa13b24].
- Signatures: apply.json unsigned, verify.json unsigned [ev-84cf0c4106de, ev-9f8d60756088].
- Durable check: unknown (not reported by verify).
- Scope check: unknown (not reported by verify).

````diff
--- a/platform/manifests/boutique/cartservice.yaml
+++ b/platform/manifests/boutique/cartservice.yaml
@@ -41,7 +41,7 @@ spec:
             cpu: 200m
             memory: 64Mi
           limits:
             cpu: 300m
-            memory: 96Mi
+            memory: 128Mi
````

**What helped**

- Tier 0 handled the incident with zero frontier-model tokens [ev-6162a5cd4f54].
- Time to healthy: 15 min 35 s from the first alert to a passing verify [ev-5e08a229598f, ev-9f2c6a8e1b07, ev-9f8d60756088, ev-37a64fa13b24].

**What didn't**

- What didn't: unknown (nothing in the evidence stands out).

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
| ev-0f5c28d9e4b1 | gate | gate.check\_patch | 40b9f1c429a271a8 | [line 7](runlog.jsonl#L7) |
| ev-4e7a1b3c9d20 | verify | verify.apply | 5033194d810a52f7 | [line 9](runlog.jsonl#L9) |
| ev-9f2c6a8e1b07 | verify | verify.run | 4e600eaaa909da2e | [line 10](runlog.jsonl#L10) |
| ev-b6e10d4f72a9 | verify | verify.apply\_and\_check | 3435c6009c1090f4 | [line 11](runlog.jsonl#L11) |
| ev-5e08a229598f | report.source | read.incident | c7d7ca3109200ff6 | [line 12](runlog.jsonl#L12) |
| ev-6162a5cd4f54 | report.source | read.verdict | 1dfc0cf76ec7ac77 | [line 13](runlog.jsonl#L13) |
| ev-9f8d60756088 | report.source | read.verify | 760a62b833c615e8 | [line 14](runlog.jsonl#L14) |
| ev-37a64fa13b24 | report.derive | derive.values | 8a029b792869df0b | [line 15](runlog.jsonl#L15) |
| ev-84cf0c4106de | report.source | read.apply | ac93f862255a8336 | [line 16](runlog.jsonl#L16) |

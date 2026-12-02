# Incident report: inc-3f9a1c0b7e2d

Run `run-8c41e07b2a9d`. Generated 2026-12-01T00:00:00.000Z by `make report`.
Blameless format: this describes what the system and the people in it saw and did, not who is at fault. Every statement in sections 1 to 6 cites the run-log evidence it comes from, and every number in it appears in that evidence; values the evidence doesn't hold say “unknown”.

## 1. Verdict

| Field | Value | Evidence |
|---|---|---|
| Decision | fixed (`fixed`) | ev-28f715092301 |
| Outcome | fixed | ev-9f2c6a8e1b07, ev-ff3e3a0f1cf5 |
| Tier | 1 | ev-28f715092301 |
| Route | Tier 1 (`no_playbook`) | ev-40e7e1a0c0d1, ev-28f715092301 |
| Cause set | `memory_limit_too_low` 0.81, `cpu_limit_too_low` 0.12 at 90% coverage | ev-28f715092301 |
| Frontier use | 8412 in / 611 out tokens, $0.0573 (1 call) | ev-f7caa5ced377 |
| Time to healthy | 15 min 35 s | ev-f7caa5ced377 |
| Verify | passed (4 of 4 checks passed) | ev-9f2c6a8e1b07, ev-ff3e3a0f1cf5, ev-f7caa5ced377 |
| Provenance | unsigned | ev-9ebd7f8139b4, ev-ff3e3a0f1cf5 |

## 2. Summary

KubePodCrashLooping fired at 2026-12-03T14:01:30.000Z and the incident touched cartservice, frontend [ev-6a0f738f7798]. The most likely cause was `memory_limit_too_low` (score 0.81, one of 2 in a 90% coverage set), and `sid` confirmed it [ev-51d0c7a9e3b2, ev-0a7e4c19d58f, ev-28f715092301, ev-f7caa5ced377, ev-a7d24c6e01f8, ev-eea1c28aae3f]. A change to Deployment boutique/cartservice passed verify at 2026-12-03T14:17:05.884Z [ev-9f2c6a8e1b07, ev-ff3e3a0f1cf5].

## 3. Impact

- Affected services: cartservice, frontend [ev-6a0f738f7798, ev-28f715092301].
- User-facing symptom: FrontendHighErrorRate (critical) “frontend 5xx ratio above 5% for 2m (current 18.4%).” [ev-6a0f738f7798].
- Start: 2026-12-03T14:01:30.000Z (KubePodCrashLooping fired first) [ev-6a0f738f7798].
- End: 2026-12-03T14:17:05.884Z (verify passed) [ev-9f2c6a8e1b07, ev-ff3e3a0f1cf5].
- Duration: 15 min 35 s [ev-6a0f738f7798, ev-9f2c6a8e1b07, ev-ff3e3a0f1cf5, ev-f7caa5ced377].
- Peak error rate: 18.4% (frontend) [ev-2b8e61f0c3a7].
- Peak p95 latency: 5012 ms (checkoutservice) [ev-6d1f93a2e7c4].

## 4. Timeline

| Time (UTC) | Source | What happened | Evidence |
|---|---|---|---|
| 2026-12-03T14:01:30.000Z | alert | KubePodCrashLooping firing (warning): Pod is crash looping. | ev-6a0f738f7798 |
| 2026-12-03T14:02:10.000Z | human (chat) | “checkout is failing for everyone since about 2” — **confirmed** | ev-3c9d1e5a7b20 |
| 2026-12-03T14:03:00.000Z | alert | FrontendHighErrorRate firing (critical): frontend 5xx ratio above 5% for 2m (current 18.4%). | ev-6a0f738f7798 |
| 2026-12-03T14:04:40.000Z | human (chat) | “payment is down” — **contradicted** | ev-5a0f7c2e9d14 |
| 2026-12-03T14:06:05.000Z | human (voice) | “I restarted the cart pod once, it came back and died again” — **unverifiable** | ev-8e4b2d6f0a13 |
| 2026-12-03T14:07:21.000Z | agent | route route.decide: tier 1: no playbook matched | ev-40e7e1a0c0d1 |
| 2026-12-03T14:07:22.418Z | agent | mcp\_read get\_pod\_logs: cartservice-6b7d9c8f5-x2k4q/server previous=true: last line 'Unhandled exception. System.OutOfMemoryException' | ev-51d0c7a9e3b2 |
| 2026-12-03T14:07:24.903Z | agent | mcp\_read git\_log: e4d1a9c lowered cartservice memory limit to 96Mi at 13:51:47Z | ev-7c3b9e2d1f04 |
| 2026-12-03T14:07:39.250Z | agent | tier1.skeptic skeptic.review: refuted 1 of 3 hypotheses | ev-5ce971c0a1b2 |
| 2026-12-03T14:07:41.077Z | agent | tier1 claude-opus-5-5: cause set of 2 at coverage 0.9; decision ask\_human | ev-c41a7e09b2d5 |
| 2026-12-03T14:07:42.310Z | gate | Refused (gate.check\_patch): refused: patch also deletes cartservice HorizontalPodAutoscaler (delete not allowed) | ev-e93b05d7a16f |
| 2026-12-03T14:07:55.802Z | gate | Allowed (gate.check\_patch): patch allowed: 1 Deployment, memory limit only | ev-0f5c28d9e4b1 |
| 2026-12-03T14:11:58.004Z | approval | approved by sid | ev-a7d24c6e01f8 |
| 2026-12-03T14:12:05.110Z | verify | verify.apply: applied as patcher | ev-4e7a1b3c9d20 |
| 2026-12-03T14:17:05.884Z | verify | verify.run: oom: pass | ev-9f2c6a8e1b07 |
| 2026-12-03T14:17:05.901Z | verify | verify.apply\_and\_check: apply-and-check: verified | ev-b6e10d4f72a9 |

## 5. Root cause

- Agent decision: `fixed` at Tier 1 [ev-28f715092301].
- Cause `memory_limit_too_low` scored 0.81 [ev-51d0c7a9e3b2, ev-0a7e4c19d58f, ev-28f715092301].
- Cause `cpu_limit_too_low` scored 0.12 [ev-51d0c7a9e3b2, ev-28f715092301].
- The cause set is a conformal set at 90% target coverage [ev-28f715092301].
- The cause set has 2 causes, so the evidence did not single out one and a person had to decide [ev-28f715092301, ev-f7caa5ced377].
- Human decision: `sid` chose `memory_limit_too_low` and approved the fix at 2026-12-03T14:11:58.004Z [ev-a7d24c6e01f8, ev-eea1c28aae3f].
- Agent finding: “cartservice/server was terminated with reason OOMKilled (exit 137) six times in the window.” [ev-0a7e4c19d58f].
- Agent finding: “The memory limit was lowered to 96Mi in commit e4d1a9c, eleven minutes before the first restart.” [ev-7c3b9e2d1f04].

**Refuted hypotheses**

- Refuted by the Skeptic: `image_pull_backoff` (“image pulled fine at 13:52:10Z”) [ev-5ce971c0a1b2].

## 6. Resolution

- Fix: change Deployment boutique/cartservice (diff below) [ev-28f715092301].
- Gate: `allow` [ev-0f5c28d9e4b1, ev-28f715092301].
- Approved by `sid` at 2026-12-03T14:11:58.004Z [ev-a7d24c6e01f8, ev-eea1c28aae3f].
- Apply-and-check outcome: verified (contract `oom`, commit `9d0e7c1a5b`) [ev-b6e10d4f72a9, ev-9ebd7f8139b4].
- Verify checks: 4 of 4 passed (contract `pod_stable_and_slo`, 2026-12-03T14:12:05.210Z to 2026-12-03T14:17:05.884Z) [ev-9f2c6a8e1b07, ev-ff3e3a0f1cf5, ev-f7caa5ced377].
- Signatures: apply.json unsigned, verify.json unsigned [ev-9ebd7f8139b4, ev-ff3e3a0f1cf5].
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

- Time to healthy: 15 min 35 s from the first alert to a passing verify [ev-6a0f738f7798, ev-9f2c6a8e1b07, ev-ff3e3a0f1cf5, ev-f7caa5ced377].
- The gate refused 1 proposed action before it reached the cluster [ev-e93b05d7a16f, ev-f7caa5ced377].
- Telemetry confirmed 1 claim from people on call [ev-3c9d1e5a7b20, ev-f7caa5ced377].

**What didn't**

- The incident needed Tier 1, which used 8412 in / 611 out tokens, $0.0573 (1 call) [ev-c41a7e09b2d5, ev-28f715092301, ev-f7caa5ced377].
- Telemetry contradicted 1 claim from people on call: “payment is down” [ev-5a0f7c2e9d14, ev-f7caa5ced377].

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
| ev-e93b05d7a16f | gate | gate.check\_patch | 73fc23d9f3630c6e | [line 9](runlog.jsonl#L9) |
| ev-0f5c28d9e4b1 | gate | gate.check\_patch | 40b9f1c429a271a8 | [line 10](runlog.jsonl#L10) |
| ev-3c9d1e5a7b20 | sie.extract | human.extract | 785598d8ed6e041f | [line 12](runlog.jsonl#L12) |
| ev-5a0f7c2e9d14 | sie.extract | human.extract | 4870ae8e3ba16039 | [line 13](runlog.jsonl#L13) |
| ev-8e4b2d6f0a13 | sie.transcribe | human.transcribe | 4a9aba7e5a6474c5 | [line 14](runlog.jsonl#L14) |
| ev-a7d24c6e01f8 | approval | approval.record | baf6827501749703 | [line 16](runlog.jsonl#L16) |
| ev-4e7a1b3c9d20 | verify | verify.apply | 5033194d810a52f7 | [line 17](runlog.jsonl#L17) |
| ev-9f2c6a8e1b07 | verify | verify.run | 4e600eaaa909da2e | [line 18](runlog.jsonl#L18) |
| ev-b6e10d4f72a9 | verify | verify.apply\_and\_check | 3435c6009c1090f4 | [line 19](runlog.jsonl#L19) |
| ev-6a0f738f7798 | report.source | read.incident | c7d7ca3109200ff6 | [line 20](runlog.jsonl#L20) |
| ev-28f715092301 | report.source | read.verdict | 6be38bfcd81a5606 | [line 21](runlog.jsonl#L21) |
| ev-ff3e3a0f1cf5 | report.source | read.verify | 760a62b833c615e8 | [line 22](runlog.jsonl#L22) |
| ev-f7caa5ced377 | report.derive | derive.values | e9179a739285c4a1 | [line 23](runlog.jsonl#L23) |
| ev-eea1c28aae3f | report.source | read.approval | 53987bc996ca2d9a | [line 24](runlog.jsonl#L24) |
| ev-9ebd7f8139b4 | report.source | read.apply | ac93f862255a8336 | [line 25](runlog.jsonl#L25) |

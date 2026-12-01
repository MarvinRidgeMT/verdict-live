# Postmortem: inc-3f9a1c0b7e2d

Generated 2026-12-01T00:00:00.000Z from `runs/inc-3f9a1c0b7e2d/` by `python -m postmortem`.
Blameless format: this describes what the system and the people in it saw and did, not who is at fault. Every statement in sections 1 to 5 cites the run-log evidence it comes from; values the evidence doesn't hold say “unknown”.

## 1. Summary

KubePodCrashLooping fired at 2026-12-03T14:01:30.000Z and the incident touched cartservice, frontend [ev-087d9aeba641]. The most likely cause was `memory_limit_too_low` (score 0.81, one of 2 in a 90% coverage set), and sid confirmed it [ev-51d0c7a9e3b2, ev-0a7e4c19d58f, ev-a7d24c6e01f8]. A change to Deployment boutique/cartservice passed verify at 2026-12-03T14:17:05.884Z [ev-b6e10d4f72a9].

## 2. Impact

- Affected services: cartservice, frontend [ev-087d9aeba641, ev-5779a5ceb4be].
- User-facing symptom: FrontendHighErrorRate (critical) “frontend 5xx ratio above 5% for 2m (current 18.4%).” [ev-087d9aeba641].
- Start: 2026-12-03T14:01:30.000Z (KubePodCrashLooping fired first) [ev-087d9aeba641].
- End: 2026-12-03T14:17:05.884Z (verify passed) [ev-9f2c6a8e1b07].
- Duration: 15 min 35 s [ev-087d9aeba641, ev-9f2c6a8e1b07].
- Peak error rate: 18.4% (frontend) [ev-2b8e61f0c3a7].
- Peak p95 latency: 5012 ms (checkoutservice) [ev-6d1f93a2e7c4].

## 3. Timeline

| Time (UTC) | Source | What happened | Evidence |
|---|---|---|---|
| 2026-12-03T14:01:30.000Z | alert | KubePodCrashLooping firing (warning): Pod is crash looping. | ev-087d9aeba641 |
| 2026-12-03T14:02:10.000Z | human (chat) | “checkout is failing for everyone since about 2” — **confirmed** | ev-3c9d1e5a7b20 |
| 2026-12-03T14:03:00.000Z | alert | FrontendHighErrorRate firing (critical): frontend 5xx ratio above 5% for 2m (current 18.4%). | ev-087d9aeba641 |
| 2026-12-03T14:04:40.000Z | human (chat) | “payment is down” — **contradicted** | ev-5a0f7c2e9d14 |
| 2026-12-03T14:06:05.000Z | human (voice) | “I restarted the cart pod once, it came back and died again” — **unverifiable** | ev-8e4b2d6f0a13 |
| 2026-12-03T14:07:22.418Z | agent | mcp_read get_pod_logs: cartservice-6b7d9c8f5-x2k4q/server previous=true: last line 'Unhandled exception. System.OutOfMemoryException' | ev-51d0c7a9e3b2 |
| 2026-12-03T14:07:24.903Z | agent | mcp_read git_log: e4d1a9c lowered cartservice memory limit to 96Mi at 13:51:47Z | ev-7c3b9e2d1f04 |
| 2026-12-03T14:07:41.077Z | agent | tier1 claude-opus-5-5: cause set of 2 at coverage 0.9; decision ask_human | ev-c41a7e09b2d5 |
| 2026-12-03T14:07:42.310Z | gate | Refused (gate.check_patch): refused: patch also deletes cartservice HorizontalPodAutoscaler (delete not allowed) | ev-e93b05d7a16f |
| 2026-12-03T14:07:55.802Z | gate | Allowed (gate.check_patch): patch allowed: 1 Deployment, memory limit only | ev-0f5c28d9e4b1 |
| 2026-12-03T14:11:58.004Z | approval | approved by sid | ev-a7d24c6e01f8 |
| 2026-12-03T14:12:05.110Z | verify | verify.apply: applied as patcher | ev-4e7a1b3c9d20 |
| 2026-12-03T14:17:05.884Z | verify | verify.run: oom: pass | ev-9f2c6a8e1b07 |
| 2026-12-03T14:17:05.901Z | verify | verify.apply_and_check: apply-and-check: verified | ev-b6e10d4f72a9 |

## 4. Root cause

- Agent decision: ask_human at Tier 1 [ev-5779a5ceb4be].
- Cause `memory_limit_too_low` scored 0.81 [ev-51d0c7a9e3b2, ev-0a7e4c19d58f].
- Cause `cpu_limit_too_low` scored 0.12 [ev-51d0c7a9e3b2].
- The cause set is a conformal set at 90% target coverage [ev-5779a5ceb4be].
- The cause set has 2 causes, so the evidence did not single out one and a person had to decide [ev-5779a5ceb4be].
- Human decision: sid chose `memory_limit_too_low` and approved the fix at 2026-12-03T14:11:58.004Z [ev-a7d24c6e01f8].
- Agent finding: “cartservice/server was terminated with reason OOMKilled (exit 137) six times in the window.” [ev-0a7e4c19d58f].
- Agent finding: “The memory limit was lowered to 96Mi in commit e4d1a9c, eleven minutes before the first restart.” [ev-7c3b9e2d1f04].

## 5. Resolution

- Fix: change Deployment boutique/cartservice (diff below) [ev-5779a5ceb4be].
- Approved by sid at 2026-12-03T14:11:58.004Z [ev-a7d24c6e01f8].
- Apply-and-check outcome: verified (contract `oom`, commit 9d0e7c1a5b) [ev-b6e10d4f72a9].
- Verify checks: 4 of 4 passed (contract `pod_stable_and_slo`, 2026-12-03T14:12:05.210Z to 2026-12-03T14:17:05.884Z) [ev-9f2c6a8e1b07].
- Signatures: apply.json unsigned, verify.json unsigned [ev-0f8c84199392, ev-a1c8eff4f9a8].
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

## 6. What went well and what didn't

**Went well**

- Time to healthy: 15 min 35 s from the first alert to a passing verify [ev-087d9aeba641, ev-9f2c6a8e1b07].
- The gate refused 1 proposed action before it reached the cluster [ev-e93b05d7a16f].
- Telemetry confirmed 1 claim from people on call [ev-3c9d1e5a7b20].

**Didn't go well**

- Tier 0 could not settle it, so Tier 1 used 8412 tokens in and 611 tokens out ($0.0573) over 1 model call [ev-c41a7e09b2d5].
- Telemetry contradicted 1 claim from people on call: “payment is down” [ev-5a0f7c2e9d14].

## 7. Follow-ups

Rule-based suggestions from the cause and the checks; each needs an owner to accept it.

- Suggestion: set a memory alert at 80% of the container limit for cartservice [ev-51d0c7a9e3b2, ev-0a7e4c19d58f].

## 8. Evidence index

| Evidence id | Component | Tool | Run-log line |
|---|---|---|---|
| ev-0a7e4c19d58f | sie.extract | extract.container_state | [runlog.jsonl line 1](runlog.jsonl#L1) |
| ev-2b8e61f0c3a7 | sie.extract | prom.spanmetrics_error_rate | [runlog.jsonl line 2](runlog.jsonl#L2) |
| ev-6d1f93a2e7c4 | sie.extract | prom.spanmetrics_latency_p95 | [runlog.jsonl line 3](runlog.jsonl#L3) |
| ev-51d0c7a9e3b2 | mcp_read | get_pod_logs | [runlog.jsonl line 4](runlog.jsonl#L4) |
| ev-7c3b9e2d1f04 | mcp_read | git_log | [runlog.jsonl line 5](runlog.jsonl#L5) |
| ev-c41a7e09b2d5 | tier1 | - | [runlog.jsonl line 6](runlog.jsonl#L6) |
| ev-e93b05d7a16f | gate | gate.check_patch | [runlog.jsonl line 7](runlog.jsonl#L7) |
| ev-0f5c28d9e4b1 | gate | gate.check_patch | [runlog.jsonl line 8](runlog.jsonl#L8) |
| ev-a7d24c6e01f8 | approval | approval.record | [runlog.jsonl line 9](runlog.jsonl#L9) |
| ev-4e7a1b3c9d20 | verify | verify.apply | [runlog.jsonl line 10](runlog.jsonl#L10) |
| ev-9f2c6a8e1b07 | verify | verify.run | [runlog.jsonl line 11](runlog.jsonl#L11) |
| ev-b6e10d4f72a9 | verify | verify.apply_and_check | [runlog.jsonl line 12](runlog.jsonl#L12) |
| ev-3c9d1e5a7b20 | sie.extract | human.extract | [runlog.jsonl line 14](runlog.jsonl#L14) |
| ev-5a0f7c2e9d14 | sie.extract | human.extract | [runlog.jsonl line 15](runlog.jsonl#L15) |
| ev-8e4b2d6f0a13 | sie.transcribe | human.transcribe | [runlog.jsonl line 16](runlog.jsonl#L16) |
| ev-087d9aeba641 | postmortem.source | read.incident | [runlog.jsonl line 18](runlog.jsonl#L18) |
| ev-5779a5ceb4be | postmortem.source | read.verdict | [runlog.jsonl line 19](runlog.jsonl#L19) |
| ev-0f8c84199392 | postmortem.source | read.apply | [runlog.jsonl line 20](runlog.jsonl#L20) |
| ev-a1c8eff4f9a8 | postmortem.source | read.verify | [runlog.jsonl line 21](runlog.jsonl#L21) |

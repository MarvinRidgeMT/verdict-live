# Postmortem: inc-df6ef30d970a

Generated 2026-12-01T00:00:00.000Z from `runs/inc-df6ef30d970a/` by `python -m postmortem`.
Blameless format: this describes what the system and the people in it saw and did, not who is at fault. Every statement in sections 1 to 5 cites the run-log evidence it comes from; values the evidence doesn't hold say “unknown”.

## 1. Summary

ContainerOOMKilled fired at 2026-12-01T19:10:59.417Z and the incident touched cartservice [ev-2a200296071c]. The most likely cause was `memory_limit_too_low` (score 1.00, one of 1 in a 90% coverage set) [ev-3e198873b018]. The proposed fix failed verify and was reverted [ev-c58bacb3c9a0].

## 2. Impact

- Affected services: cartservice [ev-2a200296071c, ev-bc7fa8ff4eb0].
- User-facing symptom: ContainerOOMKilled (warning) “Container server in pod boutique/cartservice-55f67b59c7-hgkws restarted in the last 5m; its last termination reason was OOMKilled.” [ev-2a200296071c].
- Start: 2026-12-01T19:10:59.417Z (ContainerOOMKilled fired first) [ev-2a200296071c].
- End: unknown (no verified fix or resolved alerts in the evidence).
- Duration: unknown.
- Peak error rate: unknown (no error-rate query in evidence).
- Peak p95 latency: unknown (no latency query in evidence).

## 3. Timeline

| Time (UTC) | Source | What happened | Evidence |
|---|---|---|---|
| 2026-12-01T19:10:59.417Z | alert | ContainerOOMKilled firing (warning): Container server in pod boutique/cartservice-55f67b59c7-hgkws restarted in the last 5m; its last termination reason was OOMKilled. | ev-150a53eff751 |
| 2026-12-01T19:11:40.000Z | human (chat) | “add to cart keeps erroring since about 7:10” — **confirmed** | ev-6a1d0c3e9f21 |
| 2026-12-01T19:12:05.181Z | platform | incident_build: built alerts=1, pods=2, events=42, log_pointers=3, trace_pointers=10, recent_commits=9 | ev-b29401708441 |
| 2026-12-01T19:12:06.519Z | agent | tier0.mock playbook.proceed: memory 24Mi -> 48Mi | ev-8c524d71aa69 |
| 2026-12-01T19:12:06.932Z | verify | verify.commit: committed 3a131958e8 (1 objects) | ev-25bb4eeb73bb |
| 2026-12-01T19:12:07.158Z | verify | verify.apply: applied as patcher | ev-341719f9b09d |
| 2026-12-01T19:12:15.000Z | human (chat) | “payment is down too” — **contradicted** | ev-b7e2f4a90c13 |
| 2026-12-01T19:12:30.000Z | human (voice) | “I bounced the cart pod once and it died again right away” — **unverifiable** | ev-0d93c5e1a7b4 |
| 2026-12-01T19:19:07.824Z | verify | verify.run: oom: fail (pods_ready, memory_headroom, rollout_complete, alerts_resolved) | ev-e6ec4dac1dc0 |
| 2026-12-01T19:19:38.399Z | verify | verify.undo: undo 3a131958e8: reverted=True back_to_prefix=True no_worse=True | ev-ea536c893b3d |
| 2026-12-01T19:19:38.401Z | verify | verify.apply_and_check: apply-and-check: reverted | ev-c58bacb3c9a0 |
| 2026-12-01T19:26:41.009Z | verify | verify.run: oom: fail (pods_ready, memory_headroom, rollout_complete) | ev-4befb89150be |

## 4. Root cause

- Agent decision: proceed at Tier 0 [ev-bc7fa8ff4eb0].
- Cause `memory_limit_too_low` scored 1.00 [ev-3e198873b018].
- The cause set is a conformal set at 90% target coverage [ev-bc7fa8ff4eb0].
- Agent finding: “cartservice-55f67b59c7-hgkws/server terminated with reason OOMKilled (exit 137); 4 restarts; memory limit 24Mi.” [ev-3e198873b018].
- Agent finding: “Tier 0 playbook: raise cartservice/server memory limit 24Mi -> 48Mi (2x) in boutique/cartservice.yaml.” [ev-3e198873b018].

## 5. Resolution

- Fix: change Deployment boutique/cartservice (diff below) [ev-bc7fa8ff4eb0].
- Approved by policy:auto-approve-if-gate-passes (mock agent: no safety gate) at 2026-12-01T19:12:06.517Z [ev-bc7fa8ff4eb0].
- Apply-and-check outcome: reverted (contract `oom`, commit 3a131958e8) [ev-c58bacb3c9a0].
- Failed checks: pods_ready, memory_headroom, rollout_complete, alerts_resolved [ev-c58bacb3c9a0].
- The fix was reverted in commit 7119115104; back to the pre-fix state: yes [ev-c58bacb3c9a0].
- Verify checks: 11 of 14 passed (contract `oom`, 2026-12-01T19:19:38.590Z to 2026-12-01T19:26:40.999Z) [ev-4befb89150be].
- Signatures: apply.json unsigned, verify.json unsigned [ev-4270d584507f, ev-7b1887d361d5].
- Durable check: unknown (not reported by verify).
- Scope check: unknown (not reported by verify).

````diff
--- a/platform/manifests/boutique/cartservice.yaml
+++ b/platform/manifests/boutique/cartservice.yaml
@@ -58,7 +58,7 @@
             memory: 24Mi
           limits:
             cpu: 500m
-            memory: 24Mi
+            memory: 48Mi
         readinessProbe:
           initialDelaySeconds: 15
           grpc:
````

## 6. What went well and what didn't

**Went well**

- Tier 0 handled the incident with zero frontier-model tokens [ev-bc7fa8ff4eb0].
- Telemetry confirmed 1 claim from people on call [ev-6a1d0c3e9f21].

**Didn't go well**

- The fix was reverted after verify failed (pods_ready, memory_headroom, rollout_complete, alerts_resolved) [ev-c58bacb3c9a0].
- Telemetry contradicted 1 claim from people on call: “payment is down too” [ev-b7e2f4a90c13].

## 7. Follow-ups

Rule-based suggestions from the cause and the checks; each needs an owner to accept it.

- Suggestion: set a memory alert at 80% of the container limit for cartservice [ev-3e198873b018].

## 8. Evidence index

| Evidence id | Component | Tool | Run-log line |
|---|---|---|---|
| ev-b29401708441 | platform | incident_build | [runlog.jsonl line 2](runlog.jsonl#L2) |
| ev-3e198873b018 | sie.mock | rule.container.oom_killed | [runlog.jsonl line 3](runlog.jsonl#L3) |
| ev-150a53eff751 | sie.mock | rule.alert.firing | [runlog.jsonl line 4](runlog.jsonl#L4) |
| ev-8c524d71aa69 | tier0.mock | playbook.proceed | [runlog.jsonl line 5](runlog.jsonl#L5) |
| ev-25bb4eeb73bb | verify | verify.commit | [runlog.jsonl line 6](runlog.jsonl#L6) |
| ev-341719f9b09d | verify | verify.apply | [runlog.jsonl line 7](runlog.jsonl#L7) |
| ev-e6ec4dac1dc0 | verify | verify.run | [runlog.jsonl line 8](runlog.jsonl#L8) |
| ev-ea536c893b3d | verify | verify.undo | [runlog.jsonl line 9](runlog.jsonl#L9) |
| ev-c58bacb3c9a0 | verify | verify.apply_and_check | [runlog.jsonl line 10](runlog.jsonl#L10) |
| ev-4befb89150be | verify | verify.run | [runlog.jsonl line 11](runlog.jsonl#L11) |
| ev-2a200296071c | postmortem.source | read.incident | [runlog.jsonl line 13](runlog.jsonl#L13) |
| ev-bc7fa8ff4eb0 | postmortem.source | read.verdict | [runlog.jsonl line 14](runlog.jsonl#L14) |
| ev-4270d584507f | postmortem.source | read.apply | [runlog.jsonl line 15](runlog.jsonl#L15) |
| ev-6a1d0c3e9f21 | sie.extract | human.extract | [runlog.jsonl line 16](runlog.jsonl#L16) |
| ev-b7e2f4a90c13 | sie.extract | human.extract | [runlog.jsonl line 17](runlog.jsonl#L17) |
| ev-0d93c5e1a7b4 | sie.transcribe | human.transcribe | [runlog.jsonl line 18](runlog.jsonl#L18) |
| ev-7b1887d361d5 | postmortem.source | read.verify | [runlog.jsonl line 20](runlog.jsonl#L20) |

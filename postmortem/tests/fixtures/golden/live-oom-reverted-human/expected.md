# Incident report: inc-df6ef30d970a

Run `run-6b32f177cdc5`. Generated 2026-12-01T00:00:00.000Z by `make report`.
Blameless format: this describes what the system and the people in it saw and did, not who is at fault. Every statement in sections 1 to 6 cites the run-log evidence it comes from, and every number in it appears in that evidence; values the evidence doesn't hold say “unknown”.

## 1. Verdict

| Field | Value | Evidence |
|---|---|---|
| Decision | fix applied, not verified (`fix_applied_unverified`) | ev-d9f3821cfacf |
| Outcome | fix reverted | ev-c58bacb3c9a0, ev-13a90b34d828 |
| Tier | 0 | ev-d9f3821cfacf |
| Cause set | `memory_limit_too_low` 1.00 at 90% coverage | ev-d9f3821cfacf |
| Frontier use | 0 in / 0 out tokens, $0.0000 (0 calls) | ev-08d88842d237 |
| Time to healthy | unknown | ev-d9f3821cfacf |
| Verify | failed (11 of 14 checks passed) | ev-e6ec4dac1dc0, ev-70038b0b4de2, ev-08d88842d237 |
| Provenance | unsigned | ev-13a90b34d828, ev-70038b0b4de2 |

## 2. Summary

ContainerOOMKilled fired at 2026-12-01T19:10:59.417Z and the incident touched cartservice [ev-ac4ffb9937cc]. The most likely cause was `memory_limit_too_low` (score 1.00, the only cause in a 90% coverage set) [ev-3e198873b018, ev-d9f3821cfacf, ev-08d88842d237]. The proposed fix failed verify and was reverted [ev-c58bacb3c9a0, ev-13a90b34d828].

## 3. Impact

- Affected services: cartservice [ev-ac4ffb9937cc, ev-d9f3821cfacf].
- User-facing symptom: ContainerOOMKilled (warning) “Container server in pod boutique/cartservice-55f67b59c7-hgkws restarted in the last 5m; its last termination reason was OOMKilled.” [ev-ac4ffb9937cc].
- Start: 2026-12-01T19:10:59.417Z (ContainerOOMKilled fired first) [ev-ac4ffb9937cc].
- End: unknown (no verified fix or resolved alerts in the evidence).
- Duration: unknown.
- Peak error rate: unknown (no error-rate query in evidence).
- Peak p95 latency: unknown (no latency query in evidence).

## 4. Timeline

| Time (UTC) | Source | What happened | Evidence |
|---|---|---|---|
| 2026-12-01T19:10:59.417Z | alert | ContainerOOMKilled firing (warning): Container server in pod boutique/cartservice-55f67b59c7-hgkws restarted in the last 5m; its last termination reason was OOMKilled. | ev-ac4ffb9937cc |
| 2026-12-01T19:11:40.000Z | human (chat) | “add to cart keeps erroring since about 7:10” — **confirmed** | ev-6a1d0c3e9f21 |
| 2026-12-01T19:12:06.519Z | agent | tier0.mock playbook.proceed: memory 24Mi -&gt; 48Mi | ev-8c524d71aa69 |
| 2026-12-01T19:12:06.932Z | verify | verify.commit: committed 3a131958e8 (1 objects) | ev-25bb4eeb73bb |
| 2026-12-01T19:12:07.158Z | verify | verify.apply: applied as patcher | ev-341719f9b09d |
| 2026-12-01T19:12:15.000Z | human (chat) | “payment is down too” — **contradicted** | ev-b7e2f4a90c13 |
| 2026-12-01T19:12:30.000Z | human (voice) | “I bounced the cart pod once and it died again right away” — **unverifiable** | ev-0d93c5e1a7b4 |
| 2026-12-01T19:19:07.824Z | verify | verify.run: oom: fail (pods\_ready, memory\_headroom, rollout\_complete, alerts\_resolved) | ev-e6ec4dac1dc0 |
| 2026-12-01T19:19:38.399Z | verify | verify.undo: undo 3a131958e8: reverted=True back\_to\_prefix=True no\_worse=True | ev-ea536c893b3d |
| 2026-12-01T19:19:38.401Z | verify | verify.apply\_and\_check: apply-and-check: reverted | ev-c58bacb3c9a0 |

## 5. Root cause

- Agent decision: `fix_applied_unverified` at Tier 0 [ev-d9f3821cfacf].
- Cause `memory_limit_too_low` scored 1.00 [ev-3e198873b018, ev-d9f3821cfacf].
- The cause set is a conformal set at 90% target coverage [ev-d9f3821cfacf].
- Agent findings: 2 not shown because the claim check failed; see verdict.json [ev-d9f3821cfacf, ev-08d88842d237].

## 6. Resolution

- Fix: change Deployment boutique/cartservice (diff below) [ev-d9f3821cfacf].
- Approved by `policy:auto-approve-if-gate-passes (mock agent: no safety gate)` at 2026-12-01T19:12:06.517Z [ev-d9f3821cfacf].
- Apply-and-check outcome: reverted (contract `oom`, commit `3a131958e8`) [ev-c58bacb3c9a0, ev-13a90b34d828].
- Failed checks: `pods_ready`, `memory_headroom`, `rollout_complete`, `alerts_resolved` [ev-c58bacb3c9a0, ev-13a90b34d828].
- The fix was reverted in commit `7119115104`; back to the pre-fix state: yes [ev-c58bacb3c9a0, ev-13a90b34d828].
- Verify checks: 11 of 14 passed (contract `oom`, 2026-12-01T19:19:38.590Z to 2026-12-01T19:26:40.999Z) [ev-e6ec4dac1dc0, ev-70038b0b4de2, ev-08d88842d237].
- Signatures: apply.json unsigned, verify.json unsigned [ev-13a90b34d828, ev-70038b0b4de2].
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

**What helped**

- Tier 0 handled the incident with zero frontier-model tokens [ev-d9f3821cfacf].
- Telemetry confirmed 1 claim from people on call [ev-6a1d0c3e9f21, ev-08d88842d237].

**What didn't**

- The fix was reverted after verify failed (`pods_ready`, `memory_headroom`, `rollout_complete`, `alerts_resolved`) [ev-c58bacb3c9a0, ev-13a90b34d828].
- Telemetry contradicted 1 claim from people on call: “payment is down too” [ev-b7e2f4a90c13, ev-08d88842d237].

## 7. Follow-ups

Rule-based suggestions from the cause and the checks; each needs an owner to accept it.

- Suggestion: set a memory alert at 80% of the container limit for `cartservice` [ev-3e198873b018].

## 8. Evidence index

| Evidence id | Component | Tool | Args digest | Run-log line |
|---|---|---|---|---|
| ev-3e198873b018 | sie.mock | rule.container.oom\_killed | 748f106e943869da | [line 3](../run-6b32f177cdc5/runlog.jsonl#L3) |
| ev-8c524d71aa69 | tier0.mock | playbook.proceed | e41ad6d0d47f4e52 | [line 5](../run-6b32f177cdc5/runlog.jsonl#L5) |
| ev-25bb4eeb73bb | verify | verify.commit | d05e03b3b87528a0 | [line 6](../run-6b32f177cdc5/runlog.jsonl#L6) |
| ev-341719f9b09d | verify | verify.apply | d9783061812a5541 | [line 7](../run-6b32f177cdc5/runlog.jsonl#L7) |
| ev-e6ec4dac1dc0 | verify | verify.run | 9ec80bcf3f8548da | [line 8](../run-6b32f177cdc5/runlog.jsonl#L8) |
| ev-ea536c893b3d | verify | verify.undo | d05e03b3b87528a0 | [line 9](../run-6b32f177cdc5/runlog.jsonl#L9) |
| ev-c58bacb3c9a0 | verify | verify.apply\_and\_check | bf318ec425093c65 | [line 10](../run-6b32f177cdc5/runlog.jsonl#L10) |
| ev-6a1d0c3e9f21 | sie.extract | human.extract | f881784f1fa17bc9 | [line 13](../run-6b32f177cdc5/runlog.jsonl#L13) |
| ev-b7e2f4a90c13 | sie.extract | human.extract | cb2a8c0ed57e6690 | [line 14](../run-6b32f177cdc5/runlog.jsonl#L14) |
| ev-0d93c5e1a7b4 | sie.transcribe | human.transcribe | 78abd706509b71b8 | [line 15](../run-6b32f177cdc5/runlog.jsonl#L15) |
| ev-ac4ffb9937cc | report.source | read.incident | 7fa40b5d341202f3 | [line 17](../run-6b32f177cdc5/runlog.jsonl#L17) |
| ev-d9f3821cfacf | report.source | read.verdict | 18444b2304e57a59 | [line 18](../run-6b32f177cdc5/runlog.jsonl#L18) |
| ev-13a90b34d828 | report.source | read.apply | 216ac3e69e6cace8 | [line 19](../run-6b32f177cdc5/runlog.jsonl#L19) |
| ev-70038b0b4de2 | report.source | read.verify | d9bb7e7f472750ab | [line 25](../run-6b32f177cdc5/runlog.jsonl#L25) |
| ev-08d88842d237 | report.derive | derive.values | 897a720e24e9b542 | [line 26](../run-6b32f177cdc5/runlog.jsonl#L26) |

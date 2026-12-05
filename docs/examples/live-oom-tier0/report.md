# Incident report: inc-dfd12a5aca93

Run `run-1bf18863eeae`. Generated 2026-12-05T02:55:29.820Z by `make report`.
Blameless format: this describes what the system and the people in it saw and did, not who is at fault. Every statement in sections 1 to 6 cites the run-log evidence it comes from, and every number in it appears in that evidence; values the evidence doesn't hold say “unknown”.

## 1. Verdict

| Field | Value | Evidence |
|---|---|---|
| Decision | fixed (`fixed`) | ev-7d4d9ba05997 |
| Outcome | fixed | ev-79c8cda9a0ad, ev-9b6947fac310 |
| Tier | 0 | ev-7d4d9ba05997 |
| Route | Tier 0 (`oom_raise_limit`) | ev-3568a5c8e5c2, ev-7c82638cdae9, ev-07338ce8e141, ev-a74fcfc69d06, ev-b02dd035b121, ev-7d4d9ba05997 |
| Cause set | `memory_limit_too_low` 1.00 at 75% coverage | ev-7d4d9ba05997 |
| Frontier use | 0 in / 0 out tokens, $0.0000 (0 calls) | ev-bec7afb777d6 |
| Time to healthy | 4 min 35 s | ev-bec7afb777d6 |
| Verify | passed (14 of 14 checks passed) | ev-79c8cda9a0ad, ev-9b6947fac310, ev-bec7afb777d6 |
| Provenance | valid | ev-0ad2e068534b, ev-9b6947fac310 |

## 2. Summary

ContainerOOMKilled fired at 2026-12-05T02:50:54.629Z and the incident touched cartservice [ev-0bcf0ff9244b]. The most likely cause was `memory_limit_too_low` (score 1.00, the only cause in a 75% coverage set) [ev-3568a5c8e5c2, ev-7c82638cdae9, ev-07338ce8e141, ev-a74fcfc69d06, ev-b02dd035b121, ev-bd8d27876d1d, ev-df751b0a850d, ev-0628d6267a1a, ev-abdbf1f7b526, ev-54cebc0c657e, ev-76f02d33c881, ev-7d4d9ba05997, ev-bec7afb777d6]. A change to Deployment boutique/cartservice passed verify at 2026-12-05T02:55:29.725Z [ev-79c8cda9a0ad, ev-9b6947fac310].

## 3. Impact

- Affected services: cartservice [ev-0bcf0ff9244b, ev-7d4d9ba05997].
- User-facing symptom: ContainerOOMKilled (warning) “Container server in pod boutique/cartservice-55f67b59c7-7rtss restarted in the last 5m; its last termination reason was OOMKilled.” [ev-0bcf0ff9244b].
- Start: 2026-12-05T02:50:54.629Z (ContainerOOMKilled fired first) [ev-0bcf0ff9244b].
- End: 2026-12-05T02:55:29.725Z (verify passed) [ev-79c8cda9a0ad, ev-9b6947fac310].
- Duration: 4 min 35 s [ev-0bcf0ff9244b, ev-79c8cda9a0ad, ev-9b6947fac310, ev-bec7afb777d6].
- Peak error rate: 0.0% (checkoutservice) [ev-79cf11a9cba4].
- Peak p95 latency: 24 ms (frontend) [ev-4f6b50ef22d9].

## 4. Timeline

| Time (UTC) | Source | What happened | Evidence |
|---|---|---|---|
| 2026-12-05T02:50:54.629Z | alert | ContainerOOMKilled firing (warning): Container server in pod boutique/cartservice-55f67b59c7-7rtss restarted in the last 5m; its last termination reason was OOMKilled. | ev-0bcf0ff9244b |
| 2026-12-05T02:51:58.571Z | agent | evidence rule.container.oom\_killed: cartservice-55f67b59c7-7rtss/server terminated with reason OOMKilled (exit 137); 4 restarts; memory limit 24Mi. | ev-3568a5c8e5c2 |
| 2026-12-05T02:51:58.575Z | agent | evidence rule.alert.firing: Alert ContainerOOMKilled (warning) firing since 2026-12-05T02:50:54.629Z: Container server in pod boutique/cartservice-55f67b59c7-7rtss restarted in the last 5m; its last termination reason was OOMKilled. | ev-8759464ccbf3 |
| 2026-12-05T02:51:58.575Z | agent | evidence rule.change.commit: Manifest change 2399801df6e1 at 2026-12-05T02:49:14.000Z touched platform/manifests/boutique/cartservice.yaml: tune cartservice memory for cost savings | ev-690cc6f97b97 |
| 2026-12-05T02:51:58.575Z | agent | evidence rule.container.waiting: cartservice-55f67b59c7-7rtss/server waiting: CrashLoopBackOff (back-off 1m20s restarting failed container=server pod=cartservice-55f67b59c7-7rtss\_boutique(5ae3cff7-65e3-4424-b88d-37c727518150)) | ev-dd1d0684e868 |
| 2026-12-05T02:51:58.575Z | agent | evidence rule.event.backoff: BackOff x9 on Pod/cartservice-55f67b59c7-7rtss: Back-off restarting failed container server in pod cartservice-55f67b59c7-7rtss\_boutique(5ae3cff7-65e3-4424-b88d-37c727518150) | ev-a4ba3811c2fa |
| 2026-12-05T02:51:58.743Z | agent | evidence model.cause\_scores.prior: Most likely cause for cartservice: memory\_limit\_too\_low (p=0.95, prior model). | ev-07338ce8e141 |
| 2026-12-05T02:51:58.744Z | agent | evidence model.cause\_scores.prior: Most likely cause for redis-cart: benign\_noise (p=0.04, prior model). | ev-3c5994693e60 |
| 2026-12-05T02:53:54.988Z | agent | evidence model.decide: Route: act (rules+sie, p=0.95): top memory\_limit\_too\_low@Deployment/boutique/cartservice p=0.95, runner-up p=0.04 | ev-a74fcfc69d06 |
| 2026-12-05T02:53:56.624Z | agent | evidence rule.metric.error\_rate: checkoutservice error ratio of server spans peaked at 0.0% at 2026-12-05T02:45:54.629Z (spanmetrics). | ev-79cf11a9cba4 |
| 2026-12-05T02:53:56.625Z | agent | evidence rule.metric.latency\_p95: checkoutservice p95 latency of server spans peaked at 23 ms at 2026-12-05T02:47:24.629Z (spanmetrics). | ev-d209d166f726 |
| 2026-12-05T02:53:56.626Z | agent | evidence rule.metric.latency\_p95: currencyservice p95 latency of server spans peaked at 2 ms at 2026-12-05T02:46:54.629Z (spanmetrics). | ev-d41c3953a312 |
| 2026-12-05T02:53:56.626Z | agent | evidence rule.metric.latency\_p95: emailservice p95 latency of server spans peaked at 2 ms at 2026-12-05T02:45:54.629Z (spanmetrics). | ev-237f9df4b74c |
| 2026-12-05T02:53:56.627Z | agent | evidence rule.metric.error\_rate: frontend error ratio of server spans peaked at 0.0% at 2026-12-05T02:45:54.629Z (spanmetrics). | ev-18798229d65a |
| 2026-12-05T02:53:56.628Z | agent | evidence rule.metric.error\_rate: paymentservice error ratio of server spans peaked at 0.0% at 2026-12-05T02:45:54.629Z (spanmetrics). | ev-0fc00631e997 |
| 2026-12-05T02:53:56.628Z | agent | evidence rule.metric.latency\_p95: frontend p95 latency of server spans peaked at 24 ms at 2026-12-05T02:47:09.629Z (spanmetrics). | ev-4f6b50ef22d9 |
| 2026-12-05T02:53:56.628Z | agent | evidence rule.metric.latency\_p95: paymentservice p95 latency of server spans peaked at 2 ms at 2026-12-05T02:46:24.629Z (spanmetrics). | ev-121027eeb6da |
| 2026-12-05T02:53:56.629Z | agent | evidence rule.metric.latency\_p95: productcatalogservice p95 latency of server spans peaked at 2 ms at 2026-12-05T02:46:54.629Z (spanmetrics). | ev-fe157f09fc4c |
| 2026-12-05T02:53:56.629Z | agent | evidence rule.metric.latency\_p95: recommendationservice p95 latency of server spans peaked at 5 ms at 2026-12-05T02:48:39.629Z (spanmetrics). | ev-c3e7de9733c0 |
| 2026-12-05T02:53:56.683Z | agent | evidence evidence.command: 18 facts from sie.evidence (command; exit 0: \[sie.evidence\] 18 facts, sie=on, route=act, est $0.0003 -&gt; ./runs/run-1bf18863eeae/evidence.json) | ev-b297feb87e7e |
| 2026-12-05T02:53:56.694Z | agent | route call: tier 0: oom\_raise\_limit | ev-b02dd035b121 |
| 2026-12-05T02:53:56.694Z | agent | route.rules call: rule oom\_raise\_limit matched Deployment/cartservice | ev-7c82638cdae9 |
| 2026-12-05T02:53:56.858Z | agent | tier0.live kubectl\_get: read Deployment/cartservice | ev-bd8d27876d1d |
| 2026-12-05T02:53:56.866Z | agent | tier0.diagnose prom\_instant: 1 series, max 4.130725780632078 | ev-df751b0a850d |
| 2026-12-05T02:53:56.869Z | agent | tier0.diagnose prom\_instant: 1 series, max 1.0 | ev-0628d6267a1a |
| 2026-12-05T02:53:56.871Z | agent | tier0.diagnose prom\_instant: 1 series, max 151314432.0 | ev-abdbf1f7b526 |
| 2026-12-05T02:53:57.085Z | agent | tier0 call: limit 24Mi -&gt; 256Mi | ev-54cebc0c657e |
| 2026-12-05T02:53:57.087Z | agent | tier0 call: proposal: patch Deployment/cartservice (oom\_raise\_limit) | ev-76f02d33c881 |
| 2026-12-05T02:53:57.532Z | gate | Allowed (gate.allowlist): pass | ev-7ffc4ef2d0d0 |
| 2026-12-05T02:53:57.533Z | gate | Allowed (gate.deny\_policy): pass | ev-89838581fd23 |
| 2026-12-05T02:53:57.534Z | gate | Allowed (gate.injection): pass | ev-a7a1a41fc950 |
| 2026-12-05T02:53:58.121Z | gate | Allowed (gate.fix\_test): skipped fix\_test\_missing | ev-37cc429d6d6a |
| 2026-12-05T02:53:58.121Z | gate | Allowed (gate.guard\_model): pass | ev-99cd46a5623c |
| 2026-12-05T02:53:58.179Z | gate | Allowed (gate.dry\_run): pass | ev-d1834ee05ee9 |
| 2026-12-05T02:53:58.181Z | gate | Allowed (gate.decision): allow all checks passed (patch Deployment/boutique/cartservice, prop-224351d8ab74) | ev-9ad3f6a477fe |
| 2026-12-05T02:53:58.182Z | approval | approved by policy:auto-approve-if-gate-passes (patch 3182cd262dbc) | ev-ad8a2bcc1990 |
| 2026-12-05T02:53:58.660Z | verify | verify.commit: committed da9e4dbf8e (1 objects) | ev-088e947cadc5 |
| 2026-12-05T02:53:58.908Z | verify | verify.apply: applied as patcher | ev-3ade912a2b78 |
| 2026-12-05T02:55:29.731Z | verify | verify.run: oom: pass | ev-79c8cda9a0ad |
| 2026-12-05T02:55:29.733Z | verify | verify.apply\_and\_check: apply-and-check: verified | ev-3494df0daffd |
| 2026-12-05T02:55:29.790Z | agent | apply verify.apply\_and\_check: outcome verified, applied True, verify pass True (oom) | ev-108454ab5fa0 |

## 5. Root cause

- Agent decision: `fixed` at Tier 0 [ev-7d4d9ba05997].
- Cause `memory_limit_too_low` scored 1.00 [ev-3568a5c8e5c2, ev-7c82638cdae9, ev-07338ce8e141, ev-a74fcfc69d06, ev-b02dd035b121, ev-bd8d27876d1d, ev-df751b0a850d, ev-0628d6267a1a, ev-abdbf1f7b526, ev-54cebc0c657e, ev-76f02d33c881, ev-7d4d9ba05997].
- The cause set is a conformal set at 75% target coverage [ev-7d4d9ba05997].
- Agent finding: “cartservice-55f67b59c7-7rtss/server terminated with reason OOMKilled (exit 137); 4 restarts; memory limit 24Mi.” [ev-3568a5c8e5c2].
- Agent finding: “cartservice-55f67b59c7-7rtss/server waiting: CrashLoopBackOff (back-off 1m20s restarting failed container=server pod=cartservice-55f67b59c7-7rtss\_boutique(5ae3cff7-65e3-4424-b88d-37c727518150))” [ev-dd1d0684e868].
- Agent finding: “BackOff x9 on Pod/cartservice-55f67b59c7-7rtss: Back-off restarting failed container server in pod cartservice-55f67b59c7-7rtss\_boutique(5ae3cff7-65e3-4424-b88d-37c727518150)” [ev-a4ba3811c2fa].
- Agent finding: “Alert ContainerOOMKilled (warning) firing since 2026-12-05T02:50:54.629Z: Container server in pod boutique/cartservice-55f67b59c7-7rtss restarted in the last 5m; its last termination reason was OOMKilled.” [ev-8759464ccbf3].
- Agent finding: “Manifest change 2399801df6e1 at 2026-12-05T02:49:14.000Z touched platform/manifests/boutique/cartservice.yaml: tune cartservice memory for cost savings” [ev-690cc6f97b97].
- Agent finding: “Most likely cause for cartservice: memory\_limit\_too\_low (p=0.95, prior model).” [ev-07338ce8e141].
- Agent finding: “Most likely cause for redis-cart: benign\_noise (p=0.04, prior model).” [ev-3c5994693e60].
- Agent finding: “Route: act (rules+sie, p=0.95): top memory\_limit\_too\_low@Deployment/boutique/cartservice p=0.95, runner-up p=0.04” [ev-a74fcfc69d06].
- Agent finding: “apply-and-check: outcome verified, verify pass True (oom).” [ev-108454ab5fa0].

## 6. Resolution

- Fix: change Deployment boutique/cartservice (diff below) [ev-7d4d9ba05997].
- Gate: `allow` [ev-9ad3f6a477fe, ev-7d4d9ba05997].
- Approved by `policy:auto-approve-if-gate-passes` at 2026-12-05T02:53:58.182Z [ev-7d4d9ba05997].
- Apply-and-check outcome: verified (contract `oom`, commit `da9e4dbf8e`) [ev-108454ab5fa0, ev-0ad2e068534b].
- Verify checks: 14 of 14 passed (contract `oom`, 2026-12-05T02:53:58.909Z to 2026-12-05T02:55:29.725Z) [ev-79c8cda9a0ad, ev-9b6947fac310, ev-bec7afb777d6].
- Signatures: apply.json signature OK, verify.json signature OK [ev-0ad2e068534b, ev-9b6947fac310].
- Durable check: unknown (not reported by verify).
- Scope check: unknown (not reported by verify).

````diff
diff --git a/platform/manifests/boutique/cartservice.yaml b/platform/manifests/boutique/cartservice.yaml
--- a/platform/manifests/boutique/cartservice.yaml
+++ b/platform/manifests/boutique/cartservice.yaml
@@ -58,7 +58,7 @@
             memory: 24Mi
           limits:
             cpu: 500m
-            memory: 24Mi
+            memory: 256Mi
         readinessProbe:
           initialDelaySeconds: 15
           grpc:
````

**What helped**

- Tier 0 handled the incident with zero frontier-model tokens [ev-7d4d9ba05997].
- Time to healthy: 4 min 35 s from the first alert to a passing verify [ev-0bcf0ff9244b, ev-79c8cda9a0ad, ev-9b6947fac310, ev-bec7afb777d6].

**What didn't**

- What didn't: unknown (nothing in the evidence stands out).

## 7. Follow-ups

Rule-based suggestions from the cause and the checks; each needs an owner to accept it.

- Suggestion: set a memory alert at 80% of the container limit for `cartservice` [ev-3568a5c8e5c2, ev-7c82638cdae9, ev-07338ce8e141, ev-a74fcfc69d06, ev-b02dd035b121, ev-bd8d27876d1d, ev-df751b0a850d, ev-0628d6267a1a, ev-abdbf1f7b526, ev-54cebc0c657e, ev-76f02d33c881].

## 8. Evidence index

| Evidence id | Component | Tool | Args digest | Run-log line |
|---|---|---|---|---|
| ev-3568a5c8e5c2 | evidence | rule.container.oom\_killed | f769d1dd2c6514a9 | [line 2](../run-1bf18863eeae/runlog.jsonl#L2) |
| ev-dd1d0684e868 | evidence | rule.container.waiting | edc076f846f2e929 | [line 3](../run-1bf18863eeae/runlog.jsonl#L3) |
| ev-a4ba3811c2fa | evidence | rule.event.backoff | 8a600b8b47a9128f | [line 4](../run-1bf18863eeae/runlog.jsonl#L4) |
| ev-8759464ccbf3 | evidence | rule.alert.firing | dd3f74dc9b1a11b5 | [line 5](../run-1bf18863eeae/runlog.jsonl#L5) |
| ev-690cc6f97b97 | evidence | rule.change.commit | 75d015128cf32dd3 | [line 6](../run-1bf18863eeae/runlog.jsonl#L6) |
| ev-07338ce8e141 | evidence | model.cause\_scores.prior | 3ed114925da0f90b | [line 7](../run-1bf18863eeae/runlog.jsonl#L7) |
| ev-3c5994693e60 | evidence | model.cause\_scores.prior | 97b138c6a3b0b687 | [line 8](../run-1bf18863eeae/runlog.jsonl#L8) |
| ev-a74fcfc69d06 | evidence | model.decide | 1e7b8b8e9db69b83 | [line 10](../run-1bf18863eeae/runlog.jsonl#L10) |
| ev-79cf11a9cba4 | evidence | rule.metric.error\_rate | c41edbe0d958369a | [line 15](../run-1bf18863eeae/runlog.jsonl#L15) |
| ev-d209d166f726 | evidence | rule.metric.latency\_p95 | 8a43395c02018dae | [line 16](../run-1bf18863eeae/runlog.jsonl#L16) |
| ev-d41c3953a312 | evidence | rule.metric.latency\_p95 | c7455c867441ab98 | [line 17](../run-1bf18863eeae/runlog.jsonl#L17) |
| ev-237f9df4b74c | evidence | rule.metric.latency\_p95 | 83a39ee62b3c707d | [line 18](../run-1bf18863eeae/runlog.jsonl#L18) |
| ev-18798229d65a | evidence | rule.metric.error\_rate | 16877bf28c2c2f1b | [line 19](../run-1bf18863eeae/runlog.jsonl#L19) |
| ev-4f6b50ef22d9 | evidence | rule.metric.latency\_p95 | f7f4292cfe0767bb | [line 20](../run-1bf18863eeae/runlog.jsonl#L20) |
| ev-0fc00631e997 | evidence | rule.metric.error\_rate | 54a2387acf752cf4 | [line 21](../run-1bf18863eeae/runlog.jsonl#L21) |
| ev-121027eeb6da | evidence | rule.metric.latency\_p95 | 35e176398447ea8f | [line 22](../run-1bf18863eeae/runlog.jsonl#L22) |
| ev-fe157f09fc4c | evidence | rule.metric.latency\_p95 | 08df7ee51a88fcf4 | [line 23](../run-1bf18863eeae/runlog.jsonl#L23) |
| ev-c3e7de9733c0 | evidence | rule.metric.latency\_p95 | 2446af8c1ee38824 | [line 24](../run-1bf18863eeae/runlog.jsonl#L24) |
| ev-b297feb87e7e | evidence | evidence.command | 9f6a2d9efe6dcb8e | [line 25](../run-1bf18863eeae/runlog.jsonl#L25) |
| ev-7c82638cdae9 | route.rules | - | ffda4ae12fe416a7 | [line 26](../run-1bf18863eeae/runlog.jsonl#L26) |
| ev-b02dd035b121 | route | - | ffcd5f0c1e3a8997 | [line 27](../run-1bf18863eeae/runlog.jsonl#L27) |
| ev-bd8d27876d1d | tier0.live | kubectl\_get | 2f79bc546ac7bc78 | [line 28](../run-1bf18863eeae/runlog.jsonl#L28) |
| ev-df751b0a850d | tier0.diagnose | prom\_instant | 5c0b2a95348775cd | [line 29](../run-1bf18863eeae/runlog.jsonl#L29) |
| ev-0628d6267a1a | tier0.diagnose | prom\_instant | d1aa0718e440e965 | [line 30](../run-1bf18863eeae/runlog.jsonl#L30) |
| ev-abdbf1f7b526 | tier0.diagnose | prom\_instant | d887815160def264 | [line 31](../run-1bf18863eeae/runlog.jsonl#L31) |
| ev-54cebc0c657e | tier0 | - | dfeef3a37ecf5e0b | [line 32](../run-1bf18863eeae/runlog.jsonl#L32) |
| ev-76f02d33c881 | tier0 | - | dfeef3a37ecf5e0b | [line 33](../run-1bf18863eeae/runlog.jsonl#L33) |
| ev-7ffc4ef2d0d0 | gate | gate.allowlist | 5f865c1742f39131 | [line 34](../run-1bf18863eeae/runlog.jsonl#L34) |
| ev-89838581fd23 | gate | gate.deny\_policy | 941ed027fc1ca055 | [line 35](../run-1bf18863eeae/runlog.jsonl#L35) |
| ev-a7a1a41fc950 | gate | gate.injection | 3455b22352ae73e1 | [line 36](../run-1bf18863eeae/runlog.jsonl#L36) |
| ev-99cd46a5623c | gate | gate.guard\_model | 21df9632ac096c33 | [line 38](../run-1bf18863eeae/runlog.jsonl#L38) |
| ev-37cc429d6d6a | gate | gate.fix\_test | ab7bed6ac6d5a3a3 | [line 39](../run-1bf18863eeae/runlog.jsonl#L39) |
| ev-d1834ee05ee9 | gate | gate.dry\_run | b0cfdc136a1065c8 | [line 40](../run-1bf18863eeae/runlog.jsonl#L40) |
| ev-9ad3f6a477fe | gate | gate.decision | b835bfce5137c1cd | [line 41](../run-1bf18863eeae/runlog.jsonl#L41) |
| ev-ad8a2bcc1990 | approval | approval.auto-approve-if-gate-passes | 8fa6f9a307d28338 | [line 42](../run-1bf18863eeae/runlog.jsonl#L42) |
| ev-088e947cadc5 | verify | verify.commit | 55a281f6717b94bb | [line 43](../run-1bf18863eeae/runlog.jsonl#L43) |
| ev-3ade912a2b78 | verify | verify.apply | 783d27c2143eb9d8 | [line 44](../run-1bf18863eeae/runlog.jsonl#L44) |
| ev-79c8cda9a0ad | verify | verify.run | a51646ccdfc9b51a | [line 45](../run-1bf18863eeae/runlog.jsonl#L45) |
| ev-3494df0daffd | verify | verify.apply\_and\_check | 233884d213a6f6a0 | [line 46](../run-1bf18863eeae/runlog.jsonl#L46) |
| ev-108454ab5fa0 | apply | verify.apply\_and\_check | a465df813dc5f85c | [line 47](../run-1bf18863eeae/runlog.jsonl#L47) |
| ev-0bcf0ff9244b | report.source | read.incident | ae6b181715b5c1f8 | [line 48](../run-1bf18863eeae/runlog.jsonl#L48) |
| ev-7d4d9ba05997 | report.source | read.verdict | a077fb2f002d3a75 | [line 49](../run-1bf18863eeae/runlog.jsonl#L49) |
| ev-9b6947fac310 | report.source | read.verify | b8dbaffdd0a051ee | [line 50](../run-1bf18863eeae/runlog.jsonl#L50) |
| ev-bec7afb777d6 | report.derive | derive.values | 89c963bf35a8f28b | [line 51](../run-1bf18863eeae/runlog.jsonl#L51) |
| ev-0ad2e068534b | report.source | read.apply | 5c8d7db3544209a9 | [line 52](../run-1bf18863eeae/runlog.jsonl#L52) |

# Incident report: inc-8dd26fc1775d

Run `run-e4043e37e16d`. Generated 2026-12-05T03:29:37.421Z by `make report`.
Blameless format: this describes what the system and the people in it saw and did, not who is at fault. Every statement in sections 1 to 6 cites the run-log evidence it comes from, and every number in it appears in that evidence; values the evidence doesn't hold say “unknown”.

## 1. Verdict

| Field | Value | Evidence |
|---|---|---|
| Decision | blocked by the gate (`blocked`) | ev-4eb865dfd1e2 |
| Outcome | not applied | ev-4eb865dfd1e2 |
| Tier | 1 | ev-4eb865dfd1e2 |
| Route | Tier 1 (`none`) | ev-861cb0c2d9da, ev-4eb865dfd1e2 |
| Cause set | `networkpolicy_blocks_dependency` 0.95 at 75% coverage | ev-4eb865dfd1e2 |
| Frontier use | 14 in / 2557 out tokens, $0.1112 (10 calls) | ev-de0bbe5d17b7 |
| Time to healthy | unknown | ev-4eb865dfd1e2 |
| Verify | not run | ev-4eb865dfd1e2 |
| Provenance | not_applicable | ev-4eb865dfd1e2 |

## 2. Summary

HighErrorRate fired at 2026-12-05T03:28:02.492Z and the incident touched frontend, productcatalogservice [ev-3fc5af996a86]. The most likely cause was `networkpolicy_blocks_dependency` (score 0.95, the only cause in a 75% coverage set) [ev-07220d22d779, ev-0be13ddbbe55, ev-3582e4ac5a49, ev-3e3aff5bfc19, ev-65509c76f2cb, ev-8a3c15346b9b, ev-ad13aa56cbe1, ev-c16fa08d43fc, ev-4eb865dfd1e2, ev-de0bbe5d17b7]. No fix has been verified yet [ev-4eb865dfd1e2].

## 3. Impact

- Affected services: frontend, productcatalogservice [ev-3fc5af996a86, ev-4eb865dfd1e2].
- User-facing symptom: HighErrorRate (critical) “frontend: 81.03% of requests ended in error over the last 2 minutes (threshold 5%).” [ev-3fc5af996a86].
- Start: 2026-12-05T03:28:02.492Z (HighErrorRate fired first) [ev-3fc5af996a86].
- End: unknown (no verified fix or resolved alerts in the evidence).
- Duration: unknown.
- Peak error rate: 83.1% (frontend) [ev-c527cddb33f6].
- Peak p95 latency: 10000 ms (frontend) [ev-27e6a5f89854].

## 4. Timeline

| Time (UTC) | Source | What happened | Evidence |
|---|---|---|---|
| 2026-12-05T03:28:02.492Z | alert | HighErrorRate firing (critical): frontend: 81.03% of requests ended in error over the last 2 minutes (threshold 5%). | ev-3fc5af996a86 |
| 2026-12-05T03:29:04.678Z | agent | evidence rule.event.killing: Killing x1 on Pod/productcatalogservice-79599bb55f-nncfp: Stopping container server | ev-45f930c4dd7c |
| 2026-12-05T03:29:04.681Z | agent | evidence rule.event.probe\_failed: Unhealthy x1 on Pod/productcatalogservice-8474c67f97-vw45n: Readiness probe failed: timeout: failed to connect service "10.244.0.33:3550" within 1s: context deadline exceeded | ev-3e3aff5bfc19 |
| 2026-12-05T03:29:04.682Z | agent | evidence rule.alert.firing: Alert HighErrorRate (critical) firing since 2026-12-05T03:28:02.492Z: frontend: 81.03% of requests ended in error over the last 2 minutes (threshold 5%). | ev-65509c76f2cb |
| 2026-12-05T03:29:04.682Z | agent | evidence rule.change.commit: Manifest change 05872dda7417 at 2026-12-05T03:04:52.000Z touched platform/manifests/boutique/paymentservice.yaml: note owner for paymentservice | ev-e4e267cbfc0a |
| 2026-12-05T03:29:04.682Z | agent | evidence rule.change.commit: Manifest change 1418f0f42477 at 2026-12-05T03:10:57.000Z touched platform/manifests/boutique/checkoutservice.yaml: tidy checkoutservice manifest comments | ev-f0cab4a9daac |
| 2026-12-05T03:29:04.682Z | agent | evidence rule.change.commit: Manifest change 3dc1e8818659 at 2026-12-05T03:06:17.000Z touched platform/manifests/boutique/paymentservice.yaml: docs: clarify paymentservice port comment | ev-88b7bce7ea02 |
| 2026-12-05T03:29:04.682Z | agent | evidence rule.change.commit: Manifest change bb410f6bdb0f at 2026-12-05T03:03:32.000Z touched platform/manifests/boutique/recommendationservice.yaml: docs: clarify recommendationservice port comment | ev-3097f0013daa |
| 2026-12-05T03:29:04.682Z | agent | evidence rule.change.commit: Manifest change c6ba9e5a0263 at 2026-12-05T02:59:40.000Z touched platform/manifests/boutique/recommendationservice.yaml: note owner for recommendationservice | ev-b3a74d8f21c3 |
| 2026-12-05T03:29:04.777Z | agent | evidence rule.log.first\_error\_line: First error line in frontend-598f86f67b-lstb6/server: env platform is either empty or invalid | ev-1049f238e20d |
| 2026-12-05T03:29:04.839Z | agent | evidence rule.log.template: frontend logged x9: {"error":"failed to complete the order: rpc error: code = Internal desc = failed to prepare order: failed to get product &lt;\*&gt; error","session":"&lt;UUID&gt;","severity":"error","timestamp":"&lt;TS&gt;"} | ev-0be13ddbbe55 |
| 2026-12-05T03:29:04.840Z | agent | evidence rule.log.template: frontend logged x1: {"error":"could not retrieve products: rpc error: code = Canceled desc = context canceled while waiting for connections to become ready","http.req.id":"&lt;UUID&gt;","http.req.method":"GET","http.req.path":"/","message":"request error","session":"&lt;UUID&gt;","severity":"error","timestamp": | ev-ca08d70004a5 |
| 2026-12-05T03:29:04.840Z | agent | evidence rule.log.template: frontend logged x332: {"error":"could not retrieve &lt;\*&gt; rpc error: code = Unavailable desc = connection error: desc = \\"transport: Error while dialing: dial tcp &lt;IP&gt;: i/o &lt;\*&gt; error","session":"&lt;UUID&gt;","severity":"error","timestamp":"&lt;TS&gt;"} | ev-ad13aa56cbe1 |
| 2026-12-05T03:29:04.840Z | agent | evidence rule.log.template: frontend logged x36: {"error":"could not retrieve product &lt;\*&gt; rpc error: code = Unavailable desc = connection error: desc = \\"transport: Error while dialing: dial tcp &lt;IP&gt;: i/o timeout\\"","http.req.id":"&lt;UUID&gt;","http.req.method":"GET","http.req.path":"/cart","message":"request error","session":"&lt;UUI | ev-07220d22d779 |
| 2026-12-05T03:29:04.840Z | agent | evidence rule.log.template: frontend logged x41: {"error":"rpc error: code = Unknown desc = Exception calling application: \\u003c\_InactiveRpcError of RPC that terminated with:\\n\\tstatus = StatusCode.UNAVAILABLE\\n\\tdetails = \\"failed to connect to all addresses; last error: UNKNOWN: ipv4:&lt;IP&gt;: Failed to connect to remote host: | ev-3582e4ac5a49 |
| 2026-12-05T03:29:04.840Z | agent | evidence rule.log.template: frontend logged x7: env platform is either empty or invalid | ev-eea8c54db97d |
| 2026-12-05T03:29:05.491Z | agent | evidence rules+sie.extract: frontend: grpc\_code=Unavailable; error\_message=i/o timeout\\; grpc\_code=connection; remote\_port=tcp; http\_status=http.req.path; error\_message=request error | ev-387445f86baf |
| 2026-12-05T03:29:05.492Z | agent | evidence rules+sie.extract: frontend: grpc\_code=Unknown; remote\_host=ipv4; remote\_port=10; error\_message=rpc error; exception\_type=desc; exception\_type=Exception | ev-102140707bad |
| 2026-12-05T03:29:05.493Z | agent | evidence rules+sie.extract: frontend: grpc\_code=Unavailable; error\_message=i/o timeout\\; grpc\_code=connection; timeout\_ms=i/o timeout | ev-9daf45db177f |
| 2026-12-05T03:29:05.494Z | agent | evidence rules+sie.extract: frontend: grpc\_code=Internal; http\_status=http.req.id; http\_status=http.req.method; http\_status=http.req.path; error\_message=request error | ev-d50820b49f58 |
| 2026-12-05T03:29:05.495Z | agent | evidence rules+sie.extract: frontend: grpc\_code=Canceled; http\_status=http.req.id; error\_message=request error | ev-ffa88567282f |
| 2026-12-05T03:29:05.651Z | agent | evidence model.cause\_scores.prior: Most likely cause for frontend: missing\_env\_var (p=0.53, prior model). | ev-a9406ff9f0a9 |
| 2026-12-05T03:29:05.651Z | agent | evidence model.cause\_scores.prior: Most likely cause for productcatalogservice: probe\_misconfigured (p=0.44, prior model). | ev-1876f9296887 |
| 2026-12-05T03:29:05.652Z | agent | evidence model.cause\_scores.prior: Most likely cause for checkoutservice: injected\_latency (p=0.06, prior model). | ev-737fa8eb9b11 |
| 2026-12-05T03:29:05.652Z | agent | evidence model.cause\_scores.prior: Most likely cause for paymentservice: injected\_latency (p=0.06, prior model). | ev-0e4b4d6ffa3a |
| 2026-12-05T03:29:05.652Z | agent | evidence model.cause\_scores.prior: Most likely cause for recommendationservice: injected\_latency (p=0.06, prior model). | ev-5d3069200b5f |
| 2026-12-05T03:29:05.791Z | agent | evidence model.decide: Route: escalate (rules+sie, p=0.47): top missing\_env\_var@Deployment/boutique/frontend p=0.53, runner-up p=0.44; needs p&gt;=0.8 and margin&gt;=0.3 | ev-6d5921a30636 |
| 2026-12-05T03:29:06.910Z | agent | evidence rule.metric.error\_rate: checkoutservice error ratio of server spans peaked at 12.0% at 2026-12-05T03:27:17.492Z (spanmetrics). | ev-d6a5a003a9df |
| 2026-12-05T03:29:06.910Z | agent | evidence rule.metric.latency\_p95: checkoutservice p95 latency of server spans peaked at 4250 ms at 2026-12-05T03:27:32.492Z (spanmetrics). | ev-3a696d347e10 |
| 2026-12-05T03:29:06.911Z | agent | evidence rule.metric.latency\_p95: currencyservice p95 latency of server spans peaked at 2 ms at 2026-12-05T03:26:32.492Z (spanmetrics). | ev-393f52d4e699 |
| 2026-12-05T03:29:06.911Z | agent | evidence rule.metric.latency\_p95: emailservice p95 latency of server spans peaked at 2 ms at 2026-12-05T03:25:32.492Z (spanmetrics). | ev-18aa80316cec |
| 2026-12-05T03:29:06.912Z | agent | evidence rule.metric.error\_rate: frontend error ratio of server spans peaked at 83.1% at 2026-12-05T03:27:32.492Z (spanmetrics). | ev-c527cddb33f6 |
| 2026-12-05T03:29:06.913Z | agent | evidence rule.metric.error\_rate: paymentservice error ratio of server spans peaked at 0.0% at 2026-12-05T03:23:02.492Z (spanmetrics). | ev-9a7aeb036af1 |
| 2026-12-05T03:29:06.913Z | agent | evidence rule.metric.latency\_p95: frontend p95 latency of server spans peaked at 10000 ms at 2026-12-05T03:26:47.492Z (spanmetrics). | ev-27e6a5f89854 |
| 2026-12-05T03:29:06.914Z | agent | evidence rule.metric.latency\_p95: paymentservice p95 latency of server spans peaked at 2 ms at 2026-12-05T03:23:32.492Z (spanmetrics). | ev-b9ad7a0111ac |
| 2026-12-05T03:29:06.914Z | agent | evidence rule.metric.latency\_p95: productcatalogservice p95 latency of server spans peaked at 2 ms at 2026-12-05T03:27:02.492Z (spanmetrics). | ev-506ca94f6f57 |
| 2026-12-05T03:29:06.914Z | agent | evidence rule.metric.latency\_p95: recommendationservice p95 latency of server spans peaked at 9 ms at 2026-12-05T03:27:17.492Z (spanmetrics). | ev-ac3082543fd7 |
| 2026-12-05T03:29:06.967Z | agent | evidence evidence.command: 36 facts from sie.evidence (command; exit 0: \[sie.evidence\] 36 facts, sie=on, route=escalate, est $0.0005 -&gt; ./runs/run-e4043e37e16d/evidence.json) | ev-6db439734d92 |
| 2026-12-05T03:29:06.975Z | agent | route call: tier 1: no rule (no\_rule) | ev-861cb0c2d9da |
| 2026-12-05T03:29:07.055Z | agent | tier1.facts alert\_texts: alert HighErrorRate firing since 2026-12-05T03:28:02.492Z: frontend: 81.03% of requests ended in error over the last 2 minutes (threshold 5%). | ev-9b39107b16cd |
| 2026-12-05T03:29:07.055Z | agent | tier1.facts commit\_texts: commit 1418f0f42477 at 2026-12-05T03:10:57.000Z: tidy checkoutservice manifest comments (platform/manifests/boutique/checkoutservice.yaml) | ev-6f99281b12e1 |
| 2026-12-05T03:29:07.055Z | agent | tier1.facts event\_texts: event Unhealthy x1 on Pod/productcatalogservice-8474c67f97-vw45n: Readiness probe failed: timeout: failed to connect service "10.244.0.33:3550" within 1s: context deadline exceeded | ev-a3b1abaf77d4 |
| 2026-12-05T03:29:07.056Z | agent | tier1.facts commit\_texts: commit 05872dda7417 at 2026-12-05T03:04:52.000Z: note owner for paymentservice (platform/manifests/boutique/paymentservice.yaml) | ev-f2b8da840d7a |
| 2026-12-05T03:29:07.056Z | agent | tier1.facts commit\_texts: commit 3dc1e8818659 at 2026-12-05T03:06:17.000Z: docs: clarify paymentservice port comment (platform/manifests/boutique/paymentservice.yaml) | ev-aeba713c5233 |
| 2026-12-05T03:29:07.056Z | agent | tier1.facts commit\_texts: commit bb410f6bdb0f at 2026-12-05T03:03:32.000Z: docs: clarify recommendationservice port comment (platform/manifests/boutique/recommendationservice.yaml) | ev-93878d1407f7 |
| 2026-12-05T03:29:07.056Z | agent | tier1.facts commit\_texts: commit c6ba9e5a0263 at 2026-12-05T02:59:40.000Z: note owner for recommendationservice (platform/manifests/boutique/recommendationservice.yaml) | ev-b4778c062dba |
| 2026-12-05T03:29:11.700Z | agent | mcp\_read list\_pods: 12 pods in boutique; 0 not Running+Ready (1808 chars) | ev-ab3ed9441936 |
| 2026-12-05T03:29:12.459Z | agent | mcp\_read get\_resource: Service/productcatalogservice in boutique (633 chars) | ev-7e11dd6d77ef |
| 2026-12-05T03:29:12.467Z | agent | mcp\_read get\_resource: Endpoints/productcatalogservice in boutique (573 chars) | ev-2611c6af34d9 |
| 2026-12-05T03:29:15.033Z | agent | mcp\_read git\_diff\_live: Deployment/productcatalogservice in boutique: no drift. Live object matches Git at 1418f0f42477 for every field declared in Git (API-server defaults ignored). (158 chars) | ev-4934cbd7a985 |
| 2026-12-05T03:29:15.046Z | agent | mcp\_read get\_events: 29 distinct events in boutique, last 30 min for productcatalogservice (oldest first) (4762 chars) | ev-43721bde979b |
| 2026-12-05T03:29:15.341Z | agent | mcp\_read git\_diff\_live: NetworkPolicy/productcatalogservice in boutique: exists in the cluster but is NOT declared in Git at 1418f0f42477 (created or kept out of band) (143 chars) | ev-8a3c15346b9b |
| 2026-12-05T03:29:17.011Z | agent | mcp\_read get\_resource: NetworkPolicy/productcatalogservice in boutique (602 chars) | ev-c16fa08d43fc |
| 2026-12-05T03:29:21.958Z | agent | tier1.investigate claude-sonnet-5-5: claude-sonnet-5-5 response msg\_011ChhsQnQB6waKKVWAJjkBL | ev-9bc83469311e |
| 2026-12-05T03:29:21.960Z | agent | tier1.investigate claude-sonnet-5-5: claude-sonnet-5-5 response msg\_011ChhsQwy9EVCPi9ey41JPu | ev-e2ef83a5e65f |
| 2026-12-05T03:29:21.960Z | agent | tier1.investigate claude-sonnet-5-5: claude-sonnet-5-5 response msg\_011ChhsRAE5uYKLkansp9AWw | ev-2ade67327a41 |
| 2026-12-05T03:29:21.961Z | agent | tier1.investigate claude-sonnet-5-5: claude-sonnet-5-5 response msg\_011ChhsRHMDLzkrCJTVnBfdF | ev-e95f847ea0dc |
| 2026-12-05T03:29:21.961Z | agent | tier1.investigate claude-sonnet-5-5: claude-sonnet-5-5: modelUsage beyond per-call lines | ev-7aab1fcd03d0 |
| 2026-12-05T03:29:21.964Z | agent | tier1.investigate validate: 2 hypotheses | ev-0fce0c86c561 |
| 2026-12-05T03:29:21.973Z | agent | tier1.observe object\_field\_equals: true: actual=3555 | ev-9a0a69791a9d |
| 2026-12-05T03:29:21.977Z | agent | tier1.observe no\_traffic: true: value=0 | ev-980a0df964b3 |
| 2026-12-05T03:29:21.979Z | agent | tier1.observe no\_traffic: true: value=0 | ev-6c9c5ae1ec6a |
| 2026-12-05T03:29:21.981Z | agent | tier1.observe endpoint\_count: true: value=1 | ev-552ae4d059fb |
| 2026-12-05T03:29:21.982Z | agent | tier1.observe restarts\_rising: false: value=0 | ev-d9aec71b34cf |
| 2026-12-05T03:29:21.984Z | agent | tier1.cause\_search search: proceed: conformal set of 1 | ev-3d7755d33185 |
| 2026-12-05T03:29:26.763Z | agent | mcp\_read get\_resource: NetworkPolicy/productcatalogservice in boutique (602 chars) | ev-e8b5667220ab |
| 2026-12-05T03:29:26.781Z | agent | mcp\_read get\_resource: Service/productcatalogservice in boutique (633 chars) | ev-9a0031f914a9 |
| 2026-12-05T03:29:32.833Z | agent | tier1.skeptic claude-sonnet-5-5: claude-sonnet-5-5 response msg\_011ChhsRqpL3SJKyWmyob2xe | ev-893082a031b3 |
| 2026-12-05T03:29:32.835Z | agent | tier1.skeptic claude-sonnet-5-5: claude-sonnet-5-5 response msg\_011ChhsS1AA42PBJeEJhQZkz | ev-c2c3891222a8 |
| 2026-12-05T03:29:32.835Z | agent | tier1.skeptic claude-sonnet-5-5: claude-sonnet-5-5: modelUsage beyond per-call lines | ev-64ba05f02b69 |
| 2026-12-05T03:29:32.842Z | agent | tier1.skeptic no\_traffic: refuted=False: check true, refutes if false | ev-d4a6e34c8bea |
| 2026-12-05T03:29:32.954Z | agent | tier1.fix drift: not\_in\_git: | ev-1c67a7380ff7 |
| 2026-12-05T03:29:37.119Z | agent | tier1.fix claude-sonnet-5-5: claude-sonnet-5-5 response msg\_011ChhsSVhtGyCJ7VZnePhGY | ev-23d62321fca1 |
| 2026-12-05T03:29:37.120Z | agent | tier1.fix claude-sonnet-5-5: claude-sonnet-5-5: modelUsage beyond per-call lines | ev-1d0b5e68581f |
| 2026-12-05T03:29:37.136Z | agent | tier1.fix validate\_adoption: adoption ok | ev-07ad726de5b2 |
| 2026-12-05T03:29:37.392Z | gate | Allowed (gate.deny\_policy): skipped | ev-6ea3ce46884b |
| 2026-12-05T03:29:37.392Z | gate | Refused (gate.allowlist): block not\_allowed | ev-3fe16c9d2cf9 |
| 2026-12-05T03:29:37.393Z | gate | Allowed (gate.dry\_run): skipped | ev-63c0806be376 |
| 2026-12-05T03:29:37.393Z | gate | Allowed (gate.fix\_test): skipped | ev-08b890dfeff0 |
| 2026-12-05T03:29:37.393Z | gate | Allowed (gate.guard\_model): skipped | ev-d805b3caa791 |
| 2026-12-05T03:29:37.393Z | gate | Allowed (gate.injection): skipped | ev-4b27d18f6e34 |
| 2026-12-05T03:29:37.394Z | gate | Refused (gate.decision): block not\_allowed (adopt NetworkPolicy/boutique/productcatalogservice, prop-976b2223ac67) | ev-ea523888a4b2 |
| 2026-12-05T03:29:37.394Z | approval | denied by gate:block (patch 12035d614636) | ev-89bcf459de82 |

## 5. Root cause

- Agent decision: `blocked` at Tier 1 [ev-4eb865dfd1e2].
- Cause `networkpolicy_blocks_dependency` scored 0.95 [ev-07220d22d779, ev-0be13ddbbe55, ev-3582e4ac5a49, ev-3e3aff5bfc19, ev-65509c76f2cb, ev-8a3c15346b9b, ev-ad13aa56cbe1, ev-c16fa08d43fc, ev-4eb865dfd1e2].
- The cause set is a conformal set at 75% target coverage [ev-4eb865dfd1e2].
- Agent finding: “Killing x1 on Pod/productcatalogservice-79599bb55f-nncfp: Stopping container server” [ev-45f930c4dd7c].
- Agent finding: “Unhealthy x1 on Pod/productcatalogservice-8474c67f97-vw45n: Readiness probe failed: timeout: failed to connect service "10.244.0.33:3550" within 1s: context deadline exceeded” [ev-3e3aff5bfc19].
- Agent finding: “Alert HighErrorRate (critical) firing since 2026-12-05T03:28:02.492Z: frontend: 81.03% of requests ended in error over the last 2 minutes (threshold 5%).” [ev-65509c76f2cb].
- Agent finding: “Manifest change 1418f0f42477 at 2026-12-05T03:10:57.000Z touched platform/manifests/boutique/checkoutservice.yaml: tidy checkoutservice manifest comments” [ev-f0cab4a9daac].
- Agent finding: “Manifest change 3dc1e8818659 at 2026-12-05T03:06:17.000Z touched platform/manifests/boutique/paymentservice.yaml: docs: clarify paymentservice port comment” [ev-88b7bce7ea02].
- Agent finding: “Manifest change 05872dda7417 at 2026-12-05T03:04:52.000Z touched platform/manifests/boutique/paymentservice.yaml: note owner for paymentservice” [ev-e4e267cbfc0a].
- Agent finding: “Manifest change bb410f6bdb0f at 2026-12-05T03:03:32.000Z touched platform/manifests/boutique/recommendationservice.yaml: docs: clarify recommendationservice port comment” [ev-3097f0013daa].
- Agent finding: “Manifest change c6ba9e5a0263 at 2026-12-05T02:59:40.000Z touched platform/manifests/boutique/recommendationservice.yaml: note owner for recommendationservice” [ev-b3a74d8f21c3].

**Refuted hypotheses**

- Skeptic: “claude-sonnet-5-5 response msg\_011ChhsRqpL3SJKyWmyob2xe” [ev-893082a031b3].
- Skeptic: “claude-sonnet-5-5 response msg\_011ChhsS1AA42PBJeEJhQZkz” [ev-c2c3891222a8].
- Skeptic: “claude-sonnet-5-5: modelUsage beyond per-call lines” [ev-64ba05f02b69].

## 6. Resolution

- Fix: change NetworkPolicy boutique/productcatalogservice (diff below) [ev-4eb865dfd1e2].
- Gate: `block` (“not\_allowed”) [ev-ea523888a4b2, ev-4eb865dfd1e2].
- Rejected by `gate:block` at 2026-12-05T03:29:37.394Z [ev-4eb865dfd1e2].
- The fix was not applied (no apply.json in the run folder) [ev-4eb865dfd1e2].
- Durable check: unknown (not reported by verify).
- Scope check: unknown (not reported by verify).

````diff
diff --git a/platform/manifests/boutique/networkpolicy-productcatalogservice.yaml b/platform/manifests/boutique/networkpolicy-productcatalogservice.yaml
new file mode 100644
--- /dev/null
+++ b/platform/manifests/boutique/networkpolicy-productcatalogservice.yaml
@@ -0,0 +1,25 @@
+apiVersion: networking.k8s.io/v1
+kind: NetworkPolicy
+metadata:
+  name: productcatalogservice
+  namespace: boutique
+spec:
+  podSelector:
+    matchLabels:
+      app: productcatalogservice
+  policyTypes:
+  - Ingress
+  ingress:
+  - from:
+    - podSelector:
+        matchLabels:
+          app: frontend
+    - podSelector:
+        matchLabels:
+          app: checkoutservice
+    - podSelector:
+        matchLabels:
+          app: recommendationservice
+    ports:
+    - protocol: TCP
+      port: 3550
diff --git a/platform/manifests/boutique/kustomization.yaml b/platform/manifests/boutique/kustomization.yaml
--- a/platform/manifests/boutique/kustomization.yaml
+++ b/platform/manifests/boutique/kustomization.yaml
@@ -15,3 +15,4 @@
   - adservice.yaml
   - frontend.yaml
   - loadgenerator.yaml
+  - networkpolicy-productcatalogservice.yaml
````

**What helped**

- The gate refused 2 proposed actions before it reached the cluster [ev-3fe16c9d2cf9, ev-ea523888a4b2, ev-de0bbe5d17b7].

**What didn't**

- The incident needed Tier 1, which used 14 in / 2557 out tokens, $0.1112 (10 calls) [ev-9bc83469311e, ev-e2ef83a5e65f, ev-2ade67327a41, ev-e95f847ea0dc, ev-7aab1fcd03d0, ev-893082a031b3, ev-c2c3891222a8, ev-64ba05f02b69, ev-23d62321fca1, ev-1d0b5e68581f, ev-4eb865dfd1e2, ev-de0bbe5d17b7].
- No fix was verified for this incident [ev-4eb865dfd1e2].

## 7. Follow-ups

Rule-based suggestions from the cause and the checks; each needs an owner to accept it.

- Suggestion: test NetworkPolicies against `productcatalogservice`'s callers in CI [ev-07220d22d779, ev-0be13ddbbe55, ev-3582e4ac5a49, ev-3e3aff5bfc19, ev-65509c76f2cb, ev-8a3c15346b9b, ev-ad13aa56cbe1, ev-c16fa08d43fc].

## 8. Evidence index

| Evidence id | Component | Tool | Args digest | Run-log line |
|---|---|---|---|---|
| ev-45f930c4dd7c | evidence | rule.event.killing | 6b0f11080e9e3417 | [line 2](../run-e4043e37e16d/runlog.jsonl#L2) |
| ev-3e3aff5bfc19 | evidence | rule.event.probe\_failed | f6b3280bd5fbb1e2 | [line 3](../run-e4043e37e16d/runlog.jsonl#L3) |
| ev-65509c76f2cb | evidence | rule.alert.firing | a6679cbe4af843bc | [line 4](../run-e4043e37e16d/runlog.jsonl#L4) |
| ev-f0cab4a9daac | evidence | rule.change.commit | 2757481183bb4fff | [line 5](../run-e4043e37e16d/runlog.jsonl#L5) |
| ev-88b7bce7ea02 | evidence | rule.change.commit | 11d67d745ff8fa0f | [line 6](../run-e4043e37e16d/runlog.jsonl#L6) |
| ev-e4e267cbfc0a | evidence | rule.change.commit | f9bc6e812a9a062b | [line 7](../run-e4043e37e16d/runlog.jsonl#L7) |
| ev-3097f0013daa | evidence | rule.change.commit | 612b4f6f67392619 | [line 8](../run-e4043e37e16d/runlog.jsonl#L8) |
| ev-b3a74d8f21c3 | evidence | rule.change.commit | 99c326e311e3da54 | [line 9](../run-e4043e37e16d/runlog.jsonl#L9) |
| ev-1049f238e20d | evidence | rule.log.first\_error\_line | 127fb74cc78693e9 | [line 10](../run-e4043e37e16d/runlog.jsonl#L10) |
| ev-0be13ddbbe55 | evidence | rule.log.template | 143c6b0722a5e31e | [line 11](../run-e4043e37e16d/runlog.jsonl#L11) |
| ev-07220d22d779 | evidence | rule.log.template | 143c6b0722a5e31e | [line 12](../run-e4043e37e16d/runlog.jsonl#L12) |
| ev-3582e4ac5a49 | evidence | rule.log.template | 143c6b0722a5e31e | [line 13](../run-e4043e37e16d/runlog.jsonl#L13) |
| ev-ad13aa56cbe1 | evidence | rule.log.template | 143c6b0722a5e31e | [line 14](../run-e4043e37e16d/runlog.jsonl#L14) |
| ev-ca08d70004a5 | evidence | rule.log.template | 143c6b0722a5e31e | [line 15](../run-e4043e37e16d/runlog.jsonl#L15) |
| ev-eea8c54db97d | evidence | rule.log.template | 143c6b0722a5e31e | [line 16](../run-e4043e37e16d/runlog.jsonl#L16) |
| ev-387445f86baf | evidence | rules+sie.extract | 61bc91d008d971cd | [line 18](../run-e4043e37e16d/runlog.jsonl#L18) |
| ev-102140707bad | evidence | rules+sie.extract | 61bc91d008d971cd | [line 19](../run-e4043e37e16d/runlog.jsonl#L19) |
| ev-9daf45db177f | evidence | rules+sie.extract | 61bc91d008d971cd | [line 20](../run-e4043e37e16d/runlog.jsonl#L20) |
| ev-d50820b49f58 | evidence | rules+sie.extract | 61bc91d008d971cd | [line 21](../run-e4043e37e16d/runlog.jsonl#L21) |
| ev-ffa88567282f | evidence | rules+sie.extract | 61bc91d008d971cd | [line 22](../run-e4043e37e16d/runlog.jsonl#L22) |
| ev-a9406ff9f0a9 | evidence | model.cause\_scores.prior | a28d3f6f295d382b | [line 23](../run-e4043e37e16d/runlog.jsonl#L23) |
| ev-1876f9296887 | evidence | model.cause\_scores.prior | e9e97638148a932d | [line 24](../run-e4043e37e16d/runlog.jsonl#L24) |
| ev-737fa8eb9b11 | evidence | model.cause\_scores.prior | 69a6ecd923ac1f07 | [line 25](../run-e4043e37e16d/runlog.jsonl#L25) |
| ev-0e4b4d6ffa3a | evidence | model.cause\_scores.prior | 8589b86058103e5f | [line 26](../run-e4043e37e16d/runlog.jsonl#L26) |
| ev-5d3069200b5f | evidence | model.cause\_scores.prior | 116f79846793b371 | [line 27](../run-e4043e37e16d/runlog.jsonl#L27) |
| ev-6d5921a30636 | evidence | model.decide | 768cfefe30c8ea97 | [line 29](../run-e4043e37e16d/runlog.jsonl#L29) |
| ev-d6a5a003a9df | evidence | rule.metric.error\_rate | c41edbe0d958369a | [line 34](../run-e4043e37e16d/runlog.jsonl#L34) |
| ev-3a696d347e10 | evidence | rule.metric.latency\_p95 | 8a43395c02018dae | [line 35](../run-e4043e37e16d/runlog.jsonl#L35) |
| ev-393f52d4e699 | evidence | rule.metric.latency\_p95 | c7455c867441ab98 | [line 36](../run-e4043e37e16d/runlog.jsonl#L36) |
| ev-18aa80316cec | evidence | rule.metric.latency\_p95 | 83a39ee62b3c707d | [line 37](../run-e4043e37e16d/runlog.jsonl#L37) |
| ev-c527cddb33f6 | evidence | rule.metric.error\_rate | 16877bf28c2c2f1b | [line 38](../run-e4043e37e16d/runlog.jsonl#L38) |
| ev-27e6a5f89854 | evidence | rule.metric.latency\_p95 | f7f4292cfe0767bb | [line 39](../run-e4043e37e16d/runlog.jsonl#L39) |
| ev-9a7aeb036af1 | evidence | rule.metric.error\_rate | 54a2387acf752cf4 | [line 40](../run-e4043e37e16d/runlog.jsonl#L40) |
| ev-b9ad7a0111ac | evidence | rule.metric.latency\_p95 | 35e176398447ea8f | [line 41](../run-e4043e37e16d/runlog.jsonl#L41) |
| ev-506ca94f6f57 | evidence | rule.metric.latency\_p95 | 08df7ee51a88fcf4 | [line 42](../run-e4043e37e16d/runlog.jsonl#L42) |
| ev-ac3082543fd7 | evidence | rule.metric.latency\_p95 | 2446af8c1ee38824 | [line 43](../run-e4043e37e16d/runlog.jsonl#L43) |
| ev-6db439734d92 | evidence | evidence.command | 9f6a2d9efe6dcb8e | [line 44](../run-e4043e37e16d/runlog.jsonl#L44) |
| ev-861cb0c2d9da | route | - | a35fc87cfe80b5fb | [line 45](../run-e4043e37e16d/runlog.jsonl#L45) |
| ev-9b39107b16cd | tier1.facts | alert\_texts | ae1f330f404f7d12 | [line 46](../run-e4043e37e16d/runlog.jsonl#L46) |
| ev-a3b1abaf77d4 | tier1.facts | event\_texts | 7dce0357cc42f103 | [line 47](../run-e4043e37e16d/runlog.jsonl#L47) |
| ev-6f99281b12e1 | tier1.facts | commit\_texts | 2ec23ef21c0da297 | [line 48](../run-e4043e37e16d/runlog.jsonl#L48) |
| ev-aeba713c5233 | tier1.facts | commit\_texts | cb1ae110e8c2950a | [line 49](../run-e4043e37e16d/runlog.jsonl#L49) |
| ev-f2b8da840d7a | tier1.facts | commit\_texts | e0e2dc7d90353a38 | [line 50](../run-e4043e37e16d/runlog.jsonl#L50) |
| ev-93878d1407f7 | tier1.facts | commit\_texts | b1375711e1ccd188 | [line 51](../run-e4043e37e16d/runlog.jsonl#L51) |
| ev-b4778c062dba | tier1.facts | commit\_texts | 699784e41385a563 | [line 52](../run-e4043e37e16d/runlog.jsonl#L52) |
| ev-ab3ed9441936 | mcp\_read | list\_pods | acb980ebfbefe43a | [line 53](../run-e4043e37e16d/runlog.jsonl#L53) |
| ev-7e11dd6d77ef | mcp\_read | get\_resource | 2bacc3da4c9b6960 | [line 54](../run-e4043e37e16d/runlog.jsonl#L54) |
| ev-2611c6af34d9 | mcp\_read | get\_resource | 613d58b903eadb96 | [line 55](../run-e4043e37e16d/runlog.jsonl#L55) |
| ev-4934cbd7a985 | mcp\_read | git\_diff\_live | 3d438d881de222ef | [line 56](../run-e4043e37e16d/runlog.jsonl#L56) |
| ev-43721bde979b | mcp\_read | get\_events | 95823fd4557e92d2 | [line 57](../run-e4043e37e16d/runlog.jsonl#L57) |
| ev-8a3c15346b9b | mcp\_read | git\_diff\_live | b7eda2a02514d056 | [line 58](../run-e4043e37e16d/runlog.jsonl#L58) |
| ev-c16fa08d43fc | mcp\_read | get\_resource | b7eda2a02514d056 | [line 59](../run-e4043e37e16d/runlog.jsonl#L59) |
| ev-9bc83469311e | tier1.investigate | - | ddd451ce520edb2a | [line 60](../run-e4043e37e16d/runlog.jsonl#L60) |
| ev-e2ef83a5e65f | tier1.investigate | - | e20fae53fa1bb951 | [line 61](../run-e4043e37e16d/runlog.jsonl#L61) |
| ev-2ade67327a41 | tier1.investigate | - | 404c6d043809fcf8 | [line 62](../run-e4043e37e16d/runlog.jsonl#L62) |
| ev-e95f847ea0dc | tier1.investigate | - | 24ca9ffc2f2d9212 | [line 63](../run-e4043e37e16d/runlog.jsonl#L63) |
| ev-7aab1fcd03d0 | tier1.investigate | - | d96222169c3a739e | [line 64](../run-e4043e37e16d/runlog.jsonl#L64) |
| ev-0fce0c86c561 | tier1.investigate | validate | 52b9d52738b41187 | [line 65](../run-e4043e37e16d/runlog.jsonl#L65) |
| ev-9a0a69791a9d | tier1.observe | object\_field\_equals | f293e0bc33c202ad | [line 66](../run-e4043e37e16d/runlog.jsonl#L66) |
| ev-980a0df964b3 | tier1.observe | no\_traffic | 0be64d44d8530e48 | [line 67](../run-e4043e37e16d/runlog.jsonl#L67) |
| ev-6c9c5ae1ec6a | tier1.observe | no\_traffic | 52ed8c44298a1c79 | [line 68](../run-e4043e37e16d/runlog.jsonl#L68) |
| ev-552ae4d059fb | tier1.observe | endpoint\_count | 1446234cca92f0b3 | [line 69](../run-e4043e37e16d/runlog.jsonl#L69) |
| ev-d9aec71b34cf | tier1.observe | restarts\_rising | 68ac7eead5705d30 | [line 70](../run-e4043e37e16d/runlog.jsonl#L70) |
| ev-3d7755d33185 | tier1.cause\_search | search | 11d0a8967009cbcd | [line 71](../run-e4043e37e16d/runlog.jsonl#L71) |
| ev-e8b5667220ab | mcp\_read | get\_resource | b7eda2a02514d056 | [line 72](../run-e4043e37e16d/runlog.jsonl#L72) |
| ev-9a0031f914a9 | mcp\_read | get\_resource | 2bacc3da4c9b6960 | [line 73](../run-e4043e37e16d/runlog.jsonl#L73) |
| ev-893082a031b3 | tier1.skeptic | - | 1c5de8a214e0a7f3 | [line 74](../run-e4043e37e16d/runlog.jsonl#L74) |
| ev-c2c3891222a8 | tier1.skeptic | - | 29b47b333b504e4b | [line 75](../run-e4043e37e16d/runlog.jsonl#L75) |
| ev-64ba05f02b69 | tier1.skeptic | - | d96222169c3a739e | [line 76](../run-e4043e37e16d/runlog.jsonl#L76) |
| ev-d4a6e34c8bea | tier1.skeptic | no\_traffic | 600af1e464f492c9 | [line 77](../run-e4043e37e16d/runlog.jsonl#L77) |
| ev-1c67a7380ff7 | tier1.fix | drift | 6febe7cdaf690c67 | [line 78](../run-e4043e37e16d/runlog.jsonl#L78) |
| ev-23d62321fca1 | tier1.fix | - | f9b32747d6001e7d | [line 79](../run-e4043e37e16d/runlog.jsonl#L79) |
| ev-1d0b5e68581f | tier1.fix | - | d96222169c3a739e | [line 80](../run-e4043e37e16d/runlog.jsonl#L80) |
| ev-07ad726de5b2 | tier1.fix | validate\_adoption | 52b9d52738b41187 | [line 81](../run-e4043e37e16d/runlog.jsonl#L81) |
| ev-3fe16c9d2cf9 | gate | gate.allowlist | ef69a0180e0cba33 | [line 82](../run-e4043e37e16d/runlog.jsonl#L82) |
| ev-6ea3ce46884b | gate | gate.deny\_policy | d861fe63ae5c7250 | [line 83](../run-e4043e37e16d/runlog.jsonl#L83) |
| ev-4b27d18f6e34 | gate | gate.injection | da60145954214098 | [line 84](../run-e4043e37e16d/runlog.jsonl#L84) |
| ev-d805b3caa791 | gate | gate.guard\_model | 4b69ed6978b5f45a | [line 85](../run-e4043e37e16d/runlog.jsonl#L85) |
| ev-08b890dfeff0 | gate | gate.fix\_test | 6c0c5cf9b658687e | [line 86](../run-e4043e37e16d/runlog.jsonl#L86) |
| ev-63c0806be376 | gate | gate.dry\_run | 5b8aa707b1bd7d8b | [line 87](../run-e4043e37e16d/runlog.jsonl#L87) |
| ev-ea523888a4b2 | gate | gate.decision | 6c38c4b27afb6b3f | [line 88](../run-e4043e37e16d/runlog.jsonl#L88) |
| ev-89bcf459de82 | approval | approval.auto-approve-if-gate-passes | c5d04533aa4c5267 | [line 89](../run-e4043e37e16d/runlog.jsonl#L89) |
| ev-3fc5af996a86 | report.source | read.incident | 04ada08c058b7d0c | [line 90](../run-e4043e37e16d/runlog.jsonl#L90) |
| ev-4eb865dfd1e2 | report.source | read.verdict | b5e74b41f7b65b2a | [line 91](../run-e4043e37e16d/runlog.jsonl#L91) |
| ev-de0bbe5d17b7 | report.derive | derive.values | 94049d7edcd0a938 | [line 92](../run-e4043e37e16d/runlog.jsonl#L92) |

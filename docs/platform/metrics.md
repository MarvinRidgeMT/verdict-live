# Metrics, alert rules and thresholds

Exact names as exposed by the running stack (checked against the live cluster, not
docs alone). Alert rules: `platform/manifests/monitoring/rules.yaml`. Consumers: alert
rules, verify contracts (P3), evidence extraction (Abhinav).

## RED metrics from traces (span_metrics connector)

Producer: OTel Collector contrib 0.165.0, connector `span_metrics` (default namespace
`traces.span.metrics`), exported by the `prometheus` exporter with
`translation_strategy: UnderscoreEscapingWithSuffixes`, scraped every 15s by the
`ServiceMonitor` `monitoring/otel-collector` (job `otel-collector`). The connector
flushes every 15s. Duration unit: **milliseconds**.

| Prometheus metric | Type | Meaning |
|---|---|---|
| `traces_span_metrics_calls_total` | counter | spans seen (requests), including errors |
| `traces_span_metrics_duration_milliseconds_bucket` | histogram | span duration buckets (`le` in ms) |
| `traces_span_metrics_duration_milliseconds_sum` / `_count` | histogram | |

Labels on every series:

| Label | Values |
|---|---|
| `service_name` | frontend, checkoutservice, productcatalogservice, currencyservice, paymentservice, emailservice, recommendationservice |
| `span_kind` | `SPAN_KIND_SERVER`, `SPAN_KIND_CLIENT`, `SPAN_KIND_INTERNAL` |
| `span_name` | e.g. `hipstershop.CartService/GetCart` (gRPC), `GET` / `POST` (frontend HTTP server) |
| `status_code` | `STATUS_CODE_UNSET`, `STATUS_CODE_OK`, `STATUS_CODE_ERROR` |
| `rpc_service`, `rpc_grpc_status_code`, `http_status_code`, `http_response_status_code` | only when the span carries the attribute (Python services set `rpc_service`) |
| `job` (= service_name), `instance`, `otel_scope_name="spanmetricsconnector"` | |

Buckets (ms): 2, 5, 10, 25, 50, 100, 250, 500, 1000, 2000, 5000, 10000.

Untraced services (cartservice, shippingservice, adservice) appear only as **client**
spans of their callers: filter `span_kind="SPAN_KIND_CLIENT", span_name=~"hipstershop.CartService/.*"`.
Ignore `span_name="opentelemetry.proto.collector.trace.v1.TraceService/Export"` (the
SDKs' own exporter calls).

Handy queries:

```promql
# error ratio per service (server spans), what HighErrorRate uses
sum by (service_name) (rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER",status_code="STATUS_CODE_ERROR"}[2m]))
  / sum by (service_name) (rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER"}[2m]))

# p95 latency per service in ms, what HighLatencyP95 uses
histogram_quantile(0.95, sum by (service_name, le) (rate(traces_span_metrics_duration_milliseconds_bucket{span_kind="SPAN_KIND_SERVER"}[2m])))

# errors calling an untraced service, seen from its callers
sum by (service_name, span_name) (rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_CLIENT",status_code="STATUS_CODE_ERROR",span_name=~"hipstershop.(Cart|Shipping|Ad)Service/.*"}[2m]))
```

## kube-state-metrics v2.20.0 (job `kube-state-metrics`)

| Metric | Used by |
|---|---|
| `kube_pod_container_status_waiting_reason{reason}` | PodCrashLooping (`CrashLoopBackOff`), ImagePullFailing (`ErrImagePull`, `ImagePullBackOff`) |
| `kube_pod_container_status_restarts_total` | ContainerOOMKilled |
| `kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}` | ContainerOOMKilled |
| `kube_pod_status_ready{condition}` , `kube_pod_status_phase{phase}`, `kube_pod_owner{owner_kind}` | PodNotReady |
| `kube_deployment_status_replicas_updated`, `kube_deployment_spec_replicas`, `kube_deployment_status_condition{condition="Progressing"}` | DeploymentRolloutStuck |
| `kube_service_info`, `kube_endpointslice_endpoints{ready}`, `kube_endpointslice_labels{label_kubernetes_io_service_name}` | ServiceNoEndpoints |
| `kube_pod_labels{label_app}`, `kube_deployment_labels{label_app}` | `service` label on pod alerts |

Not available in this version: `kube_endpoint_address`, `kube_endpoint_address_available`
(KSM 2.20 dropped the Endpoints collector; use EndpointSlices). Label allowlist
(`pods=[app]`, `deployments=[app]`, `endpointslices=[kubernetes.io/service-name]`) is set
in `platform/monitoring/values-lite.yaml`.

## cAdvisor (job `kubelet`, path `/metrics/cadvisor`)

`container_memory_working_set_bytes`, `container_cpu_usage_seconds_total`,
`container_cpu_cfs_throttled_periods_total`, `container_cpu_cfs_periods_total`. Used by
`make mem`. `container_spec_*` series are dropped by the chart's kubelet relabelling, so
for limits use kube-state-metrics: `kube_pod_container_resource_limits{resource="memory"}`
(bytes) and `{resource="cpu"}` (cores).

## Alert rules

All carry `severity`, `namespace`, `service` labels and a symptom-only `summary`.
Rules evaluate every 15s. Alertmanager groups by `namespace, alertname`
(group_wait 30s, group_interval 1m, repeat_interval 30m), so the first webhook for a new
problem arrives about `for:` + 30s after the symptom starts.

| Alert | Fires when | for | severity | `service` label from |
|---|---|---|---|---|
| PodCrashLooping | a container is waiting in CrashLoopBackOff | 1m | critical | pod label `app` |
| ContainerOOMKilled | restarts increased in the last 5m and last termination reason is OOMKilled | 1m | warning | pod label `app` |
| PodNotReady | pod Ready=false (not Succeeded, not owned by a Job) | 2m | warning | pod label `app` |
| DeploymentRolloutStuck | updated replicas < desired, or Progressing=false | 3m | warning | deployment name |
| ServiceNoEndpoints | a Service in `boutique` has zero ready endpoints | 1m | critical | service name |
| HighErrorRate | per-service server-span error ratio > 5% (2m rate) | 2m | critical | `service_name` |
| HighLatencyP95 | per-service server-span p95 > threshold (2m rate) | 2m | warning | `service_name` |
| DependencyErrorRate | client-span error ratio > 5% for calls to cartservice, shippingservice or adservice (untraced) | 2m | warning | target service, from `span_name` |
| ImagePullFailing | a container is waiting in ErrImagePull / ImagePullBackOff | 1m | warning | pod label `app` |

## HighLatencyP95 threshold

**100 ms**, applied to every service's server-span p95 (2m rate).

Healthy baseline, measured 2026-12-01 04:55–05:05 UTC with `make measure` (10 min, load
generator at 8 users, no faults; max of the 2m-rate p95 over the window, ms):

| Service | Healthy p95 (ms) |
|---|---|
| frontend | 31.1 |
| checkoutservice | 22.2 |
| recommendationservice | 4.5 |
| currencyservice | 1.9 |
| emailservice | 1.9 |
| paymentservice | 1.9 |
| productcatalogservice | 1.9 |

The threshold is about 3x the slowest service (frontend, 31 ms): 3 x 31 = 93, rounded to
100. One shared threshold keeps the rule simple; for the fast services it is far above
3x, so a latency fault there must add tens of milliseconds to show up. Values of 1.9 ms
sit in the lowest bucket (`le=2`), so their real p95 is "under 2 ms". Error ratio over
the same window: 0 errors on server spans for every service.

Re-measure with `make measure` after changing resources, load or images.

## Verification (2026-12-01)

- On the healthy cluster: no alert pending or firing; all 8 rules `health=ok`.
- In a throwaway namespace (crash-looping pod, missing image tag, a pod over its memory
  limit, a pod whose readiness probe always fails): ContainerOOMKilled, ImagePullFailing
  (with `reason`), PodNotReady, PodCrashLooping and DeploymentRolloutStuck went pending
  then firing, each with the right `service` label.
- ServiceNoEndpoints: the EndpointSlice join maps all 12 boutique Services to ready
  endpoints; zero matches while healthy.
- HighErrorRate / HighLatencyP95: evaluate on live data (values above); not fired on
  purpose, since that needs a fault in `boutique` (the fault suite's job).
- A synthetic alert POSTed to Alertmanager reaches the webhook receiver within 90s
  (`tests/platform/test_live_cluster.py`).

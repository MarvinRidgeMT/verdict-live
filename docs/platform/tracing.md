# Tracing

Spans flow: service → `otel-collector.monitoring:4317` (OTLP gRPC) → Jaeger (traces) and
the `span_metrics` connector (RED metrics → Prometheus). See `docs/platform/metrics.md`.

## Env vars (checked in the v0.10.7 source, not guessed)

Taken from `kustomize/components/google-cloud-operations/kustomization.yaml` at tag
v0.10.7 and confirmed in each service's code:

| Variable | Value here | Read by |
|---|---|---|
| `ENABLE_TRACING` | `"1"` | `src/frontend/main.go`, `src/checkoutservice/main.go`, `src/productcatalogservice/server.go`, `src/currencyservice/server.js`, `src/paymentservice/index.js`, `src/emailservice/email_server.py`, `src/recommendationservice/recommendation_server.py` |
| `COLLECTOR_SERVICE_ADDR` | `otel-collector.monitoring.svc.cluster.local:4317` | same files (OTLP gRPC exporter) |
| `OTEL_SERVICE_NAME` | the service name | Node services read it explicitly; Go/Python via the OTel SDK |

Profiling stays off (`DISABLE_PROFILER=1` / `ENABLE_PROFILER=0`, as in the release):
it needs Google Cloud.

## Services that emit spans (7)

frontend, checkoutservice, productcatalogservice, currencyservice, paymentservice,
emailservice, recommendationservice.

## Services that do not (4)

| Service | Why | How it still shows up |
|---|---|---|
| cartservice (C#) | no OTel code in v0.10.7 | client spans from frontend / checkoutservice, `span_name="hipstershop.CartService/<Method>"` |
| shippingservice (Go) | `initTracing()` is a TODO ("Tracing enabled, but temporarily unavailable") | client spans `hipstershop.ShippingService/*` |
| adservice (Java) | `initTracing()` is a TODO | client spans `hipstershop.AdService/*` from frontend |
| redis-cart | not instrumented | none (cartservice errors surface on its callers) |
| loadgenerator | not instrumented | drives frontend's server spans |

Checked live: Jaeger (`/api/v3/services`) lists exactly the 7 services above (plus
`jaeger` itself).

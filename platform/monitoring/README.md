# Monitoring: who owns what

**Helm owns kube-prometheus-stack; `make sync` owns everything in `platform/manifests/`.**
They never touch each other's objects, so they cannot fight.

| Objects | Owner | Applied by |
|---|---|---|
| Prometheus, Alertmanager (incl. routing config), kube-state-metrics, operator, CRDs | Helm release `kps` in `monitoring` | `make monitoring` (`helm upgrade --install`, values `values-lite.yaml`) |
| Online Boutique, OTel Collector, Jaeger, `PrometheusRule` `verdict-alerts`, `ServiceMonitor` `otel-collector` | Git | `make sync` (server-side apply, field manager `verdict-sync`) |

- `platform/manifests/monitoring/rendered.yaml` is `helm template` output kept for review
  in Git (`make render-monitoring`). It is **not** in any kustomization; never apply it.
  Regenerate it whenever `values-lite.yaml` or the chart version changes.
- Prometheus selects every `PrometheusRule` / `ServiceMonitor` in the cluster
  (`*SelectorNilUsesHelmValues: false`), so objects from Git need no Helm label.
- The chart's default alert rules are off (`defaultRules.create: false`); only
  `rules.yaml` pages the incident webhook.
- The webhook URL is filled in at install time by `scripts/webhook-url.sh`
  (`INCIDENT_WEBHOOK_URL` overrides it). Changing routing = edit `values-lite.yaml`,
  then `make monitoring`.

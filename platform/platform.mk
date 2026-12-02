# Platform targets (owner: Anish). Included from the top-level Makefile.
# Anything that changes the cluster goes through scripts/with-cluster-lock.

LOCK := scripts/with-cluster-lock
N ?= 20

.PHONY: cluster-up cluster-down sync sync-repair status ram-check mem urls otlp-forward audit-tail \
        monitoring render-monitoring tools netpol-test echo-receiver kubeconfigs measure

cluster-up: ## Create the kind cluster and install the whole stack (idempotent, unattended)
	scripts/cluster-up.sh

cluster-down: ## Delete the kind cluster (asks first unless YES=1)
	scripts/cluster-down.sh

sync: ## Apply platform/manifests at HEAD to the cluster (server-side apply)
	$(LOCK) platform/sync.sh

sync-repair: ## Like sync, but first remove live fields Git dropped that another manager kept (drift)
	$(LOCK) platform/sync.sh --repair-drift

status: ## Green/red health table; exits non-zero on any red
	scripts/status.sh

ram-check: ## Report OS, RAM, Docker limits and tool versions (writes docs/platform/ram.md)
	scripts/ram-check.sh

mem: ## Memory of the kind node and every container
	scripts/mem.sh

urls: ## Print every UI and API the cluster publishes
	scripts/urls.sh

otlp-forward: ## Forward the collector's OTLP/HTTP to the host (only for clusters created before the 30318 mapping)
	scripts/otlp-forward.sh

audit-tail: ## Last N API audit entries (N=20)
	scripts/audit-tail.sh $(N)

monitoring: ## Install/upgrade kube-prometheus-stack with Helm
	$(LOCK) scripts/monitoring-install.sh

render-monitoring: ## Regenerate platform/manifests/monitoring/rendered.yaml (helm template)
	scripts/monitoring-install.sh --render

tools: ## Install pinned kind and helm into .tools/bin
	scripts/install-tools.sh

netpol-test: ## Check that NetworkPolicy is enforced
	$(LOCK) scripts/netpol-test.sh

echo-receiver: ## Run the placeholder alert webhook receiver on :9095
	python3 scripts/echo-receiver.py

kubeconfigs: ## Apply RBAC; write .secrets/{reader,patcher,baseline,shadow}.kubeconfig (24h tokens)
	$(LOCK) scripts/make-kubeconfigs.sh

measure: ## Sample node memory and healthy p95 for MINUTES (default 10)
	scripts/measure.sh $(or $(MINUTES),10)

include platform/verify.mk
include platform/audit-chain.mk

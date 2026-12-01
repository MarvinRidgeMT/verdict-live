# Platform targets (owner: Anish). Included from the top-level Makefile.
# Anything that changes the cluster must go through scripts/with-cluster-lock.

LOCK := scripts/with-cluster-lock

.PHONY: cluster-up cluster-down sync status ram-check mem kubeconfigs

cluster-up: ## Create the kind cluster and install the stack
	@echo "TODO (P1/P3)"

cluster-down: ## Delete the kind cluster
	@echo "TODO (P1/P3)"

sync: ## Apply platform/manifests at HEAD to the cluster
	@echo "TODO (P1/P3)"

status: ## Show cluster and workload health
	@echo "TODO (P1/P3)"

ram-check: ## Check the stack fits the ~8 GB laptop budget
	@echo "TODO (P1/P3)"

mem: ## Show per-pod memory usage
	@echo "TODO (P1/P3)"

kubeconfigs: ## Apply RBAC; write .secrets/{reader,patcher,baseline,shadow}.kubeconfig (24h tokens)
	$(LOCK) scripts/make-kubeconfigs.sh

include platform/verify.mk
include platform/audit-chain.mk

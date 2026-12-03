# RBAC and verify targets (owner: Anish, P3). Included from platform/platform.mk.

SNAPSHOT_OUT ?= runs/_snapshots/latest.json

.PHONY: rbac verify-contracts verify-snapshot test-rbac-live

# The delete removes the old cluster-wide read binding (now a RoleBinding in boutique).
rbac: ## Apply the RBAC accounts and roles in platform/manifests/rbac
	$(LOCK) sh -c 'kubectl --context $(CLUSTER_CONTEXT) apply --server-side --field-manager verdict-sync -k platform/manifests/rbac && kubectl --context $(CLUSTER_CONTEXT) delete clusterrolebinding verdict-read --ignore-not-found'

verify-contracts: ## List verify contracts and their checks
	$(UV) run python -m verify contracts

verify-snapshot: ## Record a healthy-baseline snapshot (SNAPSHOT_OUT=runs/_snapshots/latest.json)
	$(UV) run python -m verify snapshot --out $(SNAPSHOT_OUT)

test-rbac-live: ## Live RBAC matrix and blocked attempts in the audit log
	RUN_LIVE=1 $(UV) run pytest -m live verify/tests/test_rbac_live.py -v

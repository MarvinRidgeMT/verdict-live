# RBAC and verify targets (owner: Anish, P3). Included from platform/platform.mk.

SNAPSHOT_OUT ?= runs/_snapshots/latest.json

.PHONY: rbac verify-contracts verify-snapshot test-rbac-live

rbac: ## Apply the RBAC accounts and roles in platform/manifests/rbac
	$(LOCK) kubectl --context kind-verdict apply --server-side --field-manager verdict-sync -k platform/manifests/rbac

verify-contracts: ## List verify contracts and their checks
	$(UV) run python -m verify contracts

verify-snapshot: ## Record a healthy-baseline snapshot (SNAPSHOT_OUT=runs/_snapshots/latest.json)
	$(UV) run python -m verify snapshot --out $(SNAPSHOT_OUT)

test-rbac-live: ## Live RBAC matrix and blocked attempts in the audit log
	RUN_LIVE=1 $(UV) run pytest -m live tests/verify/test_rbac_live.py -v

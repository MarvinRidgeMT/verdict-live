# Integration targets (owner: Anish, P11). Included from the top-level Makefile.
# make e2e takes the cluster lock itself (in-process) from inject to clear.

FAULT ?=
EVIDENCE ?= auto
AGENT ?= auto

.PHONY: e2e contract-test integrate

e2e: ## Live smoke test: [FAULT=<train variant>] [EVIDENCE=real|mock|auto] [AGENT=real|mock|auto]
	$(UV) run python -m integration.e2e $(if $(FAULT),--fault $(FAULT)) --evidence $(EVIDENCE) --agent $(AGENT)

contract-test: ## Contract conformance + integration unit tests on fixtures (no cluster)
	$(UV) run pytest tests/integration integration/tests -q

integrate: ## Evening routine: merge ready PRs into integration/<date>, run CI + e2e, write report
	scripts/integrate.sh

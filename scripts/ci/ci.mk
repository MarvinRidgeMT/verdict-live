# CI and repo-guard targets (owner: Anish). Included from the top-level Makefile.
# docs/platform/ci.md explains what runs where.

PRE_COMMIT_VERSION := 4.7.0

.PHONY: ci guards secrets hooks reveal-heldout prepublic-scan

ci: ## Run the same checks as fast CI (lint, tests, contracts, faults, manifests, guards, secrets)
	scripts/ci/run.sh all

guards: ## Run the repo guards on the tree and the full history
	scripts/ci/run.sh guards

secrets: ## Run gitleaks over the full history
	scripts/ci/run.sh secrets

hooks: ## Install the pre-commit hooks (run once per clone)
	$(UV) tool install --quiet "pre-commit==$(PRE_COMMIT_VERSION)"
	"$$($(UV) tool dir --bin)/pre-commit" install --install-hooks
	@echo "hooks: installed. Every commit now runs ruff, the repo guards and gitleaks."

reveal-heldout: ## Commit the held-out suite (on/after its reveal date; checks every hash; HELDOUT_SET=v2 for v2)
	$(UV) run --frozen python scripts/guards/reveal_heldout.py

prepublic-scan: ## Before the repo goes public: guards + gitleaks over every branch and PR ref
	git fetch --quiet origin '+refs/heads/*:refs/remotes/origin/*' '+refs/pull/*/head:refs/remotes/origin/pr/*'
	$(UV) run --frozen python scripts/guards/check.py history --all
	scripts/guards/secrets.sh history --all

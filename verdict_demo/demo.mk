# Reproduction targets (P8, owner Anish). Included from the top-level Makefile.
# Runs on the system python3 (stdlib only) so `make doctor` works before uv is installed.

SYS_PY ?= python3
DEMO := $(SYS_PY) -m verdict_demo

.PHONY: doctor demo demo-down demo-approval-png results results-check readme-fill readme-check eval-full eval-sie-off eval-combine scrub-check scrub console

# HELDOUT_SET=v2: results/results-check/eval-full/eval-sie-off work on the second held-out set
# (results/v2/ and results/heldout-v2.md); unset = v1, unchanged.
export HELDOUT_SET

doctor: ## Check tools, Docker memory, ports, API keys and disk; print how to fix anything missing
	@$(DEMO) doctor

demo: ## Run the whole demo unattended (FRESH=1 rebuilds the cluster, INTERACTIVE=1 pauses at approvals, SCENARIOS=a,b runs a subset)
	@$(DEMO) run --fresh "$(FRESH)" --interactive "$(INTERACTIVE)" --only "$(SCENARIOS)" --verbose "$(VERBOSE)"

demo-approval-png: ## Regenerate docs/demo/approval.png from a fixture run (needs Google Chrome; no cluster)
	$(UV) run python scripts/approval_screenshot.py

demo-down: ## Stop the demo's background services and delete the kind cluster
	@$(DEMO) down

results: ## Rebuild every table and figure from results/raw/ offline (HELDOUT_SET=v2: results/v2/ + results/heldout-v2.md)
	@$(DEMO) results

results-check: ## Like `results`, then fail unless the rebuilt tables match the committed ones
	@$(DEMO) results --check

README_NUMBERS := $(SYS_PY) scripts/readme_numbers.py

readme-fill: ## Write every marked number in README.md and the demo storyboard from results/
	@$(README_NUMBERS) fill
	@$(README_NUMBERS) fill --readme docs/demo/storyboard.md

readme-check: ## Final check: README and storyboard numbers match results/, held-out only, no TBD
	@$(README_NUMBERS) check --strict
	@$(README_NUMBERS) check --strict --no-failures-block --readme docs/demo/storyboard.md

eval-full: ## Rerun the pre-registered held-out eval (prints time/cost estimate and asks; YES=1 skips the question; HELDOUT_SET=v2)
	@$(DEMO) eval-full --yes "$(YES)"

eval-sie-off: ## The pre-registered SIE-off arm: Verdict only, VERDICT_SIE=off, N=1 (YES=1, HELDOUT_SET=v2 as for eval-full)
	@$(DEMO) eval-full --arm sie-off --yes "$(YES)"

eval-combine: ## HELDOUT_SET=v2: join results/v2/headline and results/v2/sie-off into results/v2/raw/ (then `make results`)
	@$(DEMO) eval-combine

scrub-check: ## Fail if any tracked file or results/raw/ contains an API key or token
	@$(DEMO) scrub-check

scrub: ## Redact API keys and tokens in results/raw/ in place
	@$(DEMO) scrub

console: ## Open the Verdict Console on http://127.0.0.1:8800 (recorded runs, no cluster)
	@python3 verdict_demo/console/build.py
	@python3 verdict_demo/console/serve.py

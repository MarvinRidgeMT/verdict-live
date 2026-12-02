# SIE policy guard targets (owner: Abhinav; ADD-13). Included from the top-level Makefile.
# Calibration needs an SIE server: SIE_BASE_URL (default http://127.0.0.1:8081), SIE_API_KEY if hosted.

FAULTS_DIR ?= faults

.PHONY: guard-set guard-calibrate

guard-set: ## Rebuild the guard's labelled tool-call set from train fixes + unsafe seed
	$(UV) run python -m verdict_eval.guard_set --faults-dir $(FAULTS_DIR)

guard-calibrate: ## Score the labelled set with SIE, write guard/thresholds.json + results/guard.md
	$(UV) run python -m verdict_eval.guard_calibrate

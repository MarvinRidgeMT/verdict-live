# Tighter Tier 1 conformal sets from more TRAIN runs (eval/verdict_eval/conformal_more.py).
# Included from the root Makefile. Default is a dry run: schedule + SIE/Claude/cluster cost,
# refused (exit 4) past SIE_MAX_USD. DRY_RUN=0 runs N train runs through tier1_gate (cluster,
# claude, SIE; the gate takes the cluster lock per run) and refits into CMH_OUT, never into
# evidence/calibration/. Docs: docs/evidence/conformal-more-history.md

CMH = $(UV) run python -m verdict_eval.conformal_more
CMH_N ?= 114
ifeq ($(origin N),command line)
CMH_N := $(N)
endif
DRY_RUN ?= 1
CMH_OUT ?= .cache/conformal-more-history/n$(CMH_N)
CMH_RUNS ?= runs
CMH_SLOTS ?= 1
EXISTING_RUNS ?=
EXISTING_LABELS ?=
CMH_EXISTING = $(if $(EXISTING_RUNS),--existing-runs $(EXISTING_RUNS) --existing-labels $(EXISTING_LABELS))

.PHONY: calibrate-more-history calibrate-more-history-estimate

calibrate-more-history-estimate: ## Conformal: offline set-size/coverage estimate for 2x/4x runs (bootstrap with EXISTING_RUNS/EXISTING_LABELS); no SIE
	$(CMH) estimate $(if $(EXISTING_RUNS),--runs $(EXISTING_RUNS) --labels $(EXISTING_LABELS))

calibrate-more-history: ## Conformal: N more train runs + refit into CMH_OUT (DRY_RUN=1 default: cost only; refuses past SIE_MAX_USD)
ifeq ($(DRY_RUN),0)
	$(CMH) plan --n $(CMH_N) --out $(CMH_OUT) --slots $(CMH_SLOTS) $(if $(EXISTING_RUNS),--existing-runs $(EXISTING_RUNS))
	$(CMH) run --out $(CMH_OUT) --runs $(CMH_RUNS)
	$(CMH) fit --out $(CMH_OUT) --runs $(CMH_RUNS) $(CMH_EXISTING)
else
	$(CMH) plan --n $(CMH_N) --out $(CMH_OUT) --slots $(CMH_SLOTS) --dry-run $(if $(EXISTING_RUNS),--existing-runs $(EXISTING_RUNS))
endif

# P6 training history (eval/verdict_eval/history). Included from the root Makefile.
# `make history` holds the cluster lock for long stretches; tell the team first.

BUDGET_H ?= 8
HISTORY = $(UV) run python -m verdict_eval.history

.PHONY: history-plan history history-resume history-summary history-validate history-package history-sim history-artifacts

history-plan: ## P6: print the plan (variants x K + healthy = total, ETA)
	$(HISTORY) plan --budget-h $(BUDGET_H)

history: ## P6: generate the training history (asks first; holds the cluster lock)
	$(HISTORY) run --budget-h $(BUDGET_H)

history-resume: ## P6: continue an interrupted history run
	$(HISTORY) run --resume

history-summary: ## P6: counts per family/label, failures, time, disk size
	$(HISTORY) summary

history-validate: ## P6: schema, leak, label and balance checks over data/history
	$(HISTORY) validate

history-package: ## P6: write history-<date>.tar.zst
	$(HISTORY) package

history-sim: ## P6: whole pipeline on the simulated platform (no cluster), into data/history-sim
	rm -rf data/history-sim
	$(HISTORY) run --simulate --yes --seed 7
	$(HISTORY) summary --simulate

HISTORY_ARTIFACTS ?= docs/platform/history

history-artifacts: ## P6: copy README, plan and summary from data/history to a tracked folder to commit
	mkdir -p $(HISTORY_ARTIFACTS)
	cp data/history/README.md data/history/plan.json data/history/summary.md $(HISTORY_ARTIFACTS)/

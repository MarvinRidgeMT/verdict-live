PY ?= python3
BUDGET_H ?= 8

.PHONY: history history-plan history-summary history-validate history-package history-sim test test-live

history-plan:
	$(PY) -m verdict_eval.history plan --budget-h $(BUDGET_H)

history:
	$(PY) -m verdict_eval.history run --budget-h $(BUDGET_H)

history-summary:
	$(PY) -m verdict_eval.history summary

history-validate:
	$(PY) -m verdict_eval.history validate

history-package:
	$(PY) -m verdict_eval.history package

# Whole pipeline against the simulated platform, into data/history-sim/.
history-sim:
	rm -rf data/history-sim
	$(PY) -m verdict_eval.history run --simulate --yes --seed 7
	$(PY) -m verdict_eval.history summary --simulate

test:
	$(PY) -m pytest

test-live:
	$(PY) -m pytest -m live

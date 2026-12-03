# Evidence pipeline targets (owner: Abhinav). Included from the root Makefile.
EV_CMD := uv run python -m evidence
EV_HISTORY ?= data/history
EV_INCIDENT ?= docs/examples/oom-train/incident.json
EV_RUN_DIR ?= .cache/evidence/try

.PHONY: evidence-try evidence-try-off sie-smoke sie-smoke-report sie-cost evidence-decide-test evidence-calibrate evidence-calibrate-report evidence-calibrate-tier1 evidence-test evidence-memory-load

evidence-try: ## Evidence: run the pipeline on EV_INCIDENT (SIE if configured) into EV_RUN_DIR
	$(EV_CMD) --incident $(EV_INCIDENT) --run-dir $(EV_RUN_DIR) --no-runlog

evidence-try-off: ## Evidence: same, rules only (the VERDICT_SIE=off ablation)
	VERDICT_SIE=off $(EV_CMD) --incident $(EV_INCIDENT) --run-dir $(EV_RUN_DIR) --no-runlog

sie-smoke: ## Evidence: one live call per SIE job (needs SIE_API_KEY in .env)
	uv run python -m evidence.smoke jobs

sie-smoke-report: ## Evidence: cold + 3 warm live calls per SIE job -> docs/evidence/sie-smoke.md (stops at $0.50)
	uv run python -m evidence.smoke report

sie-cost: ## Evidence: SIE spend so far, per job (from .cache/sie/ledger.jsonl)
	uv run python -m evidence.smoke cost

evidence-decide-test: ## Evidence: decide questions on the example incident
	uv run python -m evidence.smoke decide

evidence-calibrate: ## Evidence: fit cause model + conformal + memory from TRAIN history (EV_HISTORY)
	uv run python -m verdict_eval.cause_truth history --history $(EV_HISTORY)
	uv run python -m evidence.calibrate fit --history $(EV_HISTORY)

evidence-calibrate-report: ## Evidence: same as calibrate but writes nothing
	uv run python -m verdict_eval.cause_truth history --history $(EV_HISTORY)
	uv run python -m evidence.calibrate report --history $(EV_HISTORY)

EV_RUNS ?= runs
EV_LABELS ?= docs/examples/tier1-gate-labels.json
evidence-calibrate-tier1: ## Evidence: conformal on Tier 1 probs (EV_RUNS/<run>/tier1_probs.json + EV_LABELS)
	uv run python -m verdict_eval.cause_truth runs --runs $(EV_RUNS) --labels $(EV_LABELS)
	uv run python -m evidence.calibrate fit-tier1 --runs $(EV_RUNS)

evidence-memory-load: ## Evidence: load reports queued in runs/memory_pending.jsonl into incident memory (idempotent)
	uv run python -m evidence.memory load-pending

evidence-test: ## Evidence: unit tests
	uv run pytest -q evidence

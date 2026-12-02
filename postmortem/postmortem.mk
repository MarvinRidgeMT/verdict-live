# Incident report targets (S4: one cited report = postmortem + timeline). Included from Makefile.
.PHONY: report

RUN ?=

report: ## Write runs/<incident_id>/report.md + .json from a run (RUN=<run_id|path>; NO_LLM=1, NO_MEMORY=1)
	@test -n "$(RUN)" || { echo "usage: make report RUN=<run_id or runs/<run_id>>"; exit 2; }
	$(UV) run python -m postmortem --run "$(RUN)" $(if $(NO_LLM),--no-llm,) $(if $(NO_MEMORY),--no-memory,)

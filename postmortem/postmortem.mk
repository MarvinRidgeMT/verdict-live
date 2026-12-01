# Postmortem targets (ADD-08, owner Sid). Included from the top-level Makefile.
.PHONY: postmortem

RUN_DIR ?=

postmortem: ## Write postmortem.md/.json for one incident (RUN_DIR=runs/<incident_id>; NO_MEMORY=1 skips memory)
	@test -n "$(RUN_DIR)" || { echo "usage: make postmortem RUN_DIR=runs/<incident_id>"; exit 2; }
	$(UV) run python -m postmortem --run-dir "$(RUN_DIR)" $(if $(NO_MEMORY),--no-memory,)

# Signed verify results and hash-chained run logs (owner: Anish, ADD-06).
# Included from platform/platform.mk. See docs/platform/audit-chain.md.

RUN ?=
LOG ?=

.PHONY: keys audit-verify audit-seal

keys: ## Create .secrets/verify.key (32 random bytes, mode 600) if missing
	$(UV) run python -m verdict_common.signing keygen

audit-verify: ## Re-check every run-log chain, seal and signed document (RUN=<run folder> for one)
	$(UV) run python -m verdict_common.audit verify $(if $(RUN),--run $(RUN))

audit-seal: ## Record a run log's final hash in runs/chain_index.jsonl (LOG=runs/<run>/runlog.jsonl)
	@test -n "$(LOG)" || { echo "usage: make audit-seal LOG=runs/<run>/runlog.jsonl" >&2; exit 2; }
	$(UV) run python -m verdict_common.audit seal $(LOG)

# Signed verify results and hash-chained run logs (owner: Anish, ADD-06).
# Included from platform/platform.mk. See docs/platform/audit-chain.md.

RUN ?=
LOG ?=
INDEX_HEAD ?=
REQUIRE_SEALED ?=
ALLOW_UNKEYED ?=

.PHONY: keys audit-verify audit-seal

keys: ## Create .secrets/verify.key (32 random bytes, mode 600) if missing
	$(UV) run python -m verdict_common.signing keygen

audit-verify: ## Re-check run-log chains, seals and signed documents (RUN=<run>, INDEX_HEAD=<published head>, REQUIRE_SEALED=1, ALLOW_UNKEYED=1)
	$(UV) run python -m verdict_common.audit verify $(if $(RUN),--run $(RUN)) $(if $(INDEX_HEAD),--expect-index-head $(INDEX_HEAD)) $(if $(REQUIRE_SEALED),--require-sealed) $(if $(ALLOW_UNKEYED),--allow-unkeyed)

audit-seal: ## Record a run log's final hash in runs/chain_index.jsonl (LOG=runs/<run>/runlog.jsonl)
	@test -n "$(LOG)" || { echo "usage: make audit-seal LOG=runs/<run>/runlog.jsonl" >&2; exit 2; }
	$(UV) run python -m verdict_common.audit seal $(LOG)

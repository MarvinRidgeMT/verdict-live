# Verdict Live. `make help` lists every target (any line `target: ## description`).
# Platform targets (cluster, sync, RAM) live in platform/platform.mk.

.DEFAULT_GOAL := help
SHELL := /bin/bash

UV ?= uv

.PHONY: help test test-live lint

help: ## List targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) \
		| sort -u \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

test: ## Run unit tests (never live tests)
	$(UV) run pytest -m "not live"

test-live: ## Run tests that need the kind-verdict cluster
	RUN_LIVE=1 $(UV) run pytest -m live

lint: ## Lint with ruff
	$(UV) run ruff check .
	$(UV) run ruff format --check .

include platform/platform.mk
include faults/faults.mk
include incident/incident.mk
include integration/integration.mk
include scripts/ci/ci.mk
include eval/history.mk
include eval/conformal_more.mk
include evidence/evidence.mk
include verdict_demo/demo.mk
include eval/verdict_eval/baselines/holmes/holmes.mk

include postmortem/postmortem.mk
include guard/guard.mk

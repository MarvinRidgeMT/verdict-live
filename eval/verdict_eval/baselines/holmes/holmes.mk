# HolmesGPT second baseline (ADD-11). Included from the root Makefile.
HOLMES_DIR := eval/verdict_eval/baselines/holmes
HOLMES_IMAGE ?= verdict-holmes:0.49.0
# Build context: only the files the image needs (gitignored; overwritten on every build).
HOLMES_CTX := $(HOLMES_DIR)/.build
GUARD_SRC := eval/verdict_eval/baseline/tools.py

.PHONY: holmes-image holmes-test

holmes-image: ## Build the pinned HolmesGPT image (no cluster change)
	mkdir -p $(HOLMES_CTX)
	cp $(HOLMES_DIR)/Dockerfile $(HOLMES_DIR)/runner.py $(HOLMES_DIR)/image_tools.py $(HOLMES_CTX)/
	cp $(GUARD_SRC) $(HOLMES_CTX)/baseline_tools.py
	docker build --build-arg GUARD_SHA=$$(shasum -a 256 $(GUARD_SRC) | cut -c1-64) \
		-t $(HOLMES_IMAGE) $(HOLMES_CTX)
	@docker image inspect $(HOLMES_IMAGE) \
		--format 'built {{.Id}} guard {{index .Config.Labels "org.verdict.guard-sha256"}}'
	@docker run --rm --entrypoint sh $(HOLMES_IMAGE) -c \
		'pip show holmesgpt litellm | grep -E "^(Name|Version)"; /usr/local/lib/verdict/kubectl version --client | head -1; sha256sum /opt/holmes-freeze.txt'

holmes-test: ## Unit tests of the Holmes adapter and runner
	$(UV) run pytest $(HOLMES_DIR) -q

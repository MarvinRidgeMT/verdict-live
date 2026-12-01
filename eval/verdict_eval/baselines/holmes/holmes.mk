# HolmesGPT second baseline (ADD-11). Included from the root Makefile.
HOLMES_DIR := eval/verdict_eval/baselines/holmes
HOLMES_IMAGE ?= verdict-holmes:0.49.0

.PHONY: holmes-image holmes-test

holmes-image: ## Build the pinned HolmesGPT image (no cluster change)
	docker build -t $(HOLMES_IMAGE) $(HOLMES_DIR)
	@docker image inspect $(HOLMES_IMAGE) --format 'built {{.Id}}'
	@docker run --rm --entrypoint sh $(HOLMES_IMAGE) -c \
		'pip show holmesgpt litellm | grep -E "^(Name|Version)"; kubectl version --client | head -1; sha256sum /opt/holmes-freeze.txt'

holmes-test: ## Unit tests of the Holmes adapter and runner
	$(UV) run pytest $(HOLMES_DIR) -q

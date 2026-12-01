# Evidence targets (owner: Abhinav). Included from the top-level Makefile.

# Florence-2 is not on SIE Serverless, so screenshots need a local SIE server. Pinned to the
# release matching sie-sdk 0.11.5 (tags: ghcr.io/superlinked/sie-server). Host port 18080,
# because the boutique frontend port-forward already uses 8080.
SIE_IMAGE ?= ghcr.io/superlinked/sie-server:v0.11.5-cpu-default
SIE_LOCAL_PORT ?= 18080

.PHONY: human-attach human-evidence human-evidence-nosie sie-local sie-local-stop

human-attach: ## Attach human files: make human-attach INCIDENT=inc-... FILE="a.png b.m4a" [HUMAN_TZ=..] [AUTHOR=..] [RECORDED_AT=..]
	@test -n "$(INCIDENT)" && test -n "$(FILE)" || { echo "usage: make human-attach INCIDENT=inc-... FILE=path"; exit 2; }
	$(UV) run python -m evidence.human attach $(INCIDENT) $(FILE) \
		$(if $(HUMAN_TZ),--tz $(HUMAN_TZ)) $(if $(AUTHOR),--author $(AUTHOR)) $(if $(RECORDED_AT),--recorded-at $(RECORDED_AT))

human-evidence: ## Build runs/<INCIDENT>/human_evidence.json (SIE on)
	@test -n "$(INCIDENT)" || { echo "usage: make human-evidence INCIDENT=inc-..."; exit 2; }
	$(UV) run python -m evidence.human run $(INCIDENT)

human-evidence-nosie: ## Same, ablation: VERDICT_SIE=off (text only, rules, zero SIE calls)
	@test -n "$(INCIDENT)" || { echo "usage: make human-evidence-nosie INCIDENT=inc-..."; exit 2; }
	VERDICT_SIE=off $(UV) run python -m evidence.human run $(INCIDENT)

sie-local: ## Start the local SIE server (Florence-2) on 127.0.0.1:$(SIE_LOCAL_PORT)
	docker run -d --name verdict-sie-local -p 127.0.0.1:$(SIE_LOCAL_PORT):8080 \
		-v verdict-sie-hf-cache:/app/.cache/huggingface $(SIE_IMAGE)
	@echo "export SIE_LOCAL_URL=http://localhost:$(SIE_LOCAL_PORT)"

sie-local-stop: ## Stop and remove the local SIE server
	-docker rm -f verdict-sie-local

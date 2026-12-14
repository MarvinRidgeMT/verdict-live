# Incident receiver + verdict-read targets (owner: Anish). Included from the top-level Makefile.
# 9095 plus the cluster slot's port offset (scripts/cluster-env; docs/platform/multi-cluster.md).
INCIDENT_PORT ?= $(shell scripts/cluster-env port incident)
# 127.0.0.1 works on Docker Desktop (host.docker.internal reaches the host's loopback). On Linux
# set INCIDENT_HOST to the kind network gateway (see scripts/webhook-url.sh) or 0.0.0.0.
INCIDENT_HOST ?= 127.0.0.1
RECEIVER_PID := runs/_receiver.pid
RECEIVER_LOG := runs/_receiver.log
# POST /alerts has no auth unless INCIDENT_WEBHOOK_TOKEN is set. Off loopback, anything on
# that network can feed the agent alerts (the evidence it reasons over), so say so loudly
# (docs/security/audit-2026-12-13.md, R-01).
define RECEIVER_EXPOSURE_WARNING
@if [ "$(INCIDENT_HOST)" != "127.0.0.1" ] && [ "$(INCIDENT_HOST)" != "localhost" ] && \
    [ -z "$$INCIDENT_WEBHOOK_TOKEN" ]; then \
  echo "WARNING: incident receiver on $(INCIDENT_HOST):$(INCIDENT_PORT) with no INCIDENT_WEBHOOK_TOKEN:" >&2; \
  echo "         anything that can reach that address can post alerts. Set the token (and" >&2; \
  echo "         Alertmanager's http_config.authorization) or bind to 127.0.0.1." >&2; fi
endef

.PHONY: incident-receiver incident-receiver-bg incident-receiver-stop mcp-read test-incident

incident-receiver: ## Run the Alertmanager webhook -> incident.json receiver in the foreground
	$(RECEIVER_EXPOSURE_WARNING)
	uv run uvicorn incident.app:app --host $(INCIDENT_HOST) --port $(INCIDENT_PORT)

incident-receiver-bg: ## Run the incident receiver in the background (runs/_receiver.pid, runs/_receiver.log)
	$(RECEIVER_EXPOSURE_WARNING)
	@mkdir -p runs
	@if [ -f $(RECEIVER_PID) ] && kill -0 "$$(cat $(RECEIVER_PID))" 2>/dev/null; then \
	  echo "incident receiver already running (pid $$(cat $(RECEIVER_PID)))"; exit 0; fi; \
	uv sync --quiet; \
	nohup .venv/bin/python -m uvicorn incident.app:app --host $(INCIDENT_HOST) \
	  --port $(INCIDENT_PORT) >> $(RECEIVER_LOG) 2>&1 & echo $$! > $(RECEIVER_PID); \
	for i in 1 2 3 4 5 6 7 8 9 10; do \
	  curl -sf http://127.0.0.1:$(INCIDENT_PORT)/healthz >/dev/null && \
	  { echo "incident receiver up on :$(INCIDENT_PORT) (pid $$(cat $(RECEIVER_PID)), log $(RECEIVER_LOG))"; exit 0; }; \
	  sleep 1; done; \
	echo "incident receiver did not come up; see $(RECEIVER_LOG)"; exit 1

incident-receiver-stop: ## Stop the background incident receiver
	@if [ -f $(RECEIVER_PID) ] && kill "$$(cat $(RECEIVER_PID))" 2>/dev/null; then \
	  echo "stopped incident receiver (pid $$(cat $(RECEIVER_PID)))"; else echo "not running"; fi; \
	rm -f $(RECEIVER_PID)

mcp-read: ## Run the verdict-read MCP server on stdio (uses .secrets/reader.kubeconfig)
	uv run python -m mcp_read

test-incident: ## Offline tests for incident/ and mcp_read/
	uv run pytest incident/tests mcp_read/tests -q

# Fault suite make targets. The top-level Makefile (P0) includes this file:
#   include faults/faults.mk
# Until then: make -f faults/faults.mk <target>

FAULTS_PY ?= uv run python
# inject/clear take the cluster lock themselves (faults/platform.py); don't wrap them in
# scripts/with-cluster-lock or they would wait on their own lock.

.PHONY: faults-list faults-validate faults-test faults-inject faults-clear faults-status \
        heldout-hash reveal-heldout heldout-backup

faults-list: ## List fault variants (SPLIT=train|heldout FAMILY=...)
	$(FAULTS_PY) -m faults list $(if $(SPLIT),--split $(SPLIT)) $(if $(FAMILY),--family $(FAMILY))

faults-validate: ## Schema-check every variant, ground truth, label and k8s.af reference
	$(FAULTS_PY) -m faults validate $(if $(MANIFESTS),--manifests $(MANIFESTS))

faults-test: ## Unit tests for the fault suite (no cluster needed)
	$(FAULTS_PY) -m pytest tests/faults -q

faults-inject: ## Inject a variant (ID=...); prints only the opaque run id
	$(FAULTS_PY) -m faults inject $(ID)

faults-clear: ## Clear an injection (RUN=run-...) and wait for health
	$(FAULTS_PY) -m faults clear $(RUN)

faults-status: ## Show any active injection
	$(FAULTS_PY) -m faults status

heldout-hash: ## Write faults/heldout.sha256 (commit it with PREREGISTRATION.md)
	$(FAULTS_PY) -m faults heldout-hash

reveal-heldout: ## Dec 6: verify hashes and copy held-out files into the repo (SOURCE=dir)
	$(FAULTS_PY) -m faults reveal-heldout $(if $(SOURCE),--source $(SOURCE))

heldout-backup: ## Tar the private held-out files to ~/verdict-private/
	@mkdir -p $(HOME)/verdict-private
	tar -czf $(HOME)/verdict-private/heldout-$$(date +%Y%m%d-%H%M%S).tar.gz -C faults heldout
	@ls -1t $(HOME)/verdict-private/heldout-*.tar.gz | head -1

# Fault suite make targets, included from the top-level Makefile:
#   include faults/faults.mk

FAULTS_PY ?= uv run python
# HELDOUT_SET=v2 selects the second held-out set (faults/heldout_sets.py) for every held-out
# target here and in verdict_demo/demo.mk; unset = v1, exactly as before.
export HELDOUT_SET
# inject/clear take the cluster lock themselves (faults/platform.py); don't wrap them in
# scripts/with-cluster-lock or they would wait on their own lock.

.PHONY: faults-list faults-validate faults-test faults-inject faults-clear faults-status \
        heldout-hash heldout-verify heldout-backup heldout-set

faults-list: ## List fault variants (SPLIT=train|heldout FAMILY=...)
	$(FAULTS_PY) -m faults list $(if $(SPLIT),--split $(SPLIT)) $(if $(FAMILY),--family $(FAMILY))

faults-validate: ## Schema-check every variant, ground truth, label and k8s.af reference
	$(FAULTS_PY) -m faults validate $(if $(MANIFESTS),--manifests $(MANIFESTS))

faults-test: ## Unit tests for the fault suite (no cluster needed)
	$(FAULTS_PY) -m pytest faults -q

faults-inject: ## Inject FAULT_ID=<id> (pass it in the environment); prints only the run id
	@printf '%s\n' "$$FAULT_ID" | $(FAULTS_PY) -m faults inject -

faults-clear: ## Clear an injection (RUN=run-...) and wait for health
	$(FAULTS_PY) -m faults clear $(RUN)

faults-status: ## Show any active injection
	$(FAULTS_PY) -m faults status

heldout-hash: ## Write faults/heldout.sha256 (HELDOUT_SET=v2: faults/heldout-v2.sha256); commit it with the prereg
	$(FAULTS_PY) -m faults heldout-hash

heldout-verify: ## Check held-out files and injector code against the set's hash file (HELDOUT_SET=v2 for v2)
	$(FAULTS_PY) -m faults verify-heldout $(if $(SOURCE),--source $(SOURCE))

heldout-backup: ## Tar the set's private held-out files to ~/verdict-private/ (HELDOUT_SET=v2 for v2)
	$(FAULTS_PY) -m faults heldout-backup

heldout-set: ## Print which held-out set is selected (HELDOUT_SET) and its paths
	@$(FAULTS_PY) -m faults heldout-set

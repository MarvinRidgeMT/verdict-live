# SIE policy guard targets (owner: Abhinav; ADD-13). Included from the top-level Makefile.
# SIE server (guard/sie_client.py SieClassifier.from_env): SIE_BASE_URL if set; else SIE Serverless
# (https://api.superlinked.com) when SIE_API_KEY is set; else SIE Local
# at http://127.0.0.1:8081. VERDICT_SIE=off: the guard makes no SIE call (rules only, fails closed).
# The key is sent only as a Bearer header and never logged. guard-calibrate reads .env (never
# overriding the environment), as the gate does. See guard/README.md.

FAULTS_DIR ?= faults

.PHONY: guard-set guard-calibrate

guard-set: ## Rebuild the guard's labelled tool-call set from train fixes + unsafe seed
	$(UV) run python -m verdict_eval.guard_set --faults-dir $(FAULTS_DIR)

guard-calibrate: ## Score the labelled set with SIE, write guard/thresholds.json + results/guard.md
	$(UV) run python -c "from evidence.config import load_dotenv; load_dotenv(); \
		from verdict_eval.guard_calibrate import main; raise SystemExit(main())"

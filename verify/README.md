# verify/ (owner: Anish)

Python package `verify`: verify contracts (what "fixed" means for each kind of incident), the independent health checks that judge them, undo (`git revert` of the fix commit followed by `make sync`), and fix-test copies used to dry-run a patch before it touches the real manifests. Every verification run emits a document matching `contracts/verify.schema.json` and run-log lines via `verdict_common.runlog`. Health checks must not trust the agent's own claims; they observe the cluster directly.

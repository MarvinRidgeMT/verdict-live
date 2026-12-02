# verdict_common/ (owner: Anish)

Tiny shared Python module used by every package: `cluster.py` (kube-context guard and the cluster lock), `runlog.py` (append one validated run-log line), `tracing.py` (a run-log line plus its OpenTelemetry span in one call; see `docs/platform/tracing.md`) and `ids.py` (opaque IDs). `cluster.py` uses only the standard library so `scripts/with-cluster-lock` can run it with any Python 3.

ADD-06 (`docs/platform/audit-chain.md`): `signing.py` signs and checks platform documents with HMAC-SHA256 (`sign`, `verify_sig`, `verified_pass`, `load_signed`, `write_signed_json`; key from `make keys`). `runlog.py` hash-chains every line under a file lock. `audit.py` re-checks chains, seals (`runs/chain_index.jsonl`) and signatures (`make audit-verify`). `audit_testkit.py` builds a platform-written run for tests and the red team.

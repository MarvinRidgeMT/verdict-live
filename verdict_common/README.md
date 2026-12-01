# verdict_common/ (owner: Anish)

Tiny shared Python module used by every package: `cluster.py` (kube-context guard and the cluster lock), `runlog.py` (append one validated run-log line) and `ids.py` (opaque IDs). `cluster.py` uses only the standard library so `scripts/with-cluster-lock` can run it with any Python 3.

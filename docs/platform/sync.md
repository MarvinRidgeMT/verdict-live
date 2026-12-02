# make sync and drift

`make sync` (`platform/sync.sh`) builds `platform/manifests/` at HEAD and server-side
applies it as field manager `verdict-sync` with `--force-conflicts`. This page covers
the one thing server-side apply cannot do on its own, and how sync deals with it.

## The limitation

Server-side apply removes a field that disappeared from Git only if `verdict-sync` is
the field's **only** owner. If any other field manager also owns it, the field stays on
the live object. For example:

- `kubectl replace` records manager `kubectl-replace` as an owner of every field it wrote.
- `kubectl patch`, `kubectl set`, `kubectl scale` and `kubectl rollout restart` each
  record their own manager.

Example (reproduced on the cluster):

1. Git has frontend env vars `A` and `B`; sync applies them.
2. A tool restores the Deployment with `kubectl replace` (manager `kubectl-replace`).
3. A commit removes `B`; sync applies. `verdict-sync` gives up `B`, but `kubectl-replace`
   still owns it, so `B` stays in the pod template.
4. `kubectl diff --server-side` against Git shows **no difference**, because it shows what
   applying would change, and applying would not remove `B`.

So live state can differ from Git without any diff noticing it.

## What sync does

After the apply, sync reads every synced object back with its `managedFields`.
`scripts/sync_drift.py` then looks for fields that another manager owns and
`verdict-sync` does not.

Ownership alone over-reports. An object whose `managedFields` were cleared at some
point gets a `before-first-apply` entry that owns every field it had at the time,
including defaults such as `dnsPolicy` and probe thresholds. So for each such field,
sync also compares the live value with the Git object as the API server would store
it: a server-side dry-run create of a renamed copy, which fills in the same defaults.
A field is **drift** only if its live value differs from that, or Git does not have it
at all.

If there is drift, sync **fails**: it exits non-zero, and the
run-log line has `ok: false` and the count of drifted objects. It names the object, the
manager and each field, e.g.:

```
boutique Deployment/frontend: 4 field(s) owned by kubectl-replace (Update), not by verdict-sync:
    spec.template.spec.containers[name=server].env[name=B]
    ...
```

Not counted as drift:

- Fields that `verdict-sync` also owns. They match Git; `--force-conflicts` makes sure
  of that.
- The built-in control-plane managers: `kube-apiserver`, `kube-controller-manager`,
  `kube-scheduler` and `kubelet`. They own derived fields such as the
  `deployment.kubernetes.io/revision` annotation, which is also ignored when another
  manager co-owns it.
- Fields whose live value equals the defaulted Git object.
- The status subresource.
- Fields the API server allocates or maintains: Service `clusterIP`/`clusterIPs` and
  the namespace `kubernetes.io/metadata.name` label.

## Fixing drift

Run:

```
make sync-repair    # = platform/sync.sh --repair-drift, under the cluster lock
```

For each drifted object and manager, it does two things:

1. Changes that manager's `managedFields` entry from `Update` to `Apply`. This is the
   same step kubectl takes when it upgrades client-side apply to server-side apply. JSON
   patch `test` ops make it refuse if the entry has moved.
2. Server-side applies an identity-only object (apiVersion, kind, name, namespace) as
   that manager.

Server-side apply then removes the fields only that manager owned and drops the
manager from the object. Fields it shared with `verdict-sync` stay, owned by
`verdict-sync`. Defaulted fields it owned are filled in again by the API server with
the same values, so they do not restart pods. Sync then checks again and fails if
anything is left.

Alternatively, remove the fields with the tool that wrote them.

## Keeping it from happening

Tools that restore or change synced objects should server-side apply as
`verdict-sync`, not use `kubectl replace` or `kubectl patch`. Then Git removals work.
P3 has asked P2's `faults clear` to do this.

`kubectl diff --server-side` alone cannot show drift. A check that must prove
"live == Git" (such as verify's `drift_free`) should also run
`scripts/sync_drift.py` on the target objects. Its `find_drift(obj, reference)` takes
one object from `kubectl get -o json --show-managed-fields`, plus optionally the
defaulted Git object (`defaulted_references`). verify depends on this, so treat
`find_drift(obj, reference=None) -> list[Drift]` and its rule as a stable contract: with
a reference, a field counts only if its live value differs from the defaulted Git object.

Verified on the cluster in a throwaway namespace, 2026-12-02:

1. A fault removes env `B` and a restore re-adds it with `kubectl replace`.
2. Sync runs with `B` in Git, then a commit drops `B`.
3. `B` stays on the cluster and `kubectl diff --server-side` reports nothing.
4. The check flags `B` under manager `kubectl-replace`.
5. `make sync-repair` removes `B` and takes the manager off; re-syncing is clean.

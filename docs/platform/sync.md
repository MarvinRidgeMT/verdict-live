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
`scripts/sync_drift.py` then reports any field that another manager owns and
`verdict-sync` does not. If there is one, sync **fails**: it exits non-zero, and the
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
  `deployment.kubernetes.io/revision` annotation and the
  `kubernetes.io/metadata.name` namespace label.
- The status subresource.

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
`verdict-sync`. Sync then checks again and fails if anything is left.

Alternatively, remove the fields with the tool that wrote them.

## Keeping it from happening

Tools that restore or change synced objects should server-side apply as
`verdict-sync`, not use `kubectl replace` or `kubectl patch`. Then Git removals work.
P3 has asked P2's `faults clear` to do this.

`kubectl diff --server-side` alone cannot show drift. A check that must prove
"live == Git" (such as verify's `drift_free`) should also run
`scripts/sync_drift.py` on the target objects. Its `find_drift(obj)` takes one object
from `kubectl get -o json --show-managed-fields`.

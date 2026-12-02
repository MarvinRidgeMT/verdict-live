# Runbook: Service selector mismatch (playbook `selector_restore`)
**Signal:** `ServiceNoEndpoints` firing while the backing Deployment's pods are Ready.
**Confirm (live, read-only):** the Service selector does not match the labels on the Deployment's Ready pods.
**Fix:** restore `spec.selector` from the parent of the newest window commit that changed it, only if that commit changed nothing else in the Service. Drift is re-synced.
**Step down when:** the live check doesn't confirm the mismatch, or there's no clean source.
**Verify:** contract `wrong_selector`.

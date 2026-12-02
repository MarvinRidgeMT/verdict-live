# Runbook: out-of-band drift (overlay `drift_resync`)
**Signal:** a field the matched playbook watches is owned in `managedFields` by a manager other than `verdict-sync`, and its live value differs from Git HEAD.
**Fix:** re-apply that one object from Git HEAD. Never `make sync`, which re-applies everything.
- Only when the drift happened inside `[window.start - 30m, first alert]`.

**Step down when:**
- the drift happened during the incident;
- the drifted field isn't one the playbook watches;
- the drift is an image change (admission R2);
- the live object can't be read.

**Verify:** the matched cause playbook's contract.

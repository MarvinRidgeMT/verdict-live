# Runbook: bad image tag (playbook `image_revert`)
**Signal:** ImagePullBackOff or ErrImagePull.
**Fix:** `git revert` the window commit that changed this container's image, only when that commit changed nothing else. The agent accounts can't edit images (admission R2), so this goes through verify's revert path.
**Step down when:**
- no such commit exists;
- the commit changed other lines;
- the image was changed out of band (drift). Re-syncing an image is an image edit, which R2 blocks.

**Verify:** contract `stuck_rollout`.

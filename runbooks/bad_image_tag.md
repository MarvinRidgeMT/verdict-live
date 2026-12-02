---
cause: bad_image_tag
---
# Image tag does not exist, new pods cannot pull

## Symptoms
- New pods wait in `ErrImagePull` / `ImagePullBackOff`; old ReplicaSet pods may still serve.
- Events `Failed` with `manifest unknown` or `not found`.
- Rollout stalls (`ProgressDeadlineExceeded`).

## Checks
1. Read the waiting reason and image of the new pods.
2. Compare the image tag with the last healthy commit.

## Fix
Roll the image back to the last known-good tag in Git.

## References
- https://kubernetes.io/docs/concepts/containers/images/

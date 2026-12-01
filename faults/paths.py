"""Filesystem layout of the fault suite. Everything is relative to the repo root."""

from __future__ import annotations

import os
from pathlib import Path

FAULTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = Path(os.environ.get("VERDICT_REPO_ROOT", FAULTS_DIR.parent)).resolve()

CAUSES_FILE = FAULTS_DIR / "causes.yaml"
K8S_AF_FILE = FAULTS_DIR / "k8s_af.yaml"
TRAIN_DIR = FAULTS_DIR / "suite" / "train"
# After the Dec 6 reveal, held-out specs are copied here and committed.
REVEALED_HELDOUT_DIR = FAULTS_DIR / "suite" / "heldout"
GROUND_TRUTH_DIR = FAULTS_DIR / "ground_truth"

# Private until Dec 6 (gitignored). Specs at the top level, ground truth in a subfolder.
HELDOUT_DIR = FAULTS_DIR / "heldout"
HELDOUT_GT_DIR = HELDOUT_DIR / "ground_truth"
HELDOUT_HASH_FILE = FAULTS_DIR / "heldout.sha256"

# Private injection records (gitignored).
RUNS_DIR = FAULTS_DIR / ".runs"

MANIFESTS_REL = Path("platform") / "manifests"
WORKTREE_REL = Path(".worktrees") / "run"

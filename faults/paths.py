"""Filesystem layout of the fault suite. Everything is relative to the repo root."""

from __future__ import annotations

import os
from pathlib import Path

from faults import heldout_sets

FAULTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = Path(os.environ.get("VERDICT_REPO_ROOT", FAULTS_DIR.parent)).resolve()

CAUSES_FILE = FAULTS_DIR / "causes.yaml"
K8S_AF_FILE = FAULTS_DIR / "k8s_af.yaml"
TRAIN_DIR = FAULTS_DIR / "suite" / "train"
GROUND_TRUTH_DIR = FAULTS_DIR / "ground_truth"

# Held-out set chosen by $HELDOUT_SET (default v1; see heldout_sets.py). Private until its
# reveal (gitignored). Specs at the top level, ground truth in a subfolder.
HELDOUT_SET = heldout_sets.get()
HELDOUT_DIR = heldout_sets.private_dir(HELDOUT_SET, FAULTS_DIR.parent)
HELDOUT_GT_DIR = HELDOUT_DIR / "ground_truth"
HELDOUT_HASH_FILE = FAULTS_DIR.parent / HELDOUT_SET.hash_file
# v1's private dir, whatever set is selected (v2 checks it for duplicates).
HELDOUT_V1_DIR = FAULTS_DIR.parent / heldout_sets.SETS["v1"].dir

# Private injection records (gitignored).
RUNS_DIR = FAULTS_DIR / ".runs"

MANIFESTS_REL = Path("platform") / "manifests"
WORKTREE_REL = Path(".worktrees") / "run"

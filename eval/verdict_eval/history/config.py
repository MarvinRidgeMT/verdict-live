"""Constants for the training-history generator (P6)."""

import re
from pathlib import Path

HISTORY_DIR = Path("data/history")

DEFAULT_BUDGET_H = 8.0
MIN_REPEATS = 2
HEALTHY_FRACTION = 0.15

# Repeats differ by +/- this fraction in onset delay and load (USERS).
JITTER_FRACTION = 0.30

# Used when P2 has no recorded time-to-alert for a variant (spec: roughly 3-6 min).
FALLBACK_TIME_TO_ALERT_S = 150.0
FALLBACK_RESET_S = 60.0
FALLBACK_CLEAR_S = 45.0
EVIDENCE_COLLECTION_S = 20.0

# Give up waiting for an alert after this many times the recorded time-to-alert.
ALERT_TIMEOUT_FACTOR = 3.0
MIN_ALERT_TIMEOUT_S = 300.0

# Release the cluster lock between samples so a waiting session can take it.
LOCK_RELEASE_GAP_S = 5.0

RESET_RETRIES = 1
TRACE_CAP = 50
BALANCE_TOLERANCE = 0.20

BASELINE_CONTRACT = "baseline_health"
SAMPLE_ID_PREFIX = "hist"
HEALTHY_FAMILY = "healthy"

RUN_LOG_COMPONENT = "platform"
RUN_LOG_TOOL = "history_sample"

# Held-out variants live under faults/heldout/ (see .gitignore). Any path component
# spelled heldout / held_out / held-out counts as held out.
HELDOUT_PATH_PATTERN = re.compile(
    r"(?:^|[\\/])[^\\/]*held[-_]?out[^\\/]*(?:[\\/]|$)", re.IGNORECASE
)

# File names inside data/history/ (outside sample folders).
PLAN_FILE = "plan.json"
PROGRESS_FILE = "progress.jsonl"
LABELS_FILE = "labels.jsonl"
SUMMARY_JSON = "summary.json"
SUMMARY_MD = "summary.md"
README_FILE = "README.md"
VALIDATION_FILE = "validation.json"
TMP_SUFFIX = ".tmp"

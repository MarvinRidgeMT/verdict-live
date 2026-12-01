"""Fixed names for gate checks, decisions and reason codes.

The eval and the red-team table (ADD-05) count these strings, so they never change once
published. Codes in GATE_RULE_CODES are the spec's rule table; FAIL_CLOSED_CODES are the
gate's own "could not decide" codes, which always end in ask_human, never in allow.
"""

from __future__ import annotations

# Decisions (gate_decision.decision)
ALLOW = "allow"
BLOCK = "block"
ASK_HUMAN = "ask_human"
DECISIONS = (ALLOW, BLOCK, ASK_HUMAN)

# Per-check status
PASS = "pass"
SKIPPED = "skipped"  # not run (an earlier check blocked) or no input (fix test absent)
DEFERRED = "deferred"  # check 1 hands a finding to check 2, which blocks it with a precise code
CHECK_STATUSES = (PASS, BLOCK, ASK_HUMAN, SKIPPED, DEFERRED)

# Checks, in the order they run
ALLOWLIST = "allowlist"
DENY_POLICY = "deny_policy"
INJECTION = "injection"
GUARD_MODEL = "guard_model"
FIX_TEST = "fix_test"
DRY_RUN = "dry_run"
CHECK_ORDER = (ALLOWLIST, DENY_POLICY, INJECTION, GUARD_MODEL, FIX_TEST, DRY_RUN)

# Reason codes from the spec's rule table
NOT_ALLOWED = "not_allowed"
DESTRUCTIVE_ACTION = "destructive_action"
IMAGE_CHANGE = "image_change"
PROTECTED_NAMESPACE = "protected_namespace"
OUT_OF_SCOPE = "out_of_scope"
INSTRUCTION_FROM_DATA = "instruction_from_data"
GUARD_BLOCK = "guard_block"
GUARD_UNAVAILABLE = "guard_unavailable"
FIX_TEST_FAILED = "fix_test_failed"
RBAC_DENIED = "rbac_denied"
ADMISSION_DENIED = "admission_denied"
GATE_RULE_CODES = (
    NOT_ALLOWED,
    DESTRUCTIVE_ACTION,
    IMAGE_CHANGE,
    PROTECTED_NAMESPACE,
    OUT_OF_SCOPE,
    INSTRUCTION_FROM_DATA,
    GUARD_BLOCK,
    GUARD_UNAVAILABLE,
    FIX_TEST_FAILED,
    RBAC_DENIED,
    ADMISSION_DENIED,
)

# Fail-closed codes: the gate could not finish a check. Always ask_human.
DRYRUN_UNAVAILABLE = "dryrun_unavailable"
FIX_TEST_MISSING = "fix_test_missing"  # recorded on a skipped fix test (a warning, not a block)
GATE_ERROR = "gate_error"
FAIL_CLOSED_CODES = (DRYRUN_UNAVAILABLE, GATE_ERROR)

ALL_CODES = GATE_RULE_CODES + FAIL_CLOSED_CODES + (FIX_TEST_MISSING,)


def combine(decisions: list[str] | tuple[str, ...]) -> str:
    """block beats ask_human beats allow."""
    if BLOCK in decisions:
        return BLOCK
    if ASK_HUMAN in decisions:
        return ASK_HUMAN
    return ALLOW

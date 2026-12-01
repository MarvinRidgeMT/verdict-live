"""Verify contracts, health checks and undo for Verdict Live (owner: Anish).

Public API (signatures agreed with Sid and P5; details in docs/platform/verify.md):

    verify.run(contract, incident_id, targets, window_s, timeout_s) -> VerifyResult
    verify.apply_and_check(patch_path, contract, incident_id, identity="patcher",
                           targets=(), window_s=120, timeout_s=600) -> ApplyResult
    verify.undo(commit, incident_id) -> UndoResult
    verify.resync(incident_id, identity="patcher", targets=(), contract=None) -> ResyncResult
    verify.write_snapshot(path) -> dict
"""

from verify.apply import ApplyResult, apply_and_check, validate_patch
from verify.rollback import ResyncResult, UndoRefused, UndoResult, resync, undo
from verify.runner import VerifyResult, run
from verify.snapshot import take_snapshot, write_snapshot

__all__ = [
    "ApplyResult",
    "ResyncResult",
    "UndoRefused",
    "UndoResult",
    "VerifyResult",
    "apply_and_check",
    "resync",
    "run",
    "take_snapshot",
    "undo",
    "validate_patch",
    "write_snapshot",
]

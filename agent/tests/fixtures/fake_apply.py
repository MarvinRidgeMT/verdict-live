"""Test stand-in for P3's `verify apply-and-check`: writes apply.json (and, for a passing
verify, verify.json next to it), signed with the platform key the way verify/ signs them.

    fake_apply.py <out> <incident_id> <patch> <receipt-json> [exit_code] [sleep_s] [contract]

$FAKE_APPLY_SIGN=0 writes unsigned documents; $FAKE_VERIFY_INCIDENT writes verify.json for
another incident; $FAKE_VERIFY_EARLY=1 dates verify.json before this apply started.
verify.json names the run in $RUN_ID and the receipt's `commit` (a fixed SHA unless the
receipt gives one); $FAKE_VERIFY_RUN_ID / $FAKE_VERIFY_COMMIT replace them, to replay a
genuine pass from another run or fix (red team EF-05).
"""

import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from verdict_common.signing import sign, write_json_atomic

FIX_COMMIT = "9d0e7c1a5b3f2e4d6c8a0b1f3e5d7c9a1b2c3d4e"


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def main() -> int:
    out, inc, patch, doc = sys.argv[1:5]
    code = int(sys.argv[5]) if len(sys.argv) > 5 else 0
    time.sleep(float(sys.argv[6]) if len(sys.argv) > 6 else 0)
    requested = sys.argv[7] if len(sys.argv) > 7 else None  # the contract apply-and-check was given
    signed = os.environ.get("FAKE_APPLY_SIGN", "1") == "1"
    now = datetime.now(UTC)
    receipt = json.loads(doc)
    receipt.setdefault("commit", FIX_COMMIT)
    receipt.update(incident_id=inc, patch_sha256=hashlib.sha256(Path(patch).read_bytes()).hexdigest(),  # noqa: E501
                   started=iso(now))  # fmt: skip
    write_json_atomic(Path(out), sign(receipt, doc_type="apply") if signed else receipt)
    verify = receipt.get("verify") or {}
    if verify.get("pass") is True:
        started = now - timedelta(hours=1) if os.environ.get("FAKE_VERIFY_EARLY") == "1" else now
        vdoc = {"schema_version": "2.0", "incident_id": os.environ.get("FAKE_VERIFY_INCIDENT", inc),
                "run_id": os.environ.get("FAKE_VERIFY_RUN_ID", os.environ.get("RUN_ID")),
                "fix_commit": os.environ.get("FAKE_VERIFY_COMMIT", receipt["commit"]),
                "contract": verify.get("contract") or receipt.get("contract") or requested or "oom",
                "pass": True, "started": iso(started + timedelta(seconds=1)),
                "ended": iso(started + timedelta(seconds=2)), "checks": []}  # fmt: skip
        target = Path(out).parent / "verify.json"
        write_json_atomic(target, sign(vdoc, doc_type="verify") if signed else vdoc)
    return code


if __name__ == "__main__":
    sys.exit(main())

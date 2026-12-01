"""Fixtures for the audit script tests: make the scripts in audit/ importable by name."""

import sys
from pathlib import Path

AUDIT_DIR = Path(__file__).resolve().parents[1]
if str(AUDIT_DIR) not in sys.path:
    sys.path.insert(0, str(AUDIT_DIR))

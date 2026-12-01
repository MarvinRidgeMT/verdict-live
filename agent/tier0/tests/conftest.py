"""Tier 0 test fixtures. Test dirs have no __init__.py (importlib mode), so put this
directory on sys.path for the shared `tier0_builders` helper."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

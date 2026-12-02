import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "mcp_read" / "tests"))  # shared fakes and fixtures

from verdict_read_fixtures import backends, git_repo, isolated_runs  # noqa: E402, F401

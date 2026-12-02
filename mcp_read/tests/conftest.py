import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from verdict_read_fixtures import backends, git_repo, isolated_runs  # noqa: E402, F401

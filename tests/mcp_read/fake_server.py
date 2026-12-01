"""verdict-read over stdio with fake backends (used by test_protocol.py).

Usage: python fake_server.py <git-fixture-dir>
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fakes import GitFixture, make_backends  # noqa: E402

from mcp_read.server import build_server  # noqa: E402

if __name__ == "__main__":
    repo = Path(sys.argv[1])
    shas = dict(line.split("=", 1) for line in (repo.parent / "shas.txt").read_text().split())
    build_server(make_backends(GitFixture(repo, shas))).run("stdio")

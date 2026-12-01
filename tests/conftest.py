import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))


def pytest_collection_modifyitems(config, items):
    if os.environ.get("RUN_LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="needs the kind-verdict cluster; set RUN_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def isolated_runs(tmp_path, monkeypatch):
    """Every test writes run folders and run-log lines under its own tmp dir."""
    runs = tmp_path / "runs"
    monkeypatch.setenv("VERDICT_RUNS_DIR", str(runs))
    for var in (
        "RUN_ID",
        "INCIDENT_ID",
        "VERDICT_RUNLOG",
        "VERDICT_MANIFESTS_REF",
        "VERDICT_READ_MAX_CHARS",
        "INCIDENT_SUBSCRIBERS",
        "INCIDENT_WEBHOOK_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)
    return runs


@pytest.fixture
def git_repo(tmp_path):
    from fakes import make_git_repo

    return make_git_repo(tmp_path / "repo")


@pytest.fixture
def backends(git_repo):
    from fakes import make_backends

    return make_backends(git_repo)

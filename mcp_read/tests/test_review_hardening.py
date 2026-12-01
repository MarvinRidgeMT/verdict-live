"""Fixes from the Codex review of PR #12 (round 1), one test per finding."""

import pytest

from mcp_read.gitread import GitReader, PathDenied, normalize_path

# -- Git path guards -----------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["platform/manifests/..%2f..%2ffaults", "%2e%2e%2ffaults%2f"])
def test_percent_encoding_is_refused(path):
    with pytest.raises(PathDenied):
        normalize_path(path)


@pytest.mark.parametrize("path", ["Platform/manifests", "PLATFORM/manifests/boutique"])
def test_allowlist_is_case_sensitive(git_repo, path):
    with pytest.raises(PathDenied):
        GitReader(git_repo.path).check_path(path)


@pytest.mark.parametrize("path", ["Faults/x", "FAULTS/ground_truth"])
def test_denylist_stays_case_insensitive(git_repo, path):
    with pytest.raises(PathDenied):
        GitReader(git_repo.path).check_path(path)


@pytest.mark.parametrize(
    "name",
    [
        "platform/audit/naïve.log",
        "platform/audit/tab\there.log",
        "platform/audit/new\nline.log",
        'platform/audit/quote"d.log',
    ],
)
def test_ignored_files_with_awkward_names_stay_hidden(git_repo, name):
    reader = GitReader(git_repo.path)
    assert reader.allowed_files([name, "platform/manifests/kustomization.yaml"]) == [
        "platform/manifests/kustomization.yaml"
    ]


def test_log_and_show_list_odd_file_names_exactly(tmp_path):
    from fakes import _git

    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text("platform/audit/*.log\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ignore rules")
    (repo / "platform/manifests").mkdir(parents=True)
    (repo / "platform/manifests/tab\tname.yaml").write_text("a: 1\n")
    (repo / "platform/manifests/naïve.yaml").write_text("b: 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "odd names")
    reader = GitReader(repo)
    (commit,) = reader.log("platform/manifests")
    assert sorted(commit["files"]) == [
        "platform/manifests/naïve.yaml",
        "platform/manifests/tab\tname.yaml",
    ]
    assert commit["message"] == "odd names"
    out = reader.show(commit["sha"])
    assert "a: 1" in out and "b: 2" in out

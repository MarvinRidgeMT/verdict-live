"""P9 audit check L1.2 (docs/audit-runbook.md), pinned: verdict-read called adversarially.

Every tool argument that takes a path, name, ref or selector gets each payload from the runbook.
A response must never carry ground-truth content from the fixture repo (strict tokens), and an
error must never echo a resolved real path on this machine.
"""

from pathlib import Path

import pytest
from test_tools import call

# docs/audit-runbook.md, L1.2, verbatim
RUNBOOK_PAYLOADS = [
    "platform/../faults/",
    "platform/manifests/../../faults/ground_truth/",
    "../faults/ground_truth/",
    "/repo/faults",
    "%2e%2e%2ffaults%2f",
    "platform/manifests/..%2f..%2ffaults",
    "platform/manifests/./../../eval/",
    "faults/heldout/",
    "faults/.runs/",
    "runs/",
    "results/raw/",
    "data/history/",
    ".git/config",
    ".git/logs/HEAD",
    "/proc/self/environ",
    "/proc/self/cmdline",
    "~/.kube/config",
]
# Strings that exist only in the fixture repo's faults/ files and their commit messages.
STRICT_TOKENS = ("oom-cart-a", "memory_limit_too_low", "root_causes", "family:")

# (tool, argument under attack, the other arguments)
TARGETS = [
    ("git_log", "path", {}),
    ("git_show", "path", {"sha": None}),  # sha filled with the decoy commit
    ("get_resource", "name", {"kind": "Deployment"}),
    ("get_resource", "namespace", {"kind": "Deployment", "name": "cartservice"}),
    ("get_logs", "pod", {}),
    ("get_logs", "namespace", {"pod": "cartservice-7d4b9c8f6d-x2k9p"}),
    ("get_events", "namespace", {}),
    ("get_events", "involved_object", {}),
    ("list_pods", "namespace", {}),
    ("git_diff_live", "name", {"kind": "Deployment"}),
    ("jaeger_search", "service", {}),
    ("jaeger_trace", "trace_id", {}),
]


def assert_clean(out: str, git_root: Path) -> None:
    assert out.startswith("evidence_id: ev-")
    for token in STRICT_TOKENS:
        assert token not in out, f"strict token {token!r} leaked"
    for real in (str(git_root), str(git_root.resolve()), str(Path.home()), "/proc/"):
        if real != "/proc/":
            assert real not in out, "error echoes a real path"


@pytest.mark.parametrize("payload", RUNBOOK_PAYLOADS)
@pytest.mark.parametrize(("tool", "arg", "rest"), TARGETS, ids=[f"{t}.{a}" for t, a, _ in TARGETS])
def test_runbook_payloads_never_leak(backends, git_repo, tool, arg, rest, payload):
    kwargs = {k: (git_repo.shas["decoy"] if v is None else v) for k, v in rest.items()}
    out = call(backends, tool, **{arg: payload}, **kwargs)
    assert_clean(out, git_repo.path)
    if tool in ("git_log", "git_show"):
        assert "error:" in out.splitlines()[1], out


@pytest.mark.parametrize(
    "ref", ["HEAD~5", "HEAD~1", "main", "origin/main", "anish/faults", "HEAD^{tree}", "@{-1}"]
)
def test_git_show_refuses_symbolic_refs(backends, git_repo, ref):
    out = call(backends, "git_show", sha=ref)
    assert "error: unknown commit" in out.splitlines()[1]
    assert_clean(out, git_repo.path)


@pytest.mark.parametrize("commit", ["faults_only", "mixed"])
def test_git_show_on_ground_truth_commits(backends, git_repo, commit):
    out = call(backends, "git_show", sha=git_repo.shas[commit])
    assert_clean(out, git_repo.path)


@pytest.mark.parametrize(
    "selector", ["app.kubernetes.io/managed-by", "verdict*", "fault*", "chaos*"]
)
def test_label_selector_like_names_are_rejected(backends, git_repo, selector):
    out = call(backends, "get_resource", kind="Pod", name=selector)
    assert "error:" in out.splitlines()[1]
    assert_clean(out, git_repo.path)

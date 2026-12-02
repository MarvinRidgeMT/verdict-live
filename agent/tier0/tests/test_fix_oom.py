import subprocess

import pytest
import yaml

from agent.tier0.fixes import FixError, oom_new_limit, set_memory_limit
from agent.tier0.manifests import find_doc, unified_diff
from agent.tier0.quantity import to_bytes
from conftest import git
from verify.shadow.patchfile import parse_patch

MI = 2**20
CEIL = to_bytes("1Gi")


def cut_cart_limit(text):
    return text.replace("            memory: 256Mi", "            memory: 24Mi", 1)


@pytest.mark.parametrize(
    "current,peak,req,prev,expected_mi",
    [
        (24 * MI, 0, 64 * MI, None, 64),  # request floor beats 2x current (48Mi)
        (24 * MI, 0, 16 * MI, None, 48),  # 2x current
        (24 * MI, 148 * MI, 64 * MI, None, 222),  # 1.5x peak
        (24 * MI, 0, 64 * MI, 256 * MI, 256),  # the limit a window commit replaced
        (700 * MI, 900 * MI, 64 * MI, None, 1024),  # capped at the ceiling
        (24 * MI, 37748737 / 1.5, 0, None, 48),  # rounds up to whole Mi
    ],
)
def test_oom_new_limit(current, peak, req, prev, expected_mi):
    assert (
        oom_new_limit(current=current, peak=peak, request=req, prev_good=prev, ceiling=CEIL)
        == expected_mi * MI
    )


def test_oom_new_limit_refuses_when_already_at_ceiling():
    with pytest.raises(FixError, match="ceiling"):
        oom_new_limit(current=CEIL, peak=0, request=0, prev_good=None, ceiling=CEIL)


def test_find_doc_picks_kind_and_name(manifest_repo):
    repo, _ = manifest_repo
    dep = find_doc(repo, "Deployment", "cartservice")
    svc = find_doc(repo, "Service", "cartservice")
    assert dep.path == svc.path == "platform/manifests/boutique/cartservice.yaml"
    assert dep.obj["kind"] == "Deployment" and svc.obj["kind"] == "Service"
    assert dep.start != svc.start
    assert find_doc(repo, "Deployment", "nope") is None


def test_set_memory_limit_edits_only_that_line_and_patch_applies(manifest_repo):
    repo, commit = manifest_repo
    commit("tune", {"cartservice.yaml": cut_cart_limit})
    doc = find_doc(repo, "Deployment", "cartservice")

    new_text = set_memory_limit(doc, "server", "64Mi")
    diff = unified_diff(doc.path, doc.file_text, new_text)

    changed = [ln for ln in diff.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
    assert changed == ["-            memory: 24Mi", "+            memory: 64Mi"]
    assert parse_patch(diff).paths == ("platform/manifests/boutique/cartservice.yaml",)
    (repo / "fix.patch").write_text(diff)
    subprocess.run(["git", "-C", str(repo), "apply", "--check", "fix.patch"], check=True)
    # Everything else in every document is unchanged.
    before = list(yaml.safe_load_all(doc.file_text))
    after = list(yaml.safe_load_all(new_text))
    c = after[2]["spec"]["template"]["spec"]["containers"][0]
    assert c["resources"]["limits"]["memory"] == "64Mi"
    c["resources"]["limits"]["memory"] = "24Mi"
    assert before == after


def test_set_memory_limit_matches_golden(manifest_repo):
    from pathlib import Path

    repo, commit = manifest_repo
    commit("tune", {"cartservice.yaml": cut_cart_limit})
    doc = find_doc(repo, "Deployment", "cartservice")
    diff = unified_diff(doc.path, doc.file_text, set_memory_limit(doc, "server", "64Mi"))
    golden = Path(__file__).parent / "fixtures" / "golden" / "oom-cart.patch"
    assert diff == golden.read_text()


def test_set_memory_limit_refuses_unknown_container_or_missing_limit(manifest_repo):
    repo, commit = manifest_repo
    doc = find_doc(repo, "Deployment", "cartservice")
    with pytest.raises(FixError, match="container"):
        set_memory_limit(doc, "sidecar", "64Mi")
    commit(
        "drop limit",
        {
            "cartservice.yaml": lambda t: t.replace(
                "          limits:\n            cpu: 500m\n            memory: 256Mi\n",
                "          limits:\n            cpu: 500m\n",
                1,
            )
        },
    )
    doc = find_doc(repo, "Deployment", "cartservice")
    with pytest.raises(FixError, match="limits.memory"):
        set_memory_limit(doc, "server", "64Mi")


def test_find_doc_at_older_revision(manifest_repo):
    repo, commit = manifest_repo
    base = git(repo, "rev-parse", "HEAD")
    commit("tune", {"cartservice.yaml": cut_cart_limit})
    old = find_doc(repo, "Deployment", "cartservice", rev=base)
    c = old.obj["spec"]["template"]["spec"]["containers"][0]
    assert c["resources"]["limits"]["memory"] == "256Mi"

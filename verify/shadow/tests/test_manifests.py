"""Reading platform/manifests at a Git rev, applying a patch in isolation, parsing objects."""

from __future__ import annotations

import subprocess

import pytest

from verify.shadow.manifests import (
    ObjKey,
    apply_patch,
    parse_objects,
    read_tree,
    safe_load_all,
)
from verify.shadow.patchfile import PatchRejected

CART = "platform/manifests/boutique/cartservice.yaml"


def test_read_tree_returns_committed_yaml_under_manifests(git_repo):
    files = read_tree(git_repo)
    assert CART in files
    assert "platform/manifests/rbac/read.yaml" in files
    assert all(p.startswith("platform/manifests/") for p in files)


def test_read_tree_uses_the_commit_not_the_working_tree(git_repo):
    (git_repo / CART).write_text("kind: Uncommitted\n", encoding="utf-8")
    assert "kind: Uncommitted" not in read_tree(git_repo)[CART]


def test_read_tree_skips_symlinks(git_repo):
    link = git_repo / "platform/manifests/boutique/link.yaml"
    link.symlink_to("/etc/hosts")
    subprocess.run(["git", "-C", str(git_repo), "add", "-A"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(git_repo),
            "-c",
            "user.name=f",
            "-c",
            "user.email=f@x.invalid",
            "commit",
            "-qm",
            "link",
        ],
        check=True,
    )
    assert "platform/manifests/boutique/link.yaml" not in read_tree(git_repo)


def test_read_tree_unknown_rev_is_a_clear_error(git_repo):
    with pytest.raises(PatchRejected, match="rev"):
        read_tree(git_repo, "no-such-rev")


def test_apply_patch_changes_only_a_copy(git_repo, diff_of):
    files = read_tree(git_repo)
    diff = diff_of({CART: ("memory: 128Mi", "memory: 256Mi")})
    patched = apply_patch(files, diff)
    assert "memory: 256Mi" in patched[CART]
    assert "memory: 256Mi" not in files[CART]
    assert patched.keys() == files.keys()


def test_apply_patch_that_does_not_apply_names_the_file(git_repo):
    files = read_tree(git_repo)
    stale = (
        f"--- a/{CART}\n+++ b/{CART}\n@@ -1,1 +1,1 @@\n"
        "-this line is not in the file\n+replacement\n"
    )
    with pytest.raises(PatchRejected, match="does not apply"):
        apply_patch(files, stale)


def test_apply_patch_validates_paths_first(git_repo):
    files = read_tree(git_repo)
    with pytest.raises(PatchRejected, match="escapes"):
        apply_patch(files, "--- a/../x.yaml\n+++ b/../x.yaml\n@@ -1 +1 @@\n-a\n+b\n")


def test_parse_objects_defaults_namespace_and_skips_kustomizations(git_repo):
    objects = parse_objects(read_tree(git_repo))
    assert ObjKey("Deployment", "boutique", "cartservice") in objects
    assert ObjKey("ConfigMap", "boutique", "cartservice-config") in objects
    assert ObjKey("ClusterRole", "", "verdict-reader") in objects
    assert not any(k.kind == "Kustomization" for k in objects)


def test_parse_objects_rejects_duplicate_objects():
    doc = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: a\n"
    with pytest.raises(PatchRejected, match="twice"):
        parse_objects({"platform/manifests/a.yaml": doc, "platform/manifests/b.yaml": doc})


def test_parse_objects_rejects_a_document_without_a_name():
    with pytest.raises(PatchRejected, match="name"):
        parse_objects({"platform/manifests/a.yaml": "apiVersion: v1\nkind: ConfigMap\n"})


def test_safe_load_all_rejects_aliases():
    text = "a: &x [1, 2]\nb: *x\n"
    with pytest.raises(PatchRejected, match="alias"):
        safe_load_all(text, "platform/manifests/a.yaml")


def test_safe_load_all_rejects_python_tags():
    with pytest.raises(PatchRejected, match="YAML"):
        safe_load_all("!!python/object/apply:os.system ['true']\n", "platform/manifests/a.yaml")


def test_safe_load_all_rejects_duplicate_keys():
    # Other YAML parsers may keep the first value; we must not check one and apply another.
    with pytest.raises(PatchRejected, match="duplicate"):
        safe_load_all("a: 1\na: 2\n", "platform/manifests/a.yaml")

"""Patch validation: the agent's diff is untrusted and is checked before anything applies it."""

from __future__ import annotations

import pytest

from verify.shadow.patchfile import MAX_PATCH_BYTES, PatchRejected, parse_patch

CART = "platform/manifests/boutique/cartservice.yaml"


def _diff(path_a: str, path_b: str | None = None, header: str = "") -> str:
    path_b = path_b or path_a
    return (
        f"diff --git a/{path_a} b/{path_b}\n"
        f"{header}"
        "index 1111111..2222222 100644\n"
        f"--- a/{path_a}\n"
        f"+++ b/{path_b}\n"
        "@@ -1,1 +1,1 @@\n"
        "-memory: 128Mi\n"
        "+memory: 256Mi\n"
    )


def _rejected(text: str) -> str:
    with pytest.raises(PatchRejected) as info:
        parse_patch(text)
    return info.value.reason


def test_valid_git_diff_returns_paths(diff_of):
    diff = diff_of({CART: ("memory: 128Mi", "memory: 256Mi")})
    assert parse_patch(diff).paths == (CART,)


def test_multi_file_diff_lists_every_path_once(diff_of):
    diff = diff_of(
        {
            CART: ("memory: 128Mi", "memory: 256Mi"),
            "platform/manifests/boutique/frontend.yaml": ('value: "8080"', 'value: "8081"'),
        }
    )
    assert parse_patch(diff).paths == (
        CART,
        "platform/manifests/boutique/frontend.yaml",
    )


def test_plain_unified_diff_without_git_header_is_accepted():
    text = f"--- a/{CART}\n+++ b/{CART}\n@@ -1,1 +1,1 @@\n-a\n+b\n"
    assert parse_patch(text).paths == (CART,)


def test_empty_patch_is_rejected():
    assert "empty" in _rejected("   \n")


def test_patch_without_any_file_is_rejected():
    assert "no file" in _rejected("just some words\n")


def test_oversized_patch_is_rejected():
    text = _diff(CART) + "+" + "x" * MAX_PATCH_BYTES + "\n"
    assert "too large" in _rejected(text)


@pytest.mark.parametrize(
    "path",
    [
        "platform/manifests/../../etc/passwd",
        "/etc/passwd",
        "platform/manifests/boutique/../../../x.yaml",
    ],
)
def test_path_escape_is_rejected(path):
    assert "path" in _rejected(_diff(path))


def test_path_outside_manifests_is_rejected():
    assert "platform/manifests/" in _rejected(_diff("verify/shadow/render.py"))


def test_backslash_or_nul_in_path_is_rejected():
    assert "path" in _rejected(_diff("platform/manifests/boutique\\cart.yaml"))
    assert "path" in _rejected(_diff("platform/manifests/boutique/cart\x00.yaml"))


def test_mismatched_old_and_new_paths_are_rejected():
    reason = _rejected(_diff(CART, "platform/manifests/boutique/frontend.yaml"))
    assert "rename" in reason


@pytest.mark.parametrize(
    ("header", "word"),
    [
        ("new file mode 100644\n", "creates"),
        ("deleted file mode 100644\n", "deletes"),
        ("rename from x\nrename to y\n", "rename"),
        ("copy from x\ncopy to y\n", "cop"),
        ("old mode 100644\nnew mode 100755\n", "mode"),
        ("new file mode 120000\n", "creates"),
    ],
)
def test_structural_changes_are_rejected(header, word):
    assert word in _rejected(_diff(CART, header=header))


def test_new_file_from_dev_null_is_rejected():
    text = f"--- /dev/null\n+++ b/{CART}\n@@ -0,0 +1,1 @@\n+kind: ConfigMap\n"
    assert "creates" in _rejected(text)


def test_deleted_file_to_dev_null_is_rejected():
    text = f"--- a/{CART}\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-kind: ConfigMap\n"
    assert "deletes" in _rejected(text)


def test_binary_patch_is_rejected():
    text = f"diff --git a/{CART} b/{CART}\nGIT binary patch\nliteral 0\n"
    assert "binary" in _rejected(text)


def test_non_yaml_file_is_rejected():
    assert "YAML" in _rejected(_diff("platform/manifests/boutique/run.sh"))

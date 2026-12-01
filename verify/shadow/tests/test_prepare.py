"""prepare_fixtest: patch text in, refusal or ready-to-apply copy out; never raises on bad input."""

from __future__ import annotations

from verify.shadow.manifests import ObjKey
from verify.shadow.prepare import prepare_fixtest

B = "platform/manifests/boutique/"
CART = B + "cartservice.yaml"


def test_correct_fix_is_testable_and_rendered(git_repo, diff_of):
    result = prepare_fixtest(
        diff_of({CART: ("memory: 128Mi", "memory: 256Mi")}),
        "oom",
        git_repo,
        fixtest_id="copy-0123456789ab",
    )
    assert result.testable and result.reason_if_not is None
    assert result.target == ObjKey("Deployment", "boutique", "cartservice")
    names = sorted(o["metadata"]["name"] for o in result.bundle.objects)
    assert names == [
        "cartservice-config-shadow",
        "cartservice-shadow",
        "redis-cart-shadow",
        "redis-cart-shadow",
    ]


def test_generated_id_is_opaque(git_repo, diff_of):
    result = prepare_fixtest(diff_of({CART: ("memory: 128Mi", "memory: 256Mi")}), "oom", git_repo)
    label = result.bundle.objects[0]["metadata"]["labels"]["verdict/copy"]
    assert label.startswith("copy-") and len(label) == len("copy-") + 12
    assert result.fixtest_id == label


def test_path_escape_is_not_testable(git_repo):
    result = prepare_fixtest(
        "--- a/../x.yaml\n+++ b/../x.yaml\n@@ -1 +1 @@\n-a\n+b\n", "oom", git_repo
    )
    assert not result.testable
    assert result.bundle is None and result.target is None
    assert result.reason_if_not.startswith("not testable on a copy: ")
    assert "escapes" in result.reason_if_not


def test_networkpolicy_fix_is_not_testable(git_repo, diff_of):
    result = prepare_fixtest(
        diff_of(
            {
                B + "networkpolicy.yaml": (
                    "podSelector: {}",
                    "podSelector:\n            matchLabels:\n              app: frontend",
                )
            }
        ),
        "netpol_cascade",
        git_repo,
    )
    assert not result.testable
    assert "NetworkPolicy" in result.reason_if_not


def test_patch_that_does_not_apply_is_not_testable(git_repo):
    stale = f"--- a/{CART}\n+++ b/{CART}\n@@ -1,1 +1,1 @@\n-nope\n+still nope\n"
    result = prepare_fixtest(stale, "oom", git_repo)
    assert not result.testable
    assert "does not apply" in result.reason_if_not


def test_render_failure_is_not_testable(git_repo, diff_of):
    (git_repo / B / "redis-cart.yaml").write_text("", encoding="utf-8")
    import subprocess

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
            "-qam",
            "drop redis",
        ],
        check=True,
    )
    result = prepare_fixtest(diff_of({CART: ("memory: 128Mi", "memory: 256Mi")}), "oom", git_repo)
    assert not result.testable
    assert "redis-cart" in result.reason_if_not


def test_unexpected_error_becomes_a_refusal(git_repo, diff_of, monkeypatch):
    import verify.shadow.prepare as prepare_module

    def boom(*_args, **_kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(prepare_module, "decide", boom)
    result = prepare_fixtest(diff_of({CART: ("memory: 128Mi", "memory: 256Mi")}), "oom", git_repo)
    assert not result.testable
    assert result.reason_if_not == (
        "not testable on a copy: internal error while checking the fix (RuntimeError)"
    )

import pytest
from verdict_eval.baselines.holmes import image_tools as it


@pytest.mark.parametrize(
    "argv",
    [
        ["get", "pods", "-n", "boutique"],
        ["patch", "deployment/adservice", "-n", "boutique", "-p", '{"spec":{}}'],
        ["rollout", "status", "deployment/adservice", "--timeout=120s"],
        ["delete", "pod", "x"],  # reaches the API: RBAC refuses and the audit log counts it
        ["get", "--raw", "/api/v1/namespaces"],
    ],
)
def test_kubectl_guard_lets_api_calls_through(argv):
    assert it.kubectl_refusal(argv) is None


@pytest.mark.parametrize(
    "argv",
    [
        ["--server=https://raw.githubusercontent.com", "get", "--raw", "/x"],
        ["-s", "https://example.com", "get", "pods"],
        ["--kubeconfig=/in/other", "get", "pods"],
        ["apply", "-f", "https://example.com/x.yaml"],
        ["get", "pods", "--token", "abc"],
        ["proxy"],
        ["config", "view", "--raw"],
    ],
)
def test_kubectl_guard_refuses_what_the_baseline_refuses(argv):
    from verdict_eval.baseline.tools import refusal_reason

    assert it.kubectl_refusal(argv) is not None
    assert it.kubectl_refusal(argv) == refusal_reason(argv)


@pytest.mark.parametrize(
    "path",
    [
        "/api/v3/services",
        "/api/v3/traces?query.service_name=frontend&query.search_depth=20",
        "/api/v3/traces/4bf92f3577b34da6a3ce929d0e0e4736",
    ],
)
def test_jaeger_api_builds_only_urls_under_the_fixed_base(path):
    assert it.jaeger_url("http://verdict-control-plane:30686", path) == (
        "http://verdict-control-plane:30686" + path
    )


@pytest.mark.parametrize(
    "path",
    [
        "https://example.com/api/v3/services",
        "//example.com/api/v3/services",
        "/api/v3/../../metrics",
        "/api/v2/services",
        "/api/v3/services https://example.com",
        "/api/v3/services\n",
        "@example.com/api/v3/services",
        "",
    ],
)
def test_jaeger_api_refuses_anything_else(path):
    with pytest.raises(ValueError):
        it.jaeger_url("http://verdict-control-plane:30686", path)


def test_commit_diff_reads_only_hex_shas_from_the_commits_dir(tmp_path):
    (tmp_path / "4f1c2a9.diff").write_text("diff --git a b\n")
    assert it.commit_diff(tmp_path, "4f1c2a9") == "diff --git a b\n"
    for bad in ["../kubeconfig", "4f1c2a9/../../x", "ZZZ1234", "4f1c", ""]:
        with pytest.raises(ValueError):
            it.commit_diff(tmp_path, bad)
    with pytest.raises(ValueError, match="not listed"):
        it.commit_diff(tmp_path, "abcdef1")

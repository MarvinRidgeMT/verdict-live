"""Cluster slots: one knob (VERDICT_CLUSTER + VERDICT_PORT_OFFSET) maps to context, lock and
ports. Defaults must stay byte-identical to the single-cluster setup."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from verdict_common import cluster as c

REPO = Path(__file__).resolve().parents[2]
SLOT_KEYS = (
    "VERDICT_CLUSTER",
    "VERDICT_PORT_OFFSET",
    "VERDICT_CLUSTER_LOCK",
    "KUBECONFIG",
    "INCIDENT_WEBHOOK_PORT",
)
DEFAULT_PORTS = {
    "frontend": 8080,
    "prometheus": 9090,
    "alertmanager": 9093,
    "jaeger": 16686,
    "otlp_grpc": 4317,
    "otlp_http": 4318,
    "incident": 9095,
    "approval": 8787,
}


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    # setenv first so monkeypatch records each key's original state and restores it, even
    # when load_slot_env() writes os.environ directly during the test.
    for key in SLOT_KEYS:
        monkeypatch.setenv(key, "x")
        monkeypatch.delenv(key)
    return monkeypatch


# --- defaults --------------------------------------------------------------------------


def test_defaults_are_the_single_cluster_values(clean_env: pytest.MonkeyPatch) -> None:
    assert c.cluster_name() == "verdict"
    assert c.kube_context() == "kind-verdict"
    assert c.port_offset() == 0
    assert c.lock_path() == "/tmp/verdict-cluster.lock"
    assert {name: c.host_port(name) for name in DEFAULT_PORTS} == DEFAULT_PORTS
    assert c.EXPECTED_CONTEXT == "kind-verdict"
    assert c.DEFAULT_LOCK_PATH == "/tmp/verdict-cluster.lock"


def test_every_known_port_has_a_default() -> None:
    assert dict(c.BASE_HOST_PORTS) == DEFAULT_PORTS


# --- slots -----------------------------------------------------------------------------


def test_slot_two_maps_context_lock_and_every_port(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("VERDICT_CLUSTER", "verdict-2")
    clean_env.setenv("VERDICT_PORT_OFFSET", "100")
    assert c.kube_context() == "kind-verdict-2"
    assert c.lock_path() == "/tmp/verdict-cluster-verdict-2.lock"
    assert {n: c.host_port(n) for n in DEFAULT_PORTS} == {
        n: p + 100 for n, p in DEFAULT_PORTS.items()
    }


def test_explicit_lock_path_still_wins(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clean_env.setenv("VERDICT_CLUSTER", "verdict-3")
    clean_env.setenv("VERDICT_CLUSTER_LOCK", str(tmp_path / "x.lock"))
    assert c.lock_path() == str(tmp_path / "x.lock")


def test_slot_offsets() -> None:
    assert [c.slot_offset(n) for n in (1, 2, 3, 4)] == [0, 100, 200, 300]
    assert [c.slot_cluster_name(n) for n in (1, 2, 3)] == ["verdict", "verdict-2", "verdict-3"]
    with pytest.raises(ValueError):
        c.slot_offset(0)
    with pytest.raises(ValueError):
        c.slot_cluster_name(10)


@pytest.mark.parametrize("name", ["other", "verdict-x", "verdictfoo", "verdict-10", "verdict-"])
def test_bad_cluster_names_are_refused(clean_env: pytest.MonkeyPatch, name: str) -> None:
    clean_env.setenv("VERDICT_CLUSTER", name)
    with pytest.raises(ValueError):
        c.kube_context()


@pytest.mark.parametrize("offset", ["-100", "abc", "1000", "1.5"])
def test_bad_offsets_are_refused(clean_env: pytest.MonkeyPatch, offset: str) -> None:
    clean_env.setenv("VERDICT_PORT_OFFSET", offset)
    with pytest.raises(ValueError):
        c.port_offset()


def test_unknown_port_name_is_an_error() -> None:
    with pytest.raises(KeyError):
        c.host_port("nope")


def test_slot_url_is_identity_by_default(clean_env: pytest.MonkeyPatch) -> None:
    for url in ("http://127.0.0.1:9090", "http://localhost:9095/incidents", "http://x:9090"):
        assert c.slot_url(url) == url


def test_slot_url_shifts_loopback_base_ports(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("VERDICT_PORT_OFFSET", "200")
    assert c.slot_url("http://127.0.0.1:9090") == "http://127.0.0.1:9290"
    assert (
        c.slot_url("http://localhost:9095/incidents?x=1") == "http://localhost:9295/incidents?x=1"
    )
    assert c.slot_url("http://example.com:9090/") == "http://example.com:9090/"  # not loopback
    assert c.slot_url("http://127.0.0.1:5000/") == "http://127.0.0.1:5000/"  # not a base port
    assert c.slot_url("http://127.0.0.1/") == "http://127.0.0.1/"


# --- context allowlist -----------------------------------------------------------------


@pytest.mark.parametrize("ctx", ["kind-verdict", "kind-verdict-2", "kind-verdict-9"])
def test_allowlist_accepts(ctx: str) -> None:
    assert c.context_allowed(ctx)


@pytest.mark.parametrize(
    "ctx",
    [
        "kind-other",
        "kind-verdict-x",
        "kind-verdictfoo",
        "kind-verdict-10",
        "verdict",
        "",
        "kind-verdict-2 ",
    ],
)
def test_allowlist_rejects(ctx: str) -> None:
    assert not c.context_allowed(ctx)


# --- .env.cluster ----------------------------------------------------------------------


def test_slot_env_file_fills_only_unset_keys(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env.cluster").write_text(
        "# slot 2\nVERDICT_CLUSTER=verdict-2\nVERDICT_PORT_OFFSET=100\n"
        "KUBECONFIG=/kube/kind-verdict-2.yaml\nEVIL=1\n"
    )
    clean_env.setenv("KUBECONFIG", "/pinned.yaml")
    clean_env.delenv("EVIL", raising=False)
    loaded = c.load_slot_env(tmp_path)
    assert os.environ["VERDICT_CLUSTER"] == "verdict-2"
    assert os.environ["VERDICT_PORT_OFFSET"] == "100"
    assert os.environ["KUBECONFIG"] == "/pinned.yaml"  # a pinned kubeconfig is never replaced
    assert "EVIL" not in os.environ
    assert loaded == {"VERDICT_CLUSTER": "verdict-2", "VERDICT_PORT_OFFSET": "100"}


def test_no_slot_env_file_changes_nothing(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert c.load_slot_env(tmp_path) == {}
    assert "VERDICT_CLUSTER" not in os.environ


# --- shell side agrees with Python -----------------------------------------------------

SHELL_KEYS = {
    "frontend": "VERDICT_PORT_FRONTEND",
    "prometheus": "VERDICT_PORT_PROMETHEUS",
    "alertmanager": "VERDICT_PORT_ALERTMANAGER",
    "jaeger": "VERDICT_PORT_JAEGER",
    "otlp_grpc": "VERDICT_PORT_OTLP_GRPC",
    "otlp_http": "VERDICT_PORT_OTLP_HTTP",
    "incident": "INCIDENT_WEBHOOK_PORT",
    "approval": "VERDICT_PORT_APPROVAL",
}


def _shell_env(env: dict[str, str], cwd: Path = REPO) -> dict[str, str]:
    script = (
        f'source "{REPO}/scripts/cluster-env" && '
        'echo "VERDICT_CLUSTER=$VERDICT_CLUSTER"; '
        'echo "VERDICT_KUBE_CONTEXT=$VERDICT_KUBE_CONTEXT"; '
        'echo "VERDICT_CLUSTER_LOCK=$VERDICT_CLUSTER_LOCK"; '
        + "".join(f'echo "{k}=${k}"; ' for k in SHELL_KEYS.values())
    )
    base = {k: v for k, v in os.environ.items() if k not in SLOT_KEYS}
    out = subprocess.run(
        ["bash", "-c", script],
        env={**base, **env},
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines())


@pytest.mark.parametrize(
    ("cluster", "offset"), [(None, None), ("verdict-2", "100"), ("verdict-3", "200")]
)
def test_shell_mapping_matches_python(
    clean_env: pytest.MonkeyPatch, cluster: str | None, offset: str | None
) -> None:
    env = {}
    if cluster:
        env = {"VERDICT_CLUSTER": cluster, "VERDICT_PORT_OFFSET": offset}
        clean_env.setenv("VERDICT_CLUSTER", cluster)
        clean_env.setenv("VERDICT_PORT_OFFSET", offset)
    shell = _shell_env(env)
    assert shell["VERDICT_CLUSTER"] == c.cluster_name()
    assert shell["VERDICT_KUBE_CONTEXT"] == c.kube_context()
    assert shell["VERDICT_CLUSTER_LOCK"] == c.lock_path()
    for name, key in SHELL_KEYS.items():
        assert shell[key] == str(c.host_port(name)), key


def test_shell_refuses_bad_cluster_name() -> None:
    base = {k: v for k, v in os.environ.items() if k not in SLOT_KEYS}
    result = subprocess.run(
        ["bash", "-c", f'source "{REPO}/scripts/cluster-env"'],
        env={**base, "VERDICT_CLUSTER": "verdictfoo"},
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "verdictfoo" in result.stderr


def test_shell_reads_slot_env_file(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "cluster-env").write_text(
        (REPO / "scripts" / "cluster-env").read_text()
    )
    (tmp_path / ".env.cluster").write_text(
        "VERDICT_CLUSTER=verdict-3\nVERDICT_PORT_OFFSET=200\nKUBECONFIG=/k/kind-verdict-3.yaml\n"
    )
    base = {k: v for k, v in os.environ.items() if k not in SLOT_KEYS}
    out = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{tmp_path}/scripts/cluster-env"; '
            "echo $VERDICT_KUBE_CONTEXT $KUBECONFIG $INCIDENT_WEBHOOK_PORT",
        ],
        env=base,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert out == ["kind-verdict-3", "/k/kind-verdict-3.yaml", "9295"]


def test_context_check_script_uses_slot_context(tmp_path: Path) -> None:
    """With a fake kubectl reporting kind-verdict-2, the check passes only for slot 2."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text("#!/bin/sh\necho kind-verdict-2\n")
    kubectl.chmod(0o755)
    base = {k: v for k, v in os.environ.items() if k not in SLOT_KEYS}
    base["PATH"] = f"{bin_dir}:{base['PATH']}"
    check = REPO / "scripts" / "cluster-context-check"
    default = subprocess.run([str(check)], env=base, capture_output=True, text=True)
    slot = subprocess.run(
        [str(check)], env={**base, "VERDICT_CLUSTER": "verdict-2"}, capture_output=True, text=True
    )
    assert default.returncode == 2
    assert "expected 'kind-verdict'" in default.stderr
    assert slot.returncode == 0, slot.stderr


def test_empty_values_count_as_unset_like_the_shell(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("VERDICT_CLUSTER", "")
    clean_env.setenv("VERDICT_PORT_OFFSET", "")
    assert c.kube_context() == "kind-verdict"
    assert c.host_port("prometheus") == 9090
    shell = _shell_env({"VERDICT_CLUSTER": "", "VERDICT_PORT_OFFSET": ""})
    assert shell["VERDICT_KUBE_CONTEXT"] == "kind-verdict"
    assert shell["VERDICT_PORT_PROMETHEUS"] == "9090"


def test_empty_env_value_is_filled_from_slot_file(
    clean_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env.cluster").write_text("VERDICT_CLUSTER=verdict-2\n")
    clean_env.setenv("VERDICT_CLUSTER", "")
    c.load_slot_env(tmp_path)
    assert os.environ["VERDICT_CLUSTER"] == "verdict-2"


@pytest.mark.parametrize(
    ("cluster", "offset", "expected"), [(None, None, 9999), ("verdict-2", "100", 9195)]
)
def test_incident_port_override_only_in_default_slot(
    clean_env: pytest.MonkeyPatch, cluster: str | None, offset: str | None, expected: int
) -> None:
    env = {"INCIDENT_WEBHOOK_PORT": "9999"}
    clean_env.setenv("INCIDENT_WEBHOOK_PORT", "9999")
    if cluster:
        env |= {"VERDICT_CLUSTER": cluster, "VERDICT_PORT_OFFSET": offset}
        clean_env.setenv("VERDICT_CLUSTER", cluster)
        clean_env.setenv("VERDICT_PORT_OFFSET", offset)
    assert c.host_port("incident") == expected
    assert _shell_env(env)["INCIDENT_WEBHOOK_PORT"] == str(expected)


def _require_kc(tmp_path: Path, kubeconfig: str | None) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if k not in SLOT_KEYS}
    env = {
        **base,
        "VERDICT_CLUSTER": "verdict-2",
        "VERDICT_PORT_OFFSET": "100",
        "HOME": str(tmp_path),
    }
    if kubeconfig is not None:
        env["KUBECONFIG"] = kubeconfig
    return subprocess.run(
        ["bash", "-c", f'source "{REPO}/scripts/lib.sh"; require_slot_kubeconfig'],
        env=env,
        capture_output=True,
        text=True,
    )


def test_slot_kubeconfig_guard(tmp_path: Path) -> None:
    kube = tmp_path / ".kube"
    kube.mkdir()
    (kube / "config").write_text("")
    (kube / "kind-verdict-2.yaml").symlink_to(kube / "config")
    assert _require_kc(tmp_path, None).returncode != 0
    assert _require_kc(tmp_path, str(kube / "config")).returncode != 0
    assert _require_kc(tmp_path, str(kube / "kind-verdict-3.yaml")).returncode != 0  # other slot
    assert _require_kc(tmp_path, str(kube / "kind-verdict-2.yaml")).returncode != 0  # symlink
    (kube / "kind-verdict-2.yaml").unlink()
    ok = _require_kc(tmp_path, str(kube / "kind-verdict-2.yaml"))
    assert ok.returncode == 0, ok.stderr

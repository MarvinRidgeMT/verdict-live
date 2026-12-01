"""make doctor: version parsing, memory, ports, keys, missing tools."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from verdict_demo import config, doctor, envfile, sh

GIB = 1024**3


@pytest.mark.parametrize(
    ("tool_name", "output", "expected"),
    [
        ("kind", "kind v0.27.0 go1.23.4 darwin/arm64", (0, 27, 0)),
        ("kubectl", '{"clientVersion": {"gitVersion": "v1.36.1", "major": "1"}}', (1, 36, 1)),
        ("uv", "uv 0.13.0 (4ecd0eff2 2026-10-09 aarch64-apple-darwin)", (0, 13, 0)),
        ("git", "git version 2.50.1 (Apple Git-155)", (2, 50, 1)),
        ("helm", "v3.16.2+g13654a5", (3, 16, 2)),
        ("docker", "29.7.2", (29, 7, 2)),
    ],
)
def test_parse_version_from_real_outputs(tool_name, output, expected):
    tool = next(t for t in doctor.TOOLS if t.name == tool_name)
    assert doctor.parse_version(output, tool.version_re) == expected


def _tool(name: str) -> doctor.Tool:
    return next(t for t in doctor.TOOLS if t.name == name)


def test_missing_tool_fails_with_install_command(monkeypatch):
    monkeypatch.setattr(doctor.sh, "run", lambda *a, **k: sh.Result(sh.NOT_FOUND, "", ""))
    monkeypatch.setattr(doctor, "os_key", lambda: "darwin")
    check = doctor.check_tool(_tool("kind"))
    assert check.status == "fail"
    assert "brew install kind" in check.fix


def test_old_tool_version_fails(monkeypatch):
    monkeypatch.setattr(doctor.sh, "run", lambda *a, **k: sh.Result(0, "kind v0.11.1 go1.16", ""))
    check = doctor.check_tool(_tool("kind"))
    assert check.status == "fail"
    assert "older than 0.24.0" in check.detail


def test_required_memory_from_ram_md(tmp_path: Path):
    ram = tmp_path / "ram.md"
    ram.write_text("# RAM\n\nREQUIRED_DOCKER_MEM_GIB: 5.5\n")
    assert doctor.required_docker_mem_gib(ram) == (5.5, True)
    assert doctor.required_docker_mem_gib(tmp_path / "missing.md") == (
        config.FALLBACK_REQUIRED_DOCKER_MEM_GIB,
        False,
    )


def test_docker_memory_below_requirement_plus_margin_warns(tmp_path: Path):
    ram = tmp_path / "ram.md"
    ram.write_text("REQUIRED_DOCKER_MEM_GIB: 5.5\n")
    low = doctor.check_docker_memory({"MemTotal": int(6.0 * GIB)}, ram)  # needs 6.05
    high = doctor.check_docker_memory({"MemTotal": 8 * GIB}, ram)
    assert low.status == "warn"
    assert "6.0 GiB available" in low.detail
    assert "5.5 measured in docs/platform/ram.md + 10%" in low.detail
    assert low.fix
    assert high.status == "ok"


def test_docker_memory_skipped_without_docker(tmp_path: Path):
    assert doctor.check_docker_memory(None, tmp_path / "ram.md").status == "skip"


def test_demo_ports_read_kind_yaml_and_always_include_webhook(tmp_path: Path):
    kind = tmp_path / "kind.yaml"
    kind.write_text("extraPortMappings:\n  - containerPort: 30080\n    hostPort: 8081\n")
    assert doctor.demo_ports(kind) == [8081, config.WEBHOOK_PORT]
    assert doctor.demo_ports(tmp_path / "none.yaml") == sorted(
        {*config.DEFAULT_HOST_PORTS, config.WEBHOOK_PORT}
    )


@pytest.fixture
def busy_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("0.0.0.0", 0))
    sock.listen(1)
    yield sock.getsockname()[1]
    sock.close()


def test_busy_port_fails_with_how_to_find_it(busy_port, monkeypatch):
    monkeypatch.setattr(doctor, "os_key", lambda: "darwin")
    check = doctor.check_ports([busy_port], ours=set())
    assert check.status == "fail"
    assert f"lsof -nP -iTCP:{busy_port}" in check.fix


def test_port_held_by_our_own_cluster_is_fine(busy_port):
    check = doctor.check_ports([busy_port], ours={busy_port})
    assert check.status == "ok"


def test_missing_sie_key_warns_and_lists_skipped_scenarios():
    checks, available = doctor.check_requirements(
        {config.SIE_KEY: ""}, claude=(doctor.Check(config.CLAUDE, "ok", "logged in"), True)
    )
    by_name = {c.name: c for c in checks}
    assert config.SIE_KEY not in available
    sie = by_name[config.SIE_KEY]
    assert sie.status == "warn"
    for scenario in doctor.scenarios_needing(config.SIE_KEY):
        assert scenario in sie.detail
    assert "Everything else still runs" in sie.detail


def test_sie_key_value_never_printed():
    checks, available = doctor.check_requirements(
        {config.SIE_KEY: "sie-test-value"}, claude=(doctor.Check(config.CLAUDE, "ok", ""), True)
    )
    assert config.SIE_KEY in available
    assert all("sie-test-value" not in c.detail for c in checks)


def _auth_status(monkeypatch, code: int, payload: dict | str | None):
    out = payload if isinstance(payload, str) else json.dumps(payload) if payload else ""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((tuple(cmd), kwargs.get("env")))
        return sh.Result(code, out, "")

    monkeypatch.setattr(doctor.sh, "run", fake_run)
    return calls


def test_claude_logged_in_with_max_plan_is_ok(monkeypatch):
    calls = _auth_status(
        monkeypatch, 0, {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"}
    )
    env = {"PATH": "/usr/bin"}
    check, available = doctor.check_claude(env)
    assert available
    assert check.status == "ok"
    assert "claude.ai" in check.detail and "max" in check.detail
    assert calls == [(("claude", "auth", "status", "--json"), env)]


def test_claude_setup_token_counts_as_subscription(monkeypatch):
    _auth_status(monkeypatch, 0, {"loggedIn": True, "authMethod": "oauth_token"})
    check, available = doctor.check_claude({})
    assert available and check.status == "ok"


def test_claude_missing_warns_with_install_command(monkeypatch):
    monkeypatch.setattr(doctor.sh, "run", lambda *a, **k: sh.Result(sh.NOT_FOUND, "", ""))
    monkeypatch.setattr(doctor, "os_key", lambda: "darwin")
    check, available = doctor.check_claude({})
    assert not available
    assert check.status == "warn"
    assert "not installed" in check.detail
    assert "curl -fsSL https://claude.ai/install.sh | bash" in check.fix
    for scenario in doctor.scenarios_needing(config.CLAUDE):
        assert scenario in check.detail


def test_claude_not_logged_in_warns_with_login_command(monkeypatch):
    _auth_status(monkeypatch, 1, {"loggedIn": False, "authMethod": "none"})
    check, available = doctor.check_claude({})
    assert not available
    assert check.status == "warn"
    assert "not logged in" in check.detail
    assert "claude auth login --claudeai" in check.fix


def test_anthropic_api_key_in_env_warns_it_overrides_max_login(monkeypatch):
    # In `claude -p` mode a set ANTHROPIC_API_KEY always wins over the subscription login.
    _auth_status(monkeypatch, 0, {"loggedIn": True, "authMethod": "api_key"})
    check, available = doctor.check_claude({"ANTHROPIC_API_KEY": "sk-ant-test-value"})
    assert available
    assert check.status == "warn"
    assert "ANTHROPIC_API_KEY" in check.detail
    assert "unset ANTHROPIC_API_KEY" in check.fix
    assert "sk-ant-test-value" not in check.detail + check.fix


def test_console_api_key_login_warns_to_switch_to_max(monkeypatch):
    _auth_status(monkeypatch, 0, {"loggedIn": True, "authMethod": "api_key"})
    check, available = doctor.check_claude({})
    assert available
    assert check.status == "warn"
    assert "not the Max plan" in check.detail
    assert "claude auth login --claudeai" in check.fix


def test_unreadable_auth_status_warns_to_update(monkeypatch):
    _auth_status(monkeypatch, 1, "error: unknown command 'auth'")
    check, available = doctor.check_claude({})
    assert not available
    assert check.status == "warn"
    assert "claude update" in check.fix


def test_env_file_counts_but_real_env_wins(tmp_path: Path):
    env_path = tmp_path / ".env"
    env_path.write_text('# keys\nexport SIE_API_KEY="from-file"\nANTHROPIC_API_KEY=file\n')
    merged = envfile.merged_env({"ANTHROPIC_API_KEY": "real"}, env_path)
    assert merged["SIE_API_KEY"] == "from-file"
    assert merged["ANTHROPIC_API_KEY"] == "real"
    assert envfile.key_present(merged, "SIE_API_KEY")
    assert not envfile.key_present({"X": "  "}, "X")


def test_report_fails_only_on_fail():
    warn_only = doctor.Report((doctor.Check("a", "ok"), doctor.Check("b", "warn")), frozenset())
    failing = doctor.Report((doctor.Check("a", "fail"),), frozenset())
    assert not warn_only.failed and warn_only.warned
    assert failing.failed


@pytest.mark.parametrize(
    ("host", "family"), [("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)]
)
def test_port_held_on_loopback_only_is_busy(host, family):
    # On macOS, binding 0.0.0.0 succeeds even when a loopback-only listener exists.
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.bind((host, 0))
    except OSError:
        pytest.skip(f"{host} not available on this machine")
    sock.listen(1)
    try:
        assert doctor.port_is_free(sock.getsockname()[1]) is False
    finally:
        sock.close()


def test_free_port_is_free():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    assert doctor.port_is_free(port) is True


def test_unreadable_version_with_failing_command_blocks(monkeypatch):
    monkeypatch.setattr(doctor.sh, "run", lambda *a, **k: sh.Result(1, "", "dyld: library missing"))
    check = doctor.check_tool(_tool("helm"))
    assert check.status == "fail"
    assert "exited with code 1" in check.detail


def test_version_still_read_when_command_exits_nonzero(monkeypatch):
    # `docker version` prints the client version but exits 1 when the daemon is down;
    # the daemon is reported by its own check, so the tool itself is fine.
    monkeypatch.setattr(doctor.sh, "run", lambda *a, **k: sh.Result(1, "29.7.2", "daemon down"))
    assert doctor.check_tool(_tool("docker")).status == "ok"

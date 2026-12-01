"""integration.config: component command templates and real/mock/override selection."""

import sys

import pytest

from integration.config import (
    ComponentUnavailable,
    load_config,
    module_available,
    render,
    resolve_mode,
)


@pytest.fixture
def cfg() -> dict:
    return load_config()


def test_env_override_replaces_the_template_outright(cfg: dict) -> None:
    mode, argv = resolve_mode(cfg, "agent", "mock", env={"VERDICT_AGENT_CMD": "echo hi {run_dir}"})
    assert mode == "override"
    assert argv == ["echo", "hi", "{run_dir}"]


def test_evidence_override_uses_its_own_env_var(cfg: dict) -> None:
    env = {"VERDICT_EVIDENCE_CMD": "./sie run {incident}"}
    assert resolve_mode(cfg, "evidence", "real", env=env) == (
        "override",
        ["./sie", "run", "{incident}"],
    )


def test_auto_falls_back_to_mock_when_real_module_is_absent(cfg: dict) -> None:
    cfg["components"]["agent"]["real"]["module"] = "no_such_module_p11"
    mode, argv = resolve_mode(cfg, "agent", "auto", env={})
    assert mode == "mock"
    assert "integration.mocks.agent" in argv


def test_auto_picks_real_when_module_is_importable(cfg: dict) -> None:
    cfg["components"]["agent"]["real"]["module"] = "json.tool"
    mode, _ = resolve_mode(cfg, "agent", "auto", env={})
    assert mode == "real"


def test_requesting_real_when_absent_names_owner_and_expected_command(cfg: dict) -> None:
    cfg["components"]["agent"]["real"]["module"] = "no_such_module_p11"
    with pytest.raises(ComponentUnavailable) as exc:
        resolve_mode(cfg, "agent", "real", env={})
    message = str(exc.value)
    assert "Sid" in message
    assert "no_such_module_p11" in message
    assert "--approval-policy" in message  # the expected command is spelled out
    assert "VERDICT_AGENT_CMD" in message


def test_unknown_mode_is_rejected(cfg: dict) -> None:
    with pytest.raises(ValueError, match="real|mock|auto"):
        resolve_mode(cfg, "agent", "fake", env={})


def test_render_fills_placeholders_and_python() -> None:
    argv = render(["{python}", "-m", "x", "--run-dir", "{run_dir}"], run_dir="/tmp/r")
    assert argv == [sys.executable, "-m", "x", "--run-dir", "/tmp/r"]


def test_render_raises_naming_the_missing_placeholder() -> None:
    with pytest.raises(KeyError, match="incident"):
        render(["--incident", "{incident}"], run_dir="/tmp/r")


def test_module_available_handles_dotted_names_with_missing_parent() -> None:
    assert module_available("json.tool")
    assert not module_available("no_such_pkg_p11.evidence")


def test_every_component_names_an_owner(cfg: dict) -> None:
    for name, comp in cfg["components"].items():
        assert comp.get("owner"), f"component {name} has no owner"


def test_package_without_dunder_main_is_not_runnable() -> None:
    # An empty package (like faults/ on main before P2 merged) can't run with `python -m`.
    assert not module_available("email")


def test_render_leaves_non_placeholder_braces_alone() -> None:
    argv = render(["python", "-c", "print({'a': 1}, {})", "{out}"], out="/tmp/o")
    assert argv == ["python", "-c", "print({'a': 1}, {})", "/tmp/o"]


def test_receiver_start_listens_on_the_port_alertmanager_and_the_check_use(cfg: dict) -> None:
    # P1's scripts/webhook-url.sh points Alertmanager at :9095/alerts; P4's receiver is
    # `uvicorn incident.app:app` (no `python -m incident`).
    check = " ".join(cfg["components"]["receiver_check"]["real"]["cmd"])
    start = cfg["components"]["receiver_start"]["real"]
    assert "127.0.0.1:9095/healthz" in check
    assert start["module"] == "incident.app"
    assert render(start["cmd"])[1:5] == ["-m", "uvicorn", "incident.app:app", "--host"]
    assert "9095" in start["cmd"]

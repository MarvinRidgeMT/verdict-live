"""Load integration/config.yaml and turn component templates into argv lists.

cfg = load_config()
mode, template = resolve_mode(cfg, "agent", "auto")      # "real" | "mock" | "override"
argv = render(template, incident=..., run_dir=..., ...)
"""

from __future__ import annotations

import importlib.util
import os
import re
import shlex
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path(__file__).with_name("config.yaml")
MODES = ("auto", "real", "mock")


class ComponentUnavailable(RuntimeError):
    """A component was requested that is not installed on this branch."""


def load_config(path: Path | None = None) -> dict[str, Any]:
    return slot_ports(yaml.safe_load((path or CONFIG_PATH).read_text(encoding="utf-8")))


def slot_ports(cfg: dict[str, Any]) -> dict[str, Any]:
    """Move the incident receiver's port and loopback URLs into this checkout's cluster slot.

    config.yaml names the default slot (receiver :9095); in an extra slot (VERDICT_PORT_OFFSET,
    docs/platform/multi-cluster.md) every one of them moves by the offset. Returns a new dict;
    unchanged in the default slot.
    """
    from verdict_common.cluster import BASE_HOST_PORTS, host_port, slot_url

    base_incident = str(dict(BASE_HOST_PORTS)["incident"])
    incident = str(host_port("incident"))

    def walk(node: Any, after_port_flag: bool = False) -> Any:
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, i > 0 and node[i - 1] == "--port") for i, v in enumerate(node)]
        if isinstance(node, str):
            if after_port_flag and node == base_incident:
                return incident
            if node.startswith(("http://", "https://")):
                return slot_url(node)
        return node

    return walk(cfg)


def repo_path(cfg: Mapping[str, Any], key: str, root: Path = REPO_ROOT) -> Path:
    return root / cfg["paths"][key]


def module_available(name: str) -> bool:
    """True if `python -m name` can run: the module exists, and a package has a __main__."""
    try:
        spec = importlib.util.find_spec(name)
        if spec is None:
            return False
        if spec.submodule_search_locations is not None:  # a package needs __main__ for -m
            return importlib.util.find_spec(f"{name}.__main__") is not None
        return True
    except (ModuleNotFoundError, ValueError):
        return False


def _unavailable(component: str, comp: Mapping[str, Any]) -> ComponentUnavailable:
    real = comp["real"]
    expected = shlex.join(real["cmd"])
    options = [f"use {component.upper()}=mock"] if "mock" in comp else []
    if comp.get("override_env"):
        options.append(f"set {comp['override_env']} to the real command")
    hint = f" Or {' or '.join(options)}." if options else ""
    return ComponentUnavailable(
        f"{component}: real component not available on this branch (owner {comp['owner']}): "
        f"module '{real.get('module')}' is not importable. Expected command: {expected}.{hint}"
    )


def resolve_mode(
    cfg: Mapping[str, Any], component: str, requested: str, env: Mapping[str, str] | None = None
) -> tuple[str, list[str]]:
    """Pick the command template for `component`: env override, else real or mock."""
    if requested not in MODES:
        raise ValueError(f"{component}: mode must be one of real|mock|auto, got {requested!r}")
    comp = cfg["components"][component]
    environ = os.environ if env is None else env
    override = environ.get(comp.get("override_env") or "")
    if override:
        return "override", shlex.split(override)
    module = comp["real"].get("module")
    real_ok = module is None or module_available(module)
    if requested == "real" and not real_ok:
        raise _unavailable(component, comp)
    if requested == "mock" or (requested == "auto" and not real_ok):
        if "mock" not in comp:
            raise _unavailable(component, comp)
        return "mock", list(comp["mock"]["cmd"])
    return "real", list(comp["real"]["cmd"])


_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def render(template: list[str], **values: Any) -> list[str]:
    """Fill {placeholder} tokens in each argument; {python} defaults to this interpreter.

    Only lowercase-identifier tokens are placeholders, so literal braces in an override
    command (e.g. `python -c "print({})"`) pass through untouched.
    """
    mapping = {"python": sys.executable, **{k: str(v) for k, v in values.items()}}

    def fill(match: re.Match[str]) -> str:
        if match.group(1) not in mapping:
            raise KeyError(f"unknown placeholder {match.group(0)} in command template")
        return mapping[match.group(1)]

    return [_PLACEHOLDER.sub(fill, arg) for arg in template]

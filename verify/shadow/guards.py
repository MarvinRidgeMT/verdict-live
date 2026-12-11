"""Guards for agent-changed objects: shape, code-injection env vars, probe targets.

The copy runs the agent's change before a human has approved it, so anything that could
make the process load or run attacker-chosen code, or make the kubelet call another host,
is refused here. The env list is a denylist and so can never be complete; it covers the
loader and runtime hooks of every language in Online Boutique (Go, C#/.NET, Node.js,
Python, Java) plus the usual shell and libc ones.
"""

from __future__ import annotations

from typing import Any

INJECTION_ENV_NAMES = frozenset(
    {
        "BASH_ENV",
        "ENV",
        "GCONV_PATH",
        "GLIBC_TUNABLES",
        "PERL5OPT",
        "PERL5LIB",
        "PERL5DB",
        "PERLLIB",
        "RUBYOPT",
        "RUBYLIB",
        # Node resolves require() from NODE_PATH; PHP reads php.ini (auto_prepend_file)
        # from PHPRC or PHP_INI_SCAN_DIR; Python's webbrowser runs BROWSER (elttam, 2020).
        "NODE_PATH",
        "PHPRC",
        "PHP_INI_SCAN_DIR",
        "BROWSER",
        # git runs these as commands.
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "GIT_EXEC_PATH",
    }
)
INJECTION_ENV_PREFIXES = (
    "LD_",
    "DYLD_",
    "DOTNET_",
    "CORECLR_",
    "COR_",
    "PYTHON",
    "BASH_FUNC_",
    "JAVA_",
    "JDK_",
    "_JAVA_",
    # Lua runs LUA_INIT (and LUA_INIT_5_x) as code at start and loads modules from LUA_*PATH.
    "LUA_INIT",
    "LUA_PATH",
    "LUA_CPATH",
)
INJECTION_ENV_SUFFIXES = ("_OPTIONS", "_OPTS")
PROBE_FIELDS = ("readinessProbe", "livenessProbe", "startupProbe")
_PROBE_HANDLERS_WITH_HOST = ("httpGet", "tcpSocket")


class GuardViolation(ValueError):
    """The change can't run on a copy; the message says why in plain words."""


def is_injection_env(name: str) -> bool:
    """True for env vars that can make a process load or run arbitrary code."""
    upper = name.upper()
    return (
        upper in INJECTION_ENV_NAMES
        or upper.startswith(INJECTION_ENV_PREFIXES)
        or upper.endswith(INJECTION_ENV_SUFFIXES)
    )


def refuse_injection_env(names: list[str], where: str) -> None:
    for name in names:
        if is_injection_env(name):
            raise GuardViolation(
                f"{where} sets {name}, which can make the process load or run arbitrary "
                "code; a copy won't run that before approval"
            )


def changed_env_names(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Names of env entries that are new or different in `after` (containers)."""
    old = {e.get("name"): e for e in before.get("env") or []}
    return [str(e.get("name")) for e in after.get("env") or [] if old.get(e.get("name")) != e]


def changed_data_keys(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Keys that are new or different in `after` (ConfigMaps)."""
    old = before.get("data") or {}
    return [str(k) for k, v in (after.get("data") or {}).items() if old.get(k) != v]


def refuse_probe_hosts(name: str, container: dict[str, Any]) -> None:
    for probe in PROBE_FIELDS:
        spec = container.get(probe) or {}
        if "exec" in spec:
            raise GuardViolation(f"container {name} would run an exec {probe}")
        for handler in _PROBE_HANDLERS_WITH_HOST:
            if "host" in (spec.get(handler) or {}):
                raise GuardViolation(
                    f"container {name}'s {probe} sets a host; probes may only target the pod"
                )


def _need(condition: bool, where: str, what: str) -> None:
    if not condition:
        raise GuardViolation(f"{where} is malformed: {what}")


def _check_list_of_mappings(value: Any, where: str, field: str) -> None:
    _need(value is None or isinstance(value, list), where, f"{field} is not a list")
    _need(all(isinstance(v, dict) for v in value or []), where, f"{field} has a non-mapping")


def _check_container_shape(container: dict[str, Any], where: str) -> None:
    _need(isinstance(container.get("image"), str), where, "a container has no image")
    for field in ("env", "envFrom", "volumeMounts", "ports"):
        _check_list_of_mappings(container.get(field), where, field)
    _need(
        all(isinstance(e.get("name"), str) for e in container.get("env") or []),
        where,
        "an env entry has no name",
    )
    env_names = [e.get("name") for e in container.get("env") or []]
    _need(len(env_names) == len(set(env_names)), where, "duplicate env names in a container")
    resources = container.get("resources")
    _need(resources is None or isinstance(resources, dict), where, "resources is not a mapping")
    for part in ("requests", "limits"):
        value = (resources or {}).get(part)
        _need(value is None or isinstance(value, dict), where, f"resources.{part} is not a mapping")
    for probe in PROBE_FIELDS:
        value = container.get(probe)
        _need(value is None or isinstance(value, dict), where, f"{probe} is not a mapping")


def check_deployment_shape(dep: dict[str, Any], where: str) -> None:
    """Fail closed on anything but the plain shapes the scope and render code expect."""
    spec = dep.get("spec")
    _need(isinstance(spec, dict), where, "spec is not a mapping")
    template = spec.get("template")
    _need(isinstance(template, dict), where, "spec.template is not a mapping")
    pod = template.get("spec")
    _need(isinstance(pod, dict), where, "the pod spec is not a mapping")
    _need(isinstance(template.get("metadata") or {}, dict), where, "template metadata")
    _need(
        isinstance(pod.get("containers"), list) and bool(pod["containers"]),
        where,
        "containers is not a non-empty list",
    )
    for field in ("containers", "initContainers", "volumes"):
        _check_list_of_mappings(pod.get(field), where, field)
    for field in ("containers", "initContainers"):
        names = [c.get("name") for c in pod.get(field) or []]
        _need(all(isinstance(n, str) and n for n in names), where, f"a {field} entry has no name")
        _need(len(names) == len(set(names)), where, f"duplicate container names in {field}")
        for container in pod.get(field) or []:
            _check_container_shape(container, where)


def check_configmap_shape(cm: dict[str, Any], where: str) -> None:
    for field in ("data", "binaryData"):
        value = cm.get(field)
        _need(value is None or isinstance(value, dict), where, f"{field} is not a mapping")

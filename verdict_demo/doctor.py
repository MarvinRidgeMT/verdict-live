"""`make doctor`: check this machine can run `make demo`, and say exactly how to fix it if not.

Exit code 0 when nothing blocks the demo (warnings allowed), 1 when something does.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from verdict_demo import config, envfile, sh, ui

GIB = 1024**3


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # ok | fail | warn | skip
    detail: str = ""
    fix: str = ""


@dataclass(frozen=True)
class Report:
    checks: tuple[Check, ...]
    available: frozenset[str]  # requirements met (config.REQUIREMENT_PURPOSE keys)

    @property
    def failed(self) -> bool:
        return any(check.status == "fail" for check in self.checks)

    @property
    def warned(self) -> bool:
        return any(check.status == "warn" for check in self.checks)


# ---------------------------------------------------------------- tools and versions


@dataclass(frozen=True)
class Tool:
    name: str
    version_cmd: tuple[str, ...]
    version_re: str
    minimum: tuple[int, ...]
    install: dict[str, str]  # per OS: darwin | linux


# Minimums are conservative floors; P1 pins the exact kind node image in platform/VERSIONS.md,
# and kind must be new enough for that image (kind's release notes list compatible images).
TOOLS: tuple[Tool, ...] = (
    Tool(
        "docker",
        ("docker", "version", "--format", "{{.Client.Version}}"),
        r"(\d+\.\d+(?:\.\d+)?)",
        (24, 0),
        {
            "darwin": "brew install --cask docker   # then open Docker Desktop once",
            "linux": "follow https://docs.docker.com/engine/install/ , then:\n"
            "sudo usermod -aG docker $USER   # log out and back in",
        },
    ),
    Tool(
        "kind",
        ("kind", "version"),
        r"v(\d+\.\d+\.\d+)",
        (0, 24, 0),
        {
            "darwin": "brew install kind",
            "linux": "see https://kind.sigs.k8s.io/docs/user/quick-start/#installing-from-release-binaries",
        },
    ),
    Tool(
        "kubectl",
        ("kubectl", "version", "--client", "-o", "json"),
        r'"gitVersion":\s*"v(\d+\.\d+\.\d+)',
        (1, 29, 0),
        {
            "darwin": "brew install kubectl",
            "linux": "see https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/",
        },
    ),
    Tool(
        "helm",
        ("helm", "version", "--short"),
        r"v(\d+\.\d+\.\d+)",
        (3, 14, 0),
        {
            "darwin": "brew install helm",
            "linux": "see https://helm.sh/docs/intro/install/",
        },
    ),
    Tool(
        "uv",
        ("uv", "--version"),
        r"uv (\d+\.\d+\.\d+)",
        (0, 4, 0),
        {
            "darwin": "brew install uv   # or: curl -LsSf https://astral.sh/uv/install.sh | sh",
            "linux": "curl -LsSf https://astral.sh/uv/install.sh | sh",
        },
    ),
    Tool(
        "git",
        ("git", "--version"),
        r"(\d+\.\d+(?:\.\d+)?)",
        (2, 30),
        {
            "darwin": "xcode-select --install   # or: brew install git",
            "linux": "sudo apt-get install -y git   # Fedora: sudo dnf install -y git",
        },
    ),
)


def os_key() -> str:
    return "darwin" if sys.platform == "darwin" else "linux"


def parse_version(text: str, pattern: str) -> tuple[int, ...] | None:
    match = re.search(pattern, text)
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def fmt_version(version: Sequence[int]) -> str:
    return ".".join(str(part) for part in version)


def check_tool(tool: Tool) -> Check:
    install = tool.install[os_key()]
    result = sh.run(tool.version_cmd, timeout=20)
    if result.code == sh.NOT_FOUND:
        return Check(tool.name, "fail", "not installed", f"install it: {install}")
    version = parse_version(result.out + result.err, tool.version_re)
    if version is None and not result.ok:
        return Check(
            tool.name,
            "fail",
            f"installed, but `{' '.join(tool.version_cmd)}` exited with code {result.code}",
            f"run that command to see the error; reinstall with: {install}",
        )
    if version is None:
        return Check(
            tool.name,
            "warn",
            "installed, but its version could not be read",
            f"check `{' '.join(tool.version_cmd)}` works; reinstall with: {install}",
        )
    if version < tool.minimum:
        return Check(
            tool.name,
            "fail",
            f"{fmt_version(version)} is older than {fmt_version(tool.minimum)}",
            f"upgrade it: {install}",
        )
    return Check(tool.name, "ok", fmt_version(version))


def check_python() -> Check:
    version = sys.version_info[:3]
    if version < (3, 9):
        return Check(
            "python3",
            "fail",
            f"{fmt_version(version)} is older than 3.9",
            "install Python 3.11+ (uv installs it for the project automatically)",
        )
    return Check("python3", "ok", fmt_version(version))


# ---------------------------------------------------------------- docker and memory


def docker_info() -> dict | None:
    result = sh.run(("docker", "info", "--format", "{{json .}}"), timeout=20)
    if not result.ok:
        return None
    try:
        return json.loads(result.out)
    except json.JSONDecodeError:
        return None


def check_docker_running(info: dict | None) -> Check:
    if info is not None and not info.get("ServerErrors"):
        return Check("docker daemon", "ok", f"{info.get('OperatingSystem', 'running')}")
    fix = (
        "start Docker Desktop:  open -a Docker   (wait until the whale icon stops animating)"
        if os_key() == "darwin"
        else "sudo systemctl start docker   # and make sure your user is in the docker group"
    )
    return Check("docker daemon", "fail", "not reachable (`docker info` failed)", fix)


_REQUIRED_MEM_RE = re.compile(r"REQUIRED_DOCKER_MEM_GIB:\s*([0-9]+(?:\.[0-9]+)?)")


def required_docker_mem_gib(ram_md: Path) -> tuple[float, bool]:
    """(GiB the kind node needs, whether it was measured) from docs/platform/ram.md."""
    if ram_md.is_file():
        match = _REQUIRED_MEM_RE.search(ram_md.read_text())
        if match:
            return float(match.group(1)), True
    return config.FALLBACK_REQUIRED_DOCKER_MEM_GIB, False


def check_docker_memory(info: dict | None, ram_md: Path) -> Check:
    if info is None:
        return Check("docker memory", "skip", "docker not running")
    total_gib = float(info.get("MemTotal", 0)) / GIB
    need, measured = required_docker_mem_gib(ram_md)
    want = need * (1 + config.DOCKER_MEM_MARGIN)
    source = "measured in docs/platform/ram.md" if measured else "P1 budget; not measured yet"
    detail = f"{total_gib:.1f} GiB available, need {want:.1f} GiB ({need:.1f} {source} + 10%)"
    if total_gib >= want:
        return Check("docker memory", "ok", detail)
    if os_key() == "darwin":
        fix = (
            f"Docker Desktop > Settings > Resources > Memory: set at least {want:.0f} GB, "
            "then Apply & restart"
        )
    else:
        fix = (
            f"Docker on Linux uses host RAM; free up memory or use a machine with "
            f"{want:.0f}+ GiB available"
        )
    return Check("docker memory", "warn", detail + " — pods may be OOM-killed or evicted", fix)


# ---------------------------------------------------------------- ports


_HOST_PORT_RE = re.compile(r"hostPort:\s*(\d+)")


def demo_ports(kind_yaml: Path) -> list[int]:
    ports: set[int] = set()
    if kind_yaml.is_file():
        ports.update(int(port) for port in _HOST_PORT_RE.findall(kind_yaml.read_text()))
    if not ports:
        ports.update(config.DEFAULT_HOST_PORTS)
    ports.add(config.WEBHOOK_PORT)
    ports.update(s.port for s in config.SERVICES if s.enabled and s.port is not None)
    return sorted(ports)


def kind_host_ports() -> set[int]:
    """Host ports already published by our own kind node (in use is fine then)."""
    result = sh.run(("docker", "port", config.KIND_NODE_CONTAINER), timeout=10)
    if not result.ok:
        return set()
    return {int(port) for port in re.findall(r":(\d+)\s*$", result.out, flags=re.MULTILINE)}


def our_service_ports(services_dir: Path) -> set[int]:
    """Ports held by demo services we started (a live pidfile in runs/_services/)."""
    from verdict_demo import services  # local import: keeps doctor import-light

    return {
        svc.port
        for svc in config.SERVICES
        if svc.port is not None and services.is_running(services_dir, svc.name)
    }


LOOPBACKS = ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1"))


def _something_listens(family: int, host: str, port: int) -> bool:
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            return sock.connect_ex((host, port)) == 0
        except OSError:  # e.g. IPv6 disabled
            return False


def port_is_free(port: int) -> bool:
    """True if nothing listens on the port on any address.

    Binding 0.0.0.0 alone is not enough: on macOS it succeeds even while another process
    listens on 127.0.0.1 or ::1 only, so loopback listeners are probed with a connect too.
    """
    if any(_something_listens(family, host, port) for family, host in LOOPBACKS):
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def check_ports(ports: Sequence[int], ours: set[int]) -> Check:
    busy = [port for port in ports if port not in ours and not port_is_free(port)]
    listed = ", ".join(str(port) for port in ports)
    if not busy:
        note = " (some held by our own cluster/services)" if ours & set(ports) else ""
        return Check("free ports", "ok", listed + note)
    finder = (
        "lsof -nP -iTCP:{port} -sTCP:LISTEN"
        if os_key() == "darwin"
        else "sudo ss -ltnp 'sport = :{port}'"
    )
    fixes = "\n".join(
        f"port {port}: find the process with  {finder.format(port=port)}  and stop it"
        for port in busy
    )
    return Check(
        "free ports", "fail", f"in use: {', '.join(map(str, busy))} (needs {listed})", fixes
    )


# ---------------------------------------------------------------- keys, disk, git


def scenarios_needing(requirement: str) -> list[str]:
    return [s.id for s in config.SCENARIOS if requirement in s.needs]


def _skipped_note(requirement: str) -> str:
    needed_by = ", ".join(scenarios_needing(requirement)) or "none"
    return (
        f"Used for {config.REQUIREMENT_PURPOSE[requirement]}. Demo scenarios that need it are "
        f"skipped: {needed_by}. Everything else still runs."
    )


# `claude auth status` prints JSON and exits 0 when logged in, 1 when not
# (https://code.claude.com/docs/en/cli-reference). These auth methods use the Claude
# subscription (Max plan): a /login session, or a `claude setup-token` CLAUDE_CODE_OAUTH_TOKEN.
CLAUDE_STATUS_CMD = ("claude", "auth", "status", "--json")
SUBSCRIPTION_AUTH_METHODS = frozenset({"claude.ai", "oauth_token"})
CLAUDE_INSTALL_CMD = "curl -fsSL https://claude.ai/install.sh | bash"
CLAUDE_INSTALL = {
    "darwin": f"{CLAUDE_INSTALL_CMD}   # or: brew install --cask claude-code",
    "linux": CLAUDE_INSTALL_CMD,
}
CLAUDE_LOGIN = "claude auth login --claudeai   # sign in with the team's Max plan account"


def _parse_status(text: str) -> dict | None:
    try:
        status = json.loads(text)
    except ValueError:
        return None
    return status if isinstance(status, dict) else None


def check_claude(env: Mapping[str, str]) -> tuple[Check, bool]:
    """Is `claude` installed and logged in to the Max plan? Returns (check, usable).

    Runs with the demo's environment, so it sees the same ANTHROPIC_API_KEY,
    CLAUDE_CODE_OAUTH_TOKEN and CLAUDE_CONFIG_DIR that the agent and baseline will.
    """
    name = config.CLAUDE
    result = sh.run(CLAUDE_STATUS_CMD, timeout=30, env=env)
    if result.code == sh.NOT_FOUND:
        return Check(
            name, "warn", f"not installed. {_skipped_note(name)}", CLAUDE_INSTALL[os_key()]
        ), False
    status = _parse_status(result.out)
    if status is None:
        return Check(
            name,
            "warn",
            f"`claude auth status --json` gave no JSON (exit {result.code}); Claude Code is "
            f"probably too old. {_skipped_note(name)}",
            "claude update",
        ), False
    if result.code != 0 or not status.get("loggedIn"):
        return Check(
            name, "warn", f"installed, but not logged in. {_skipped_note(name)}", CLAUDE_LOGIN
        ), False
    method = str(status.get("authMethod", "unknown"))
    if envfile.key_present(env, config.ANTHROPIC_API_KEY):
        return Check(
            name,
            "warn",
            f"ANTHROPIC_API_KEY is set. `claude -p` always uses it over the Max plan login, "
            f"so model calls would be billed to that key (auth method: {method})",
            "unset ANTHROPIC_API_KEY   (and remove it from .env if it is there)",
        ), True
    if method not in SUBSCRIPTION_AUTH_METHODS:
        return Check(
            name,
            "warn",
            f"logged in with auth method {method!r}, not the Max plan; model calls would be "
            "billed elsewhere",
            f"claude auth logout && {CLAUDE_LOGIN}",
        ), True
    plan = status.get("subscriptionType")
    detail = f"logged in ({method}" + (f", {plan} plan)" if plan else ")")
    return Check(name, "ok", detail), True


def check_requirements(
    env: Mapping[str, str], claude: tuple[Check, bool] | None = None
) -> tuple[list[Check], frozenset[str]]:
    """The claude CLI login and the SIE key. Pass `claude` to reuse a check_claude result."""
    available: set[str] = set()
    claude_check, claude_ok = claude if claude is not None else check_claude(env)
    if claude_ok:
        available.add(config.CLAUDE)
    checks = [claude_check]
    if envfile.key_present(env, config.SIE_KEY):
        available.add(config.SIE_KEY)
        checks.append(Check(config.SIE_KEY, "ok", "set"))
    else:
        checks.append(
            Check(
                config.SIE_KEY,
                "warn",
                f"not set. {_skipped_note(config.SIE_KEY)}",
                f"export {config.SIE_KEY}=...   (or put {config.SIE_KEY}=... in a .env file at "
                "the repo root; it is gitignored)",
            )
        )
    if envfile.key_present(env, config.CLAUDE_TOKEN) or Path(config.EVAL_API_KEY_FILE).is_file():
        available.add(config.CLAUDE_TOKEN)
        checks.append(Check(config.CLAUDE_TOKEN, "ok", "set (or the eval API key file exists)"))
    else:
        checks.append(
            Check(
                config.CLAUDE_TOKEN,
                "warn",
                f"not set. {_skipped_note(config.CLAUDE_TOKEN)}",
                f"claude setup-token, copy the token, then: export {config.CLAUDE_TOKEN}="
                "$(pbpaste | tr -d ' \\n')   (or put it in .env; it is gitignored)",
            )
        )
    return checks, frozenset(available)


def check_disk(path: Path, info: dict | None) -> Check:
    free_gib = shutil.disk_usage(path).free / GIB
    need = config.REQUIRED_FREE_DISK_GIB
    detail = f"{free_gib:.0f} GiB free here, need ~{need:.0f} GiB for images (estimate)"
    if info and "Docker Desktop" in str(info.get("OperatingSystem", "")):
        detail += "; Docker Desktop also caps its own disk image (Settings > Resources)"
    if free_gib >= need:
        return Check("disk space", "ok", detail)
    return Check(
        "disk space",
        "warn",
        detail,
        "free some space, e.g.  docker system prune  (removes unused images and containers)",
    )


def check_git_tree(repo: Path) -> Check:
    result = sh.run(("git", "-C", str(repo), "status", "--porcelain"), timeout=20)
    if not result.ok:
        return Check(
            "git checkout",
            "fail",
            "not a git checkout",
            "clone the repository with git (the fault suite commits to it)",
        )
    if result.out.strip():
        return Check(
            "git checkout",
            "warn",
            "uncommitted changes",
            "commit or stash them: faults are injected as commits and need a clean tree",
        )
    return Check("git checkout", "ok", "clean")


# ---------------------------------------------------------------- report


def run_checks(repo: Path, env: Mapping[str, str]) -> Report:
    checks: list[Check] = [check_python()]
    checks.extend(check_tool(tool) for tool in TOOLS)
    info = docker_info() if shutil.which("docker") else None
    checks.append(check_docker_running(info))
    checks.append(check_docker_memory(info, repo / "docs/platform/ram.md"))
    ours = kind_host_ports() | our_service_ports(repo / config.SERVICES_DIR)
    checks.append(check_ports(demo_ports(repo / "platform/kind.yaml"), ours))
    requirement_checks, available = check_requirements(env)
    checks.extend(requirement_checks)
    checks.append(check_disk(repo, info))
    checks.append(check_git_tree(repo))
    return Report(tuple(checks), available)


def print_report(report: Report) -> None:
    ui.line(ui.bold(f"Verdict Live doctor — {platform.system()} {platform.machine()}"))
    for check in report.checks:
        ui.check_line(check.status, check.name, check.detail)
        if check.fix and check.status in ("fail", "warn"):
            ui.fix_lines(check.fix)
    if report.failed:
        ui.line(
            ui.red(
                f"{ui.FAIL} doctor: fix the items marked {ui.FAIL} above, then rerun `make doctor`."
            )
        )
    elif report.warned:
        ui.line(ui.yellow(f"{ui.WARN} doctor: ready, with warnings (see above)."))
    else:
        ui.line(ui.green(f"{ui.OK} doctor: ready."))


def main(repo: Path = Path(".")) -> int:
    env = envfile.merged_env(os.environ, repo / ".env")
    report = run_checks(repo.resolve(), env)
    print_report(report)
    return 1 if report.failed else 0

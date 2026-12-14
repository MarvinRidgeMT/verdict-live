"""Cluster slots for `make demo-live` and `make warm` (docs/platform/multi-cluster.md).

Slot 1 is the checkout running the demo (cluster `verdict`, context `kind-verdict`). Slot n
(2..9) is the worktree `make cluster-slot N=n` created: `<main checkout>/.claude/worktrees/
cluster-n`, whose `.env.cluster` names its cluster, port offset and kubeconfig. Every command
for a slot runs in that slot's checkout with exactly that slot's settings (`slot_env`, the
same rule as `in_slot` in scripts/cluster-slot.sh), so it takes that slot's cluster lock and
talks to that slot's receiver, never another slot's.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from verdict_demo import sh

SLOT_ENV_FILE = ".env.cluster"
DEFAULT_CLUSTER = "verdict"
PORT_STEP = 100
RECEIVER_BASE_PORT = 9095
APPROVAL_BASE_PORT = 8787
# Set per slot by the caller's shell or an enclosing lock; a slot command must never inherit
# them from another slot (mirrors in_slot in scripts/cluster-slot.sh).
SLOT_SCOPED_ENV = (
    "VERDICT_CLUSTER",
    "VERDICT_PORT_OFFSET",
    "VERDICT_CLUSTER_LOCK",
    "VERDICT_CLUSTER_LOCK_HELD",
    "VERDICT_LOCK_LABEL",
    "VERDICT_KUBE_CONTEXT",
    "VERDICT_CLUSTER_CONTEXT",
    "VERDICT_AUDIT_DIR",  # kept for slot 1 only (slot_env); slots 2+ use audit/verdict-<n>
    "INCIDENT_WEBHOOK_PORT",
    "VERDICT_PROM_URL",
    "VERDICT_ALERTMANAGER_URL",
    "VERDICT_FRONTEND_URL",
    "VERDICT_JAEGER_URL",
    "MAKEFLAGS",
    "MAKELEVEL",
    "MFLAGS",
    "VIRTUAL_ENV",  # each checkout has its own .venv; `uv run` must use that one
)


class SlotError(Exception):
    """A slot is missing or not ready; the message says which command fixes it."""


@dataclass(frozen=True)
class Slot:
    number: int
    checkout: Path
    kubeconfig: Path | None  # None: slot 1 keeps the caller's KUBECONFIG (~/.kube/config)

    @property
    def cluster(self) -> str:
        return DEFAULT_CLUSTER if self.number == 1 else f"{DEFAULT_CLUSTER}-{self.number}"

    @property
    def context(self) -> str:
        return f"kind-{self.cluster}"

    @property
    def offset(self) -> int:
        return PORT_STEP * (self.number - 1)

    @property
    def lock_path(self) -> str:
        if self.number == 1:
            return "/tmp/verdict-cluster.lock"
        return f"/tmp/verdict-cluster-{self.cluster}.lock"

    @property
    def receiver_port(self) -> int:
        return RECEIVER_BASE_PORT + self.offset

    @property
    def approval_port(self) -> int:
        return APPROVAL_BASE_PORT + self.offset

    @property
    def approval_url(self) -> str:
        return f"http://127.0.0.1:{self.approval_port}/"

    @property
    def setup_cmd(self) -> str:
        return "make cluster-up" if self.number == 1 else f"make cluster-slot N={self.number}"


def parse_slots(text: str, default: Sequence[int], count: int | None = None) -> tuple[int, ...]:
    """`SLOTS=1,2,3` -> (1, 2, 3). Empty means `default`. Slots are 1..9 and distinct."""
    raw = [part.strip() for part in (text or "").split(",") if part.strip()]
    if not raw:
        slots = tuple(default)
    else:
        try:
            slots = tuple(int(part) for part in raw)
        except ValueError as exc:
            raise SlotError(f"SLOTS must be comma-separated numbers 1..9, got {text!r}") from exc
    bad = [n for n in slots if not 1 <= n <= 9]
    if bad:
        raise SlotError(f"SLOTS must be 1..9 (slot 1 is kind-verdict), got {bad}")
    if len(set(slots)) != len(slots):
        raise SlotError(
            f"SLOTS {list(slots)} repeats a slot: each case needs its own cluster "
            "(two cases on one slot would share its GitOps worktree)"
        )
    if count is not None and len(slots) != count:
        raise SlotError(f"SLOTS needs exactly {count} slots (one per case), got {list(slots)}")
    return slots


def main_checkout(repo: Path, runner: Callable[..., sh.Result] = sh.run) -> Path:
    """The main checkout (where `make cluster-slot` puts .claude/worktrees/)."""
    result = runner(
        ("git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"),
        timeout=30,
    )
    if result.ok and result.out.strip():
        return Path(result.out.strip()).parent
    return repo


def worktree(main: Path, number: int) -> Path:
    return main / ".claude" / "worktrees" / f"cluster-{number}"


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def resolve(number: int, repo: Path, main: Path) -> Slot:
    """The slot's checkout and kubeconfig from files only (no cluster, no network).

    Raises SlotError naming the `make` command that sets the slot up.
    """
    if number == 1:
        own = read_env_file(repo / SLOT_ENV_FILE).get("VERDICT_CLUSTER", DEFAULT_CLUSTER)
        if own != DEFAULT_CLUSTER:
            raise SlotError(
                f"slot 1: {repo} is the checkout of cluster {own}, not kind-verdict. "
                f"Run this from the main checkout: cd {main}"
            )
        return Slot(1, repo, None)
    slot = Slot(number, worktree(main, number), None)
    env_file = slot.checkout / SLOT_ENV_FILE
    if not env_file.is_file():
        raise SlotError(
            f"slot {number} is not set up ({env_file} is missing). Run: {slot.setup_cmd}"
        )
    values = read_env_file(env_file)
    if values.get("VERDICT_CLUSTER") != slot.cluster:
        raise SlotError(
            f"slot {number}: {env_file} names cluster {values.get('VERDICT_CLUSTER')!r}, "
            f"expected {slot.cluster!r}. Recreate it: make cluster-slot-down N={number} && "
            f"{slot.setup_cmd}"
        )
    if not values.get("KUBECONFIG"):
        raise SlotError(f"slot {number}: {env_file} has no KUBECONFIG. Run: {slot.setup_cmd}")
    return Slot(number, slot.checkout, Path(values["KUBECONFIG"]).expanduser())


def resolve_all(
    numbers: Sequence[int], repo: Path, main: Path
) -> tuple[dict[int, Slot], dict[int, str]]:
    """(slots found, problems by slot number). Never raises for a missing slot."""
    found: dict[int, Slot] = {}
    problems: dict[int, str] = {}
    for number in numbers:
        try:
            found[number] = resolve(number, repo, main)
        except SlotError as exc:
            problems[number] = str(exc)
    return found, problems


def slot_env(slot: Slot, base: Mapping[str, str]) -> dict[str, str]:
    """`base` without any slot-scoped value, plus exactly this slot's settings."""
    env = {k: v for k, v in base.items() if k not in SLOT_SCOPED_ENV}
    # Slot 1's audit log may live in a non-default dir (VERDICT_AUDIT_DIR, scripts/lib.sh);
    # an extra slot must never read or write it: it uses platform/audit/<cluster>/.
    if slot.number == 1 and base.get("VERDICT_AUDIT_DIR"):
        env["VERDICT_AUDIT_DIR"] = base["VERDICT_AUDIT_DIR"]
    env["VERDICT_CLUSTER"] = slot.cluster
    env["VERDICT_PORT_OFFSET"] = str(slot.offset)
    if slot.kubeconfig is not None:
        env["KUBECONFIG"] = str(slot.kubeconfig)
    return env


# -------------------------------------------------------------- live readiness (probes)


PROBE_RETRY_AFTER_S = 10.0


def cluster_running(
    slot: Slot,
    runner: Callable[..., sh.Result] = sh.run,
    retries: int = 1,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Is the slot's kind node container up? A busy machine can make `docker inspect` fail
    for a moment, so a failed probe is tried once more after a pause."""
    for attempt in range(retries + 1):
        result = runner(
            ("docker", "inspect", "-f", "{{.State.Running}}", f"{slot.cluster}-control-plane"),
            timeout=30,
        )
        if result.ok:
            return result.out.strip() == "true"
        if attempt < retries:
            sleep(PROBE_RETRY_AFTER_S)
    return False


def http_ok(url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 (loopback)
            return 200 <= response.status < 400
    except (urllib.error.URLError, OSError):
        return False


def receiver_fix(slot: Slot) -> str:
    if slot.number == 1:
        return "make incident-receiver-bg"
    return f"(cd {slot.checkout} && make incident-receiver-bg)"


def readiness_problems(
    slot: Slot,
    need_receiver: bool,
    runner: Callable[..., sh.Result] = sh.run,
    probe: Callable[[str], bool] = http_ok,
) -> list[str]:
    """What stops a case from running on this slot right now, each with its fix."""
    problems = []
    if slot.kubeconfig is not None and not slot.kubeconfig.is_file():
        problems.append(
            f"slot {slot.number}: kubeconfig {slot.kubeconfig} is missing. Run: {slot.setup_cmd}"
        )
    if not cluster_running(slot, runner):
        problems.append(
            f"slot {slot.number}: cluster {slot.cluster} is not running. Run: {slot.setup_cmd}"
        )
    elif need_receiver and not probe(f"http://127.0.0.1:{slot.receiver_port}/healthz"):
        problems.append(
            f"slot {slot.number}: incident receiver on :{slot.receiver_port} is down. "
            f"Run: {receiver_fix(slot)}"
        )
    return problems


def code_behind(slot: Slot, repo: Path, runner: Callable[..., sh.Result] = sh.run) -> str | None:
    """A warning if the slot's worktree does not contain this checkout's HEAD."""
    if slot.checkout == repo:
        return None
    head = runner(("git", "-C", str(repo), "rev-parse", "HEAD"), timeout=30)
    if not head.ok:
        return None
    sha = head.out.strip()
    check = runner(
        ("git", "-C", str(slot.checkout), "merge-base", "--is-ancestor", sha, "HEAD"), timeout=30
    )
    if check.ok:
        return None
    return (
        f"slot {slot.number}: its worktree does not contain this checkout's HEAD ({sha[:7]}), so "
        f"it may run older code. Update it: git -C {slot.checkout} merge {sha[:7]}"
    )


def dirty_problem(slot: Slot, runner: Callable[..., sh.Result] = sh.run) -> str | None:
    """Not ready if tracked files in the slot's checkout have uncommitted changes: fault
    injection commits to platform/manifests and refuses a dirty tree (InjectionError)."""
    result = runner(
        ("git", "-C", str(slot.checkout), "status", "--porcelain", "--untracked-files=no"),
        timeout=30,
    )
    if not result.ok:
        return None  # not a git checkout (tests); the injector reports its own error
    files = [line[3:].strip() for line in result.out.splitlines() if line.strip()]
    if not files:
        return None
    shown = ", ".join(files[:10]) + (f" (+{len(files) - 10} more)" if len(files) > 10 else "")
    return (
        f"slot {slot.number}: {slot.checkout} has uncommitted changes to tracked files: "
        f"{shown}. Fault injection refuses a dirty tree. Commit them, or run: "
        f"git -C {slot.checkout} stash"
    )

"""`make warm`: get every slot and every SIE model ready right before the live final.

    make warm                # slots 1,2,3
    make warm SLOTS=1,2      # only these slots

For each slot: `make kubeconfigs` (fresh 24 h service-account tokens; it takes that slot's
cluster lock) and `make status`, both run in the slot's checkout with only that slot's
settings. Meanwhile one uncached call goes to each SIE job (`verdict_demo.sie_warm`;
SIE is one cloud service shared by all slots, so it is warmed once). Prints the elapsed
time of every step. Command output goes to log files; anything printed from them is passed
through the secret scrubber first, so no key or token reaches the screen.

Exit codes: 0 all green; 1 a step failed; 5 a slot is missing (the message names the
`make cluster-slot` command); 64 bad SLOTS.
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from verdict_demo import config, envfile, live, slots, ui
from verdict_demo.makeutil import StepError, run_logged, tail

EXIT_OK, EXIT_FAIL, EXIT_NOT_READY, EXIT_USAGE = 0, 1, 5, 64
SLOT_TARGETS: tuple[tuple[str, float], ...] = (("kubeconfigs", 5 * 60), ("status", 5 * 60))
# `make status` (scripts/status.sh) asks `kind get clusters`, which can fail for a moment when
# the machine is busy (another slot's kubeconfigs, the SIE warm-up). One retry after a pause.
RETRY_TARGETS = ("status",)
RETRY_AFTER_S = 10.0
SIE_WARM_CMD: tuple[str, ...] = ("uv", "run", "python", "-m", "verdict_demo.sie_warm")
SIE_WARM_TIMEOUT_S = 15 * 60
SIE_SKIPPED = 2  # sie_warm's exit code when SIE is off or the key is missing


@dataclass(frozen=True)
class StepResult:
    name: str
    status: str  # ok | fail | skip
    seconds: float
    note: str = ""


def slot_steps(slot: slots.Slot) -> list[tuple[str, tuple[str, ...], float]]:
    """(step name, argv, timeout) for one slot, run in the slot's checkout."""
    return [
        (f"slot {slot.number} {target}", ("make", target), timeout)
        for target, timeout in SLOT_TARGETS
    ]


def _last_line(error: str) -> str:
    lines = [line for line in error.splitlines() if line.strip()]
    return lines[-1] if lines else error


def run_step(
    name: str,
    cmd: Sequence[str],
    cwd: Path,
    env: Mapping[str, str],
    log_path: Path,
    timeout_s: float,
    clean: Callable[[str], str],
    retries: int = 0,
    retry_after_s: float = RETRY_AFTER_S,
    sleep: Callable[[float], None] = time.sleep,
) -> StepResult:
    """Run one step; with `retries`, a failure is tried again after `retry_after_s`.
    The note of a final failure holds the last line of every attempt."""
    started = time.monotonic()
    attempts: list[str] = []
    for attempt in range(1, retries + 2):
        try:
            run_logged(cmd, log_path, env, cwd, timeout_s)
            note = ""
            if attempts:
                note = f"ok on attempt {attempt} (attempt 1: {attempts[0]})"
            return StepResult(name, "ok", time.monotonic() - started, note)
        except StepError as exc:
            attempts.append(clean(_last_line(str(exc))))
            if attempt <= retries:
                ui.line(
                    ui.yellow(
                        f"      attempt {attempt} failed: {attempts[-1]}; retrying in "
                        f"{retry_after_s:.0f}s"
                    )
                )
                sleep(retry_after_s)
    note = "\n".join(f"attempt {i}: {text}" for i, text in enumerate(attempts, start=1))
    return StepResult(name, "fail", time.monotonic() - started, note)


def print_step(result: StepResult) -> None:
    ui.check_line(result.status, f"{result.name} ({ui.fmt_duration(result.seconds)})")
    if result.note:
        paint = ui.red if result.status == "fail" else ui.yellow
        ui.line(paint("      " + result.note.replace("\n", "\n      ")))


def start_sie(repo: Path, env: Mapping[str, str], log_path: Path) -> subprocess.Popen | None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(log_path, "ab") as log:
            return subprocess.Popen(  # noqa: S603 (fixed argv, no shell)
                list(SIE_WARM_CMD),
                cwd=str(repo),
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
    except OSError:
        return None


def finish_sie(
    proc: subprocess.Popen | None, started: float, log_path: Path, clean: Callable[[str], str]
) -> StepResult:
    name = "SIE warm-up (one uncached call per job)"
    if proc is None:
        return StepResult(name, "fail", 0.0, "could not start `uv`; run `make doctor`")
    remaining = max(1.0, SIE_WARM_TIMEOUT_S - (time.monotonic() - started))
    try:
        code = proc.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait(timeout=20)
        return StepResult(name, "fail", time.monotonic() - started, f"timed out; see {log_path}")
    seconds = time.monotonic() - started
    for text in tail(log_path, 40).splitlines():
        if text.strip() and not text.startswith("$ "):
            ui.line(ui.dim("      " + clean(text)))
    if code == SIE_SKIPPED:
        return StepResult(
            name, "skip", seconds, f"SIE off or {config.SIE_KEY} not set (`make doctor`)"
        )
    if code != 0:
        return StepResult(name, "fail", seconds, f"exit {code}; see {log_path}")
    return StepResult(name, "ok", seconds)


def main(repo: Path, slots_text: str = "") -> int:
    clock = ui.Clock()
    try:
        numbers = slots.parse_slots(slots_text, config.LIVE_DEFAULT_SLOTS)
    except slots.SlotError as exc:
        ui.line(ui.red(f"{ui.FAIL} {exc}"))
        return EXIT_USAGE
    env: dict[str, str] = dict(os.environ)
    envfile.load_into(env, repo / ".env")
    clean = live.redactor(env)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_dir = repo / config.LIVE_DIR / f"warm-{stamp}"
    main_checkout = slots.main_checkout(repo)
    found, problems = slots.resolve_all(numbers, repo, main_checkout)

    ui.line(ui.bold(f"make warm: slots {','.join(map(str, numbers))} + SIE"))
    sie_log = log_dir / "sie-warm.log"
    sie_started = time.monotonic()
    sie_proc = start_sie(repo, env, sie_log)
    ui.line(ui.dim(f"      SIE warm-up started in the background (log {sie_log})"))

    results: list[StepResult] = []
    for number in numbers:
        if number in problems:
            result = StepResult(f"slot {number}", "fail", 0.0, problems[number])
            print_step(result)
            results.append(result)
            continue
        slot = found[number]
        slot_env = slots.slot_env(slot, env)
        envfile.load_into(slot_env, slot.checkout / ".env")
        for name, cmd, timeout in slot_steps(slot):
            ui.line(f"{clock.stamp()} {name} ({slot.context}, {slot.checkout})")
            log_path = log_dir / f"slot{number}-{cmd[-1]}.log"
            retries = 1 if cmd[-1] in RETRY_TARGETS else 0
            result = run_step(
                name, cmd, slot.checkout, slot_env, log_path, timeout, clean, retries=retries
            )
            print_step(result)
            results.append(result)

    ui.line(f"{clock.stamp()} waiting for the SIE warm-up")
    sie_result = finish_sie(sie_proc, sie_started, sie_log, clean)
    print_step(sie_result)
    results.append(sie_result)

    ui.line(f"{clock.stamp()} total {ui.fmt_duration(clock.elapsed())}")
    if problems:
        ui.line(ui.red(f"{ui.FAIL} missing slot(s): set them up with the command shown above"))
        return EXIT_NOT_READY
    if any(r.status == "fail" for r in results):
        return EXIT_FAIL
    return EXIT_OK

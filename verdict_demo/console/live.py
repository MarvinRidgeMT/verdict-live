"""Live mode for the Verdict Console: find runs in progress and stream their run logs (stdlib only).

    GET /api/live?from=<run_id>:<n>,<run_id>:<n>

Discovery looks for `runs/<run_id>/runlog.jsonl` in the main checkout (cluster slot 1) and in
every cluster slot's worktree, `.claude/worktrees/cluster-<n>/runs/` (scripts/cluster-slot.sh).
`VERDICT_LIVE_ROOTS` (paths joined by os.pathsep, slot = position) replaces that list.

What reaches the browser is a whitelist, nothing more:
- run-log lines go through build.log_row (the same fields the recorded player gets) plus the
  call's latency; report.* lines and the harness's restore line are dropped, and a harness line
  is only ever one of two fixed sentences;
- the case summary uses only the agent's own files in the run folder (incident.json,
  verdict.json, verify.json, undo.json) and only the fields named below.
Never read: score.json, timeline.json, snapshot.json, verify_eval.json, audit_slice.jsonl,
error files' contents, faults/, results/, .secrets/, env or kubeconfigs. Those are the harness's
(they can name the injected fault) or secrets. Only a file's existence is checked for
score.json and error.txt, to tell that the harness finished.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

try:  # imported as verdict_demo.console.live (tests) or as a sibling of serve.py
    from . import build
except ImportError:  # pragma: no cover - script mode
    import build  # type: ignore[no-redef]

REPO = Path(__file__).resolve().parents[2]
RUN_DIR = re.compile(r"^(?:run|inc)-[0-9a-f]{12}$")
SLOT_DIR = re.compile(r"^cluster-([2-9])$")
MAX_CASES = 3
MAX_LINES = 400  # per run per response; the browser asks again from where it got to
WINDOW_S = float(os.environ.get("VERDICT_LIVE_WINDOW_S", "7200"))  # how long a run stays listed
STALE_S = float(
    os.environ.get("VERDICT_LIVE_STALE_S", "1200")
)  # no new line for this long: stopped
HARNESS_DONE = ("score.json", "error.txt", "sut_error.txt")  # existence only, never read

OUTCOME = {
    "fixed": "fixed",
    "blocked": "blocked",
    "ask_human": "asked",
    "no_action": "asked",
    "fix_applied_unverified": "asked",
}
DID = {
    "fixed": "It applied the fix, and the independent health checks passed.",
    "reverted": "The health checks did not pass, so it undid its own change.",
    "blocked": "The safety gate refused the proposed change, so nothing was changed.",
    "asked": "It stopped and handed the case to a person, with its evidence.",
    "stopped": "The run stopped before Verdict wrote its answer.",
}
STAGE_ORDER = list(build.STAGES)


# ---------- where runs live ----------
def main_checkout(repo: Path) -> Path:
    """The main checkout when `repo` is a git worktree (its .git is a file), else `repo`."""
    git = repo / ".git"
    if git.is_file():
        m = re.match(r"gitdir:\s*(.+)", git.read_text().strip())
        if m:
            common = Path(m.group(1).strip())
            if not common.is_absolute():
                common = (repo / common).resolve()
            # <main>/.git/worktrees/<name> -> <main>
            if common.parent.name == "worktrees" and common.parent.parent.name == ".git":
                return common.parent.parent.parent
    return repo


def roots(repo: Path = REPO) -> list[tuple[int, Path]]:
    """(slot, runs folder) pairs, slot 1 first."""
    env = os.environ.get("VERDICT_LIVE_ROOTS", "").strip()
    if env:
        return [(i + 1, Path(p)) for i, p in enumerate(env.split(os.pathsep)) if p]
    main = main_checkout(repo)
    out = [(1, main / "runs")]
    wt = main / ".claude" / "worktrees"
    if wt.is_dir():
        for d in sorted(wt.iterdir()):
            m = SLOT_DIR.match(d.name)
            if m and (d / "runs").is_dir():
                out.append((int(m.group(1)), d / "runs"))
    return out


# ---------- reading a run log from an offset ----------
class RunLog:
    """Reads a growing runlog.jsonl from a byte offset; a half-written last line waits."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self.offset = 0
        self.raw: list[dict] = []
        self.rows: list[dict] = []
        self.t0: float | None = None
        self.seen = False

    def refresh(self) -> None:
        with self.lock:
            try:
                size = self.path.stat().st_size
            except OSError:
                return
            if size < self.offset:  # rewritten from scratch: start over
                self._reset()
            if size == self.offset:
                return
            with self.path.open("rb") as f:
                f.seek(self.offset)
                chunk = f.read(size - self.offset)
            end = chunk.rfind(b"\n")
            if end < 0:
                return
            self.offset += end + 1
            for line in chunk[: end + 1].splitlines():
                self._add(line)

    def _add(self, line: bytes) -> None:
        try:
            r = json.loads(line)
        except ValueError:
            return
        if not isinstance(r, dict):
            return
        if self.t0 is None:
            self.t0 = build.ts(r.get("ts")) or 0.0
        self.raw.append(r)
        self.seen = self.seen or build.reasons(r)
        row = public_row(r, self.t0, self.seen)
        if row is not None:
            self.rows.append(row)


def public_row(r: dict, t0: float, seen: bool) -> dict | None:
    """The browser's copy of one line, or None for a line the console never shows."""
    comp = str(r.get("component") or "")
    if comp.startswith("report."):
        return None
    if comp == "platform" and r.get("tool") != "apply_change":
        return None  # the restore line, and any other harness line, stay out
    row = build.log_row(r, t0, seen)
    row["cost"] = round(float(r.get("cost_usd") or 0), 6)
    lat = r.get("latency_ms")
    row["ms"] = round(float(lat)) if isinstance(lat, (int, float)) else None
    return row


# ---------- a run folder ----------
def jload(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


class Run:
    def __init__(self, slot: int, folder: Path) -> None:
        self.slot = slot
        self.folder = folder
        self.id = folder.name
        self.log = RunLog(folder / "runlog.jsonl")

    def mtime(self) -> float:
        try:
            return (self.folder / "runlog.jsonl").stat().st_mtime
        except OSError:
            return 0.0

    def baseline(self) -> bool:
        return any(r.get("tier") == "baseline" for r in self.log.raw)

    def finished(self) -> bool:
        if any(r.get("component") == "verdict" for r in self.log.raw):
            return True
        return any((self.folder / n).exists() for n in HARNESS_DONE)

    def status(self, now: float) -> str:
        if self.finished():
            return "finished"
        return "stopped" if now - self.mtime() > STALE_S else "running"

    def file(self, *names: str):
        for n in names:
            got = jload(self.folder / n)
            if isinstance(got, dict):
                return got
        return None

    def view(self, now: float, start: int) -> dict:
        status = self.status(now)
        rows = self.log.rows
        lines = rows[start : start + MAX_LINES]
        return {
            "id": self.id,
            "slot": self.slot,
            "status": status,
            "started": self.log.t0,
            "updated": self.mtime(),
            "from": start,
            "next": start + len(lines),
            "total": len(rows),
            "lines": lines,
            "case": derive(self, status),
        }


# ---------- the case summary the player needs, from the run's own lines and files ----------
def first(raw: list[dict], comp: str, tool: str | None = None) -> dict | None:
    for r in reversed(raw):
        if r.get("component") == comp and (tool is None or r.get("tool") == tool):
            return r
    return None


def text(r: dict | None) -> str:
    return str((r or {}).get("result_summary") or "")


def target_of(s: str) -> str | None:
    m = re.search(r"\((?:patch|adopt|revert|create|delete)\s+([\w.-]+/(?:[\w.-]+/)?[\w.-]+)", s)
    return m.group(1) if m else None


def verdict_is_final(v: dict) -> bool:
    """agent/pipeline.py writes a provisional verdict.json (decision ask_human, tier "1",
    error "run in progress (provisional verdict)", no causes) at the start of every run so a
    killed run still has an answer. A card must not read tier or decision from it."""
    if "provisional" in str(v.get("error") or ""):
        return False
    return bool(v.get("outcome") or v.get("route") or v.get("cause_set") or v.get("error"))


def derive(run: Run, status: str) -> dict:
    raw, log = run.log.raw, run.log.rows
    inc = run.file("incident.json", "incident/incident.json")
    verdict = run.file("verdict.json")
    if verdict and not verdict_is_final(verdict):
        verdict = None  # the agent's placeholder, written before the run starts
    verify = run.file("verify.json")
    undo = run.file("undo.json")

    alerts = build.alerts_of(inc) if inc else []
    if not alerts:
        alerts = build.alerts_from_log(log)
    facts = [
        {"kind": r["what"] or r["who"], "text": r["summary"]}
        for r in log
        if (r["who"] == "evidence" or r["who"] == "tier1.facts")
        and "alert" not in (r["what"] or "")
    ]

    tier = (verdict or {}).get("tier")
    route = text(first(raw, "route"))
    m = re.match(r"tier (\d)", route)
    if tier is None and m:
        tier = m.group(1)
    if tier is None and any(str(r.get("component", "")).startswith("tier1") for r in raw):
        tier = "1"

    causes = []
    for c in (verdict or {}).get("cause_set") or []:
        if isinstance(c, dict) and c.get("cause_label"):
            causes.append(
                {
                    "label": str(c["cause_label"]),
                    "target": build.target_name(c.get("target")),
                    "score": round(float(c.get("score") or 0), 3),
                    "in_set": True,
                }
            )
    rule = re.match(r"rule (\S+) matched (\S+)", text(first(raw, "route.rules")))
    if not causes and rule:
        causes.append(
            {"label": rule.group(1), "target": rule.group(2), "score": None, "in_set": True}
        )

    gate_line = first(raw, "gate", "gate.decision")
    gate = None
    targets = []
    if gate_line:
        s = text(gate_line)
        word = s.split(" ", 1)[0]
        decision = "allow" if word == "allow" else "ask_human" if word == "ask_human" else "block"
        why = re.sub(r"\s*\(.*$", "", s.split(" ", 1)[1] if " " in s else "")
        gate = {
            "decision": decision,
            "reasons": [w for w in re.split(r"[\s,]+", why) if w and ":" not in w][:4],
            "cluster_unchanged": decision != "allow" or None,
        }
        t = target_of(s)
        if t:
            targets.append(t)

    approval = None
    a = first(raw, "approval")
    if a:
        s = text(a)
        by = re.search(r"by (\S+)", s)
        approval = {"approved": s.startswith("approved"), "by": by.group(1) if by else None}

    ver = None
    vr = first(raw, "verify", "verify.run")
    if verify:
        ver = {
            "pass": verify.get("pass"),
            "window_s": verify.get("window_s"),
            "checks": [
                {"name": str(c.get("name")), "pass": bool(c.get("pass"))}
                for c in verify.get("checks") or []
                if isinstance(c, dict)
            ],
        }
    elif vr:
        ver = {"pass": bool(vr.get("ok")), "window_s": None, "checks": None}

    und = None
    ul = first(raw, "verify", "verify.undo")
    if undo or ul:
        s = text(ul)
        und = {
            "reverted": (undo or {}).get("reverted", "reverted=True" in s),
            "back_to_prefix_state": (undo or {}).get(
                "back_to_prefix_state", "back_to_prefix=True" in s
            ),
            "seconds": round(build.ts(undo["ended"]) - build.ts(undo["started"]), 1)
            if undo and undo.get("started") and undo.get("ended")
            else None,
        }

    dm = re.search(r"decision (\w+)", text(first(raw, "verdict")))
    decision = (verdict or {}).get("decision") or (dm.group(1) if dm else None)

    outcome = None
    if status != "running":
        if und and und.get("reverted"):
            outcome = "reverted"
        elif decision:
            outcome = OUTCOME.get(decision, "asked")
        else:
            outcome = "asked"

    reached = [r["stage"] for r in log]
    if alerts:
        reached.append("alert")
    last = max((STAGE_ORDER.index(s) for s in reached if s in STAGE_ORDER), default=-1)
    if outcome in ("fixed", "reverted"):
        last = STAGE_ORDER.index("verify")
    elif outcome and gate and gate["decision"] != "allow":
        last = STAGE_ORDER.index("gate")  # the gate said no; the approval line only records that
    stages = {}
    for i, s in enumerate(STAGE_ORDER):
        if i < last:
            stages[s] = "done"
        elif i == last:
            stages[s] = "end" if outcome else "active"
        else:
            stages[s] = "not_reached"

    claude_tokens = sum(r["tokens"] for r in log if r["model"] and not r["who"].startswith("sie"))
    cost = round(sum(float(r.get("cost_usd") or 0) for r in raw), 6)
    seconds = log[-1]["t"] if log else 0
    did = DID["stopped"] if status == "stopped" and not decision else DID.get(outcome or "", "")
    return {
        "id": run.id,
        "live": True,
        "tab": f"Cluster {run.slot}",
        "title": f"Cluster {run.slot}",
        "broke": "A fault was injected into the shop; Verdict is on call.",
        "did": did,
        "outcome": outcome,
        "tier": tier,
        "decision": decision,
        "coverage": (verdict or {}).get("coverage_level"),
        "alerts": alerts,
        "commits": build.commits_of(inc) if inc else [],
        "facts": facts,
        "causes": causes,
        "targets": targets,
        "injections": [],
        "gate": gate,
        "approval": approval,
        "verify": ver,
        "undo": und,
        "stages": stages,
        "claude_tokens": claude_tokens,
        "cost": cost,
        "seconds": seconds,
    }


# ---------- discovery ----------
class Live:
    def __init__(self, repo: Path = REPO) -> None:
        self.repo = repo
        self.runs: dict[str, Run] = {}
        self.lock = threading.Lock()

    def discover(self, now: float) -> list[Run]:
        """Up to three runs: the newest per cluster slot first, then other recent ones."""
        found: list[Run] = []
        for slot, folder in roots(self.repo):
            try:
                entries = list(folder.iterdir()) if folder.is_dir() else []
            except OSError:
                continue
            for d in entries:
                if not RUN_DIR.match(d.name) or not (d / "runlog.jsonl").is_file():
                    continue
                key = str(d)
                with self.lock:
                    run = self.runs.get(key)
                    if run is None:
                        run = self.runs[key] = Run(slot, d)
                if now - run.mtime() > WINDOW_S:
                    continue
                run.log.refresh()
                if run.baseline():
                    continue
                found.append(run)
        found.sort(key=lambda r: -r.mtime())
        picked: list[Run] = []
        for r in found:  # newest run of each slot
            if len(picked) < MAX_CASES and all(p.slot != r.slot for p in picked):
                picked.append(r)
        for r in found:  # then fill from the rest
            if len(picked) < MAX_CASES and r not in picked:
                picked.append(r)
        picked.sort(key=lambda r: (r.slot, r.log.t0 or 0, r.mtime()))
        return picked

    def snapshot(self, offsets: dict[str, int], now: float | None = None) -> dict:
        now = time.time() if now is None else now
        runs = self.discover(now)
        return {
            "now": now,
            "runs": [r.view(now, max(0, offsets.get(r.id, 0))) for r in runs],
            "start": "make demo-live",
        }


def parse_offsets(q: str) -> dict[str, int]:
    """`run-abc:12,run-def:3` -> {run_id: line index}; anything malformed is ignored."""
    out: dict[str, int] = {}
    for part in (q or "").split(",")[:12]:
        rid, _, n = part.partition(":")
        if RUN_DIR.match(rid) and n.isdigit():
            out[rid] = int(n)
    return out

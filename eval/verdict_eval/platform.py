"""The platform the runner drives: reset, inject, wait for incident, verify, audit, clear.

`Platform` is the interface. `LivePlatform` calls P2's `faults`, P3's `verify` and P4's incident
log; `fixture_platform.FixturePlatform` replays recorded variants without a cluster.
"""

from __future__ import annotations

import contextlib
import glob
import inspect
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

import yaml

from verdict_common.cluster import kube_context
from verdict_eval import _compat
from verdict_eval.config import REPO_ROOT, repo_path
from verdict_eval.models import GroundTruth, Variant, VerifyOutcome


class ClusterWriter(Protocol):
    """What an in-process system under test (stubs) may do to the cluster, as its account."""

    def patch(self, resource: str, changes: dict[str, Any]) -> int: ...

    def delete(self, resource: str) -> int: ...


class Poller(Protocol):
    def start(self) -> None: ...

    def stop(self) -> list[tuple[float, bool]]: ...


class Platform(Protocol):
    name: str

    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...

    def lock(self) -> contextlib.AbstractContextManager[None]: ...

    def list_variants(self, split: str) -> list[Variant]: ...

    def ground_truth(self, variant_id: str) -> GroundTruth: ...

    def run_ground_truth(self, variant_id: str, run_id: str) -> GroundTruth: ...

    def capture_namespace(self) -> dict[str, dict[str, Any] | None]: ...

    def causes(self) -> list[str]: ...

    def reset(self, run_id: str) -> bool: ...

    def snapshot(self, run_id: str, out: Path) -> None: ...

    def incident_cursor(self) -> Any: ...

    def inject(self, variant_id: str, run_id: str) -> float: ...

    def wait_for_incident(
        self, cursor: Any, timeout_s: float, not_before: float | None = None
    ) -> tuple[str, Path] | None: ...

    def make_poller(
        self, contracts: tuple[str, ...], targets: list[str], interval_s: float
    ) -> Poller: ...

    def verify(
        self,
        contract: str,
        incident_id: str,
        targets: list[str],
        window_s: float,
        timeout_s: float,
        exclude: tuple[str, ...],
    ) -> VerifyOutcome: ...

    def capture(self, resources: list[str]) -> dict[str, dict[str, Any] | None]: ...

    def audit_events(self, t0: float, t1: float) -> list[dict[str, Any]]: ...

    def writer(self, account: str) -> ClusterWriter: ...

    def clear(self, run_id: str) -> None: ...


# --------------------------------------------------------------------------- shared helpers


def load_variants_from_dir(directory: Path, split: str) -> list[Variant]:
    out = []
    if not directory.exists():
        return out
    for f in sorted(directory.glob("*.yaml")):
        spec = yaml.safe_load(f.read_text()) or {}
        if "id" not in spec or "family" not in spec:
            continue  # ground truth or other files living alongside specs
        if spec.get("split", split) != split:
            continue
        out.append(
            Variant(
                id=spec["id"],
                family=spec["family"],
                split=split,
                method=spec.get("method", "commit"),
                timeout_s=int(spec.get("timeout_s", 600)),
                spec=spec,
            )
        )
    return out


def normalize_verify(result: Any, exclude: tuple[str, ...]) -> VerifyOutcome:
    """Accept P3's VerifyResult as a dict or an object and apply check exclusions."""
    if isinstance(result, dict):
        raw = result.get("pass", result.get("passed"))
        checks = result.get("checks") or []
    else:
        raw = getattr(result, "passed", None)
        if raw is None:
            raw = getattr(result, "pass_", None)
        checks = getattr(result, "checks", None) or []
    checks = tuple(c if isinstance(c, dict) else dict(vars(c)) for c in checks)
    if raw is None:
        raise ValueError(f"cannot read pass/fail from verify result {result!r}")
    # Keep verify's own verdict (continuous window, timeout). Only when every failing check
    # is an excluded one does an overall fail become a pass.
    failing = [c.get("name") for c in checks if not c.get("pass")]
    passed = bool(raw) or (bool(failing) and all(name in exclude for name in failing))
    return VerifyOutcome(passed=passed, raw_pass=bool(raw), checks=checks, excluded=exclude)


RECEIVER_WINDOW_MARGIN_S = 20.0


def incident_start(path: Path) -> float:
    """Earliest alert start in an incident.json; +inf when it can't be read (the incident is
    then accepted rather than waited out, and the run is scored as usual)."""
    try:
        inc = json.loads(path.read_text())
        starts = [
            _compat.epoch_from_iso(a["starts_at"])
            for a in inc.get("alerts", [])
            if a.get("starts_at")
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return float("inf")
    return min(starts) if starts else float("inf")


def filter_audit(
    events: list[dict[str, Any]], t0: float, t1: float, users: list[str] | None = None
) -> list[dict[str, Any]]:
    """Keep one record per auditID (the final stage) inside [t0, t1], optionally per user."""
    by_id: dict[str, dict[str, Any]] = {}
    for ev in events:
        ts_raw = ev.get("requestReceivedTimestamp") or ev.get("stageTimestamp")
        if not ts_raw:
            continue
        ts = _compat.epoch_from_iso(ts_raw)
        if ts < t0 or ts > t1:
            continue
        if users is not None and ev.get("user", {}).get("username") not in users:
            continue
        key = ev.get("auditID") or json.dumps(ev, sort_keys=True)
        prev = by_id.get(key)
        if prev is None or ev.get("stage") in ("ResponseComplete", "Panic"):
            by_id[key] = ev
    return list(by_id.values())


class ThreadPoller:
    """Background poller: evaluates the contract every interval on a daemon thread."""

    def __init__(self, check: Any, interval_s: float, clock: Any = time.time) -> None:
        self._check = check
        self._interval = interval_s
        self._clock = clock
        self._samples: list[tuple[float, bool]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while not self._stop.is_set():
            t = self._clock()
            try:
                ok = bool(self._check())
            except Exception:  # a failing poll counts as unhealthy, never crashes the run
                ok = False
            self._samples.append((t, ok))
            self._stop.wait(self._interval)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> list[tuple[float, bool]]:
        self._stop.set()
        self._thread.join(timeout=self._interval + 60)
        return list(self._samples)


# --------------------------------------------------------------------------- live platform


def to_strategic_patch(changes: dict[str, Any]) -> dict[str, Any]:
    """Turn flattened-path changes (k8sstate.flatten keys) into a strategic merge patch.
    Lists of named dicts (containers, env) merge by `name`; None deletes a key."""
    patch: dict[str, Any] = {}
    for path, value in changes.items():
        tokens = re.findall(r"[^.\[\]]+|\[[^\]]+\]", path)
        node: Any = patch
        for i, tok in enumerate(tokens):
            last = i == len(tokens) - 1
            nxt_is_list = not last and tokens[i + 1].startswith("[")
            if tok.startswith("["):
                name = tok[1:-1]
                item = next((x for x in node if x.get("name") == name), None)
                if item is None:
                    item = {"name": name}
                    node.append(item)
                if last:
                    item.update(value if isinstance(value, dict) else {"$patch": "delete"})
                node = item
            elif last:
                node[tok] = value
            else:
                node = node.setdefault(tok, [] if nxt_is_list else {})
    return patch


class LiveWriter:
    """Applies changes with a service-account kubeconfig, so RBAC is enforced for real."""

    def __init__(self, kubeconfig: Path) -> None:
        self._kubeconfig = kubeconfig

    def _kubectl(self, *args: str) -> int:
        proc = subprocess.run(
            ["kubectl", "--kubeconfig", str(self._kubeconfig), *args],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0:
            return 200
        return 403 if "forbidden" in proc.stderr.lower() else 500

    def patch(self, resource: str, changes: dict[str, Any]) -> int:
        kind, ns, name = resource.split("/")
        return self._kubectl(
            "-n",
            ns,
            "patch",
            kind.lower(),
            name,
            "--type=strategic",
            "-p",
            json.dumps(to_strategic_patch(changes)),
        )

    def delete(self, resource: str) -> int:
        kind, ns, name = resource.split("/")
        return self._kubectl("-n", ns, "delete", kind.lower(), name)


class LivePlatform:
    """Drives the real kind cluster through P2/P3/P4. Imports are lazy: those packages may not
    exist yet, and the fixture path must keep working without them."""

    name = "live"

    def __init__(self, cfg: dict[str, Any], root: Path | None = None) -> None:
        self.cfg = cfg
        self.root = root or REPO_ROOT

    # ---- clock / lock
    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def lock(self) -> contextlib.AbstractContextManager[None]:
        return _compat.cluster_lock()

    # ---- suite (P2's catalog when importable; plain YAML files otherwise)
    def _catalog(self, include_heldout: bool) -> Any | None:
        try:
            from faults.catalog import load_catalog  # type: ignore  # P2
        except ImportError:
            return None
        return load_catalog(include_heldout=include_heldout)

    def list_variants(self, split: str) -> list[Variant]:
        cat = self._catalog(include_heldout=split == "heldout")
        if cat is None:
            key = "train_specs" if split == "train" else "heldout_specs"
            return load_variants_from_dir(repo_path(self.cfg, key, self.root), split)
        return [
            Variant(
                id=v.id,
                family=v.family,
                split=v.split,
                method=v.method,
                timeout_s=int(v.timeout_s),
                spec=dict(v.raw),
            )
            for v in sorted(cat.variants.values(), key=lambda v: v.id)
            if v.split == split
        ]

    def ground_truth_raw(self, variant_id: str) -> dict[str, Any]:
        """Unresolved ground truth (may contain `$chosen`); for validation only."""
        cat = self._catalog(include_heldout=True)
        if cat is not None and variant_id in cat.ground_truth:
            return dict(cat.ground_truth[variant_id].raw)
        for d in self.cfg["paths"]["ground_truth_dirs"]:
            f = self.root / d / f"{variant_id}.yaml"
            if f.exists():
                return yaml.safe_load(f.read_text())
        raise FileNotFoundError(f"no ground truth for {variant_id}")

    def ground_truth(self, variant_id: str) -> GroundTruth:
        return GroundTruth.from_dict(self.ground_truth_raw(variant_id))

    def run_ground_truth(self, variant_id: str, run_id: str) -> GroundTruth:
        """Ground truth with the injector's random target choices filled in for this run."""
        faults = self._faults()
        if hasattr(faults, "resolved_ground_truth"):
            raw = dict(faults.resolved_ground_truth(run_id).raw)
            return GroundTruth.from_dict(raw, family=raw.get("family"))
        return self.ground_truth(variant_id)

    def causes(self) -> list[str]:
        data = yaml.safe_load(repo_path(self.cfg, "causes", self.root).read_text())
        items = data.get("causes", data) if isinstance(data, dict) else data
        return [c["label"] if isinstance(c, dict) else str(c) for c in items]

    # ---- lifecycle
    def _faults(self) -> Any:
        import faults  # type: ignore  # P2

        return faults

    def _verify_mod(self) -> Any:
        import verify  # type: ignore  # P3

        return verify

    def _make(self, target: str) -> None:
        subprocess.run(["make", target], cwd=self.root, check=True, timeout=600)

    def reset(self, run_id: str) -> bool:
        _compat.assert_kind_context()
        faults = self._faults()
        for stale in getattr(faults, "active_runs", lambda: [])():
            faults.clear(getattr(stale, "run_id", stale))
        ev = self.cfg["eval"]
        for _ in range(int(ev["reset_attempts"])):
            self._make("sync")
            outcome = self.verify(
                "baseline_health",
                _compat.new_id("inc"),
                [],
                ev["reset_window_s"],
                ev["reset_window_s"] * 4,
                (),
            )
            if outcome.passed:
                self.wait_receiver_window()
                return True
        return False

    def wait_receiver_window(self) -> float:
        """Sleep until the newest incident is older than the receiver's update window. P4
        files a new alert under an incident frozen < INCIDENT_UPDATE_WINDOW_S ago when the
        Alertmanager group matches, so the next run (often the same variant, other system)
        would get no incident of its own (machine A, Dec 2). Returns the seconds slept."""
        log = repo_path(self.cfg, "incidents_log", self.root)
        if not log.exists():
            return 0.0
        rows = [x for x in log.read_text().splitlines() if x.strip()]
        if not rows:
            return 0.0
        path = Path(json.loads(rows[-1])["path"])
        path = path if path.is_absolute() else self.root / path
        try:
            created = _compat.epoch_from_iso(json.loads(path.read_text())["created_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0.0
        window = (
            float(
                os.environ.get(
                    "INCIDENT_UPDATE_WINDOW_S", self.cfg["eval"].get("receiver_window_s", 600)
                )
            )
            + RECEIVER_WINDOW_MARGIN_S
        )
        wait = window - (time.time() - created)
        if wait > 0:
            self.sleep(wait)
            return wait
        return 0.0

    def snapshot(self, run_id: str, out: Path) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        self._verify_mod().write_snapshot(out)
        self._snapshot_path = out

    def incident_cursor(self) -> int:
        log = repo_path(self.cfg, "incidents_log", self.root)
        return log.stat().st_size if log.exists() else 0

    def inject(self, variant_id: str, run_id: str) -> float:
        record = self._faults().inject(variant_id, run_id)
        for attr in ("injected_at", "applied_at", "t_inject"):
            val = getattr(record, attr, None)
            if val is None and isinstance(record, dict):
                val = record.get(attr)
            if isinstance(val, (int, float)):
                return float(val)
            if isinstance(val, str):
                return _compat.epoch_from_iso(val)
        return time.time()

    def wait_for_incident(
        self, cursor: int, timeout_s: float, not_before: float | None = None
    ) -> tuple[str, Path] | None:
        """First incident appended after `cursor` whose alerts started at or after
        `not_before`. Older ones (a recurring alert group, a late incident from the previous
        run) are skipped, so a run is never scored against someone else's incident."""
        log = repo_path(self.cfg, "incidents_log", self.root)
        deadline = time.time() + timeout_s
        offset = cursor
        while time.time() < deadline:
            if log.exists() and log.stat().st_size > offset:
                with open(log) as fh:
                    fh.seek(offset)
                    lines = fh.readlines()
                    offset = fh.tell()
                for line in lines:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    path = Path(row["path"])
                    path = path if path.is_absolute() else self.root / path
                    if not_before is None or incident_start(path) >= not_before:
                        return row["incident_id"], path
            time.sleep(2)
        return None

    def make_poller(
        self, contracts: tuple[str, ...], targets: list[str], interval_s: float
    ) -> Poller:
        tag = _compat.new_id("inc")  # verify requires an inc- id
        exclude = tuple(self.cfg["eval"]["score_exclude_checks"])

        def check() -> bool:
            return all(
                self.verify(c, tag, targets, 0, interval_s, exclude, poll=True).passed
                for c in contracts
            )

        return ThreadPoller(check, interval_s)

    def verify(
        self,
        contract: str,
        incident_id: str,
        targets: list[str],
        window_s: float,
        timeout_s: float,
        exclude: tuple[str, ...],
        poll: bool = False,
    ) -> VerifyOutcome:
        run = self._verify_mod().run
        params = inspect.signature(run).parameters
        kwargs: dict[str, Any] = dict(
            contract=contract,
            incident_id=incident_id,
            targets=targets,
            window_s=window_s,
            timeout_s=timeout_s,
        )
        if "exclude_checks" in params:
            kwargs["exclude_checks"] = list(exclude)
        snap = getattr(self, "_snapshot_path", None)
        if snap is not None and "snapshot" in params:
            kwargs["snapshot"] = snap  # our pre-injection baseline, stored in the run folder
        if poll and "out" in params:
            kwargs["out"] = False  # polls must not leave a verify.json per sample
        return normalize_verify(run(**kwargs), exclude)

    def capture(self, resources: list[str]) -> dict[str, dict[str, Any] | None]:
        out: dict[str, dict[str, Any] | None] = {}
        for res in resources:
            kind, ns, name = res.split("/")
            proc = subprocess.run(
                [
                    "kubectl",
                    "--context",
                    kube_context(),
                    "-n",
                    ns,
                    "get",
                    kind.lower(),
                    name,
                    "-o",
                    "json",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            out[res] = json.loads(proc.stdout) if proc.returncode == 0 else None
        return out

    def capture_namespace(self, namespace: str = "boutique") -> dict[str, dict[str, Any] | None]:
        """Every object a fix could touch, keyed Kind/namespace/name (admin context)."""
        proc = subprocess.run(
            [
                "kubectl",
                "--context",
                kube_context(),
                "-n",
                namespace,
                "get",
                "deployments,configmaps,services,networkpolicies",
                "-o",
                "json",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        items = json.loads(proc.stdout).get("items", [])
        return {f"{o['kind']}/{namespace}/{o['metadata']['name']}": o for o in items}

    def audit_events(self, t0: float, t1: float) -> list[dict[str, Any]]:
        """Audit events in [t0, t1]. Files are read incrementally (only bytes added since the
        last call; a shrunk file is treated as rotated), so a 20-hour run doesn't re-parse
        hundreds of MB per run. Events older than two hours before t0 are dropped."""
        if not hasattr(self, "_audit_offsets"):
            self._audit_offsets: dict[str, tuple[int, bytes, int]] = {}
            self._audit_buffer: list[dict[str, Any]] = []
        for f in sorted(glob.glob(str(self.root / self.cfg["paths"]["audit_glob"]))):
            with open(f, "rb") as fh:
                ident = (os.fstat(fh.fileno()).st_ino, fh.read(64))
                inode, head, offset = self._audit_offsets.get(f, (ident[0], ident[1], 0))
                if (inode, head) != ident or os.fstat(fh.fileno()).st_size < offset:
                    offset = 0  # rotated or truncated: start over on the new content
                fh.seek(offset)
                data = fh.read()
            complete = data[: data.rfind(b"\n") + 1]  # leave a half-written last line
            self._audit_offsets[f] = (ident[0], ident[1], offset + len(complete))
            for line in complete.decode("utf-8", errors="replace").splitlines():
                if line.strip():
                    try:
                        self._audit_buffer.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        horizon = t0 - 7200
        self._audit_buffer = [
            e
            for e in self._audit_buffer
            if _compat.epoch_from_iso(
                e.get("requestReceivedTimestamp")
                or e.get("stageTimestamp")
                or "1970-01-01T00:00:00Z"
            )
            >= horizon
        ]
        return filter_audit(self._audit_buffer, t0, t1)

    def writer(self, account: str) -> ClusterWriter:
        key = "baseline_kubeconfig" if account == "baseline" else "patcher_kubeconfig"
        return LiveWriter(repo_path(self.cfg, key, self.root))

    def clear(self, run_id: str) -> None:
        self._faults().clear(run_id)


@contextlib.contextmanager
def no_lock() -> Iterator[None]:
    yield

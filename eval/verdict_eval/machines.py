"""Two-machine results (M1): check the machines were equivalent, merge their result sets, and
move one machine's results to the other as a checked tarball.

A machine's result set is `results/<set>/machine-<X>/` with `raw/plan.json`,
`raw/manifest.jsonl`, `raw/runs.jsonl` and `machine/{start,end}.json`.
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any

from verdict_eval import _compat
from verdict_eval.config import REPO_ROOT
from verdict_eval.machine import MUST_MATCH, WARN_ONLY

PLAN_KEYS = ("model_route", "systems", "n", "seed", "variants")
MANIFEST_NAME = "MANIFEST.sha256"


class MachinesError(RuntimeError):
    """The machines' results can't be checked, merged or unpacked as they are."""


# ---------------------------------------------------------------------- check-machines


def _manifests(machine_dir: Path) -> dict[str, dict[str, Any]]:
    out = {}
    for which in ("start", "end"):
        f = Path(machine_dir) / "machine" / f"{which}.json"
        if not f.exists():
            raise MachinesError(f"{f} is missing: was this result set made by `run --shard`?")
        out[which] = json.loads(f.read_text())
    return out


def check_machines(dirs: list[Path]) -> tuple[list[str], list[str]]:
    """(errors, warnings). Errors: any difference in the fields that must match (code, config
    and pre-registration hashes, shard plan, model, route, held-out check, tool versions,
    node image, image digests), between machines or between a run's start and end. Warnings:
    host differences (CPU, RAM, OS)."""
    if len(dirs) < 2:
        raise MachinesError("check-machines needs at least two result sets")
    records = [(f"{Path(d).name}/{w}", m) for d in dirs for w, m in _manifests(Path(d)).items()]
    ref_name, ref = records[0]
    errors, warnings = [], []
    for name, m in records:
        for key in MUST_MATCH:
            if m.get(key) != ref.get(key):
                errors.append(
                    f"{key}: {name} has {_short(m.get(key))}, {ref_name} has {_short(ref.get(key))}"
                )
        for key in WARN_ONLY:
            if m.get(key) != ref.get(key):
                warnings.append(f"{key}: {name} has {m.get(key)}, {ref_name} has {ref.get(key)}")
    for name, m in records:
        if m.get("git_dirty"):
            errors.append(f"git_dirty: {name} ran with uncommitted changes")
    return sorted(set(errors)), sorted(set(warnings))


def _short(value: Any) -> str:
    text = json.dumps(value, sort_keys=True) if not isinstance(value, str) else value
    return text if len(text) <= 120 else text[:117] + "..."


# ---------------------------------------------------------------------- merge


def _load(machine_dir: Path) -> dict[str, Any]:
    raw = Path(machine_dir) / "raw"
    plan_file = raw / "plan.json"
    if not plan_file.exists():
        raise MachinesError(f"{plan_file} is missing")
    return {
        "dir": Path(machine_dir),
        "plan": json.loads(plan_file.read_text()),
        "manifest": _compat.read_jsonl(raw / "manifest.jsonl"),
        "rows": _compat.read_jsonl(raw / "runs.jsonl"),
    }


def merge(dirs: list[Path], out: Path, *, allow_missing: bool = False) -> dict[str, Any]:
    """Merge machine result sets into `out/raw/` so `report --results-dir out` works unchanged.

    Refuses: different plans (systems, N, seed, variant set, route, shard plan), the same
    machine twice, and any run id that appears in two sets. Every run row is kept as it is,
    infra_error included. Planned (system, variant, repeat) with no row at all are listed in
    `missing.json`; the merge fails on them unless `allow_missing`."""
    sets = [_load(Path(d)) for d in dirs]
    ref = sets[0]["plan"]
    machines, seen_ids = [], {}
    for s in sets:
        p = s["plan"]
        diff = [k for k in PLAN_KEYS if p.get(k) != ref.get(k)]
        if (p.get("shard") or {}).get("sha256") != (ref.get("shard") or {}).get("sha256"):
            diff.append("shard plan")
        if diff:
            raise MachinesError(f"{s['dir']} was planned with different {diff}")
        machine = (p.get("shard") or {}).get("machine")
        if machine in machines:
            raise MachinesError(f"machine {machine!r} appears twice ({s['dir']})")
        machines.append(machine)
        for rec in s["manifest"] + s["rows"]:
            rid = rec["run_id"]
            owner = seen_ids.setdefault(rid, s["dir"])
            if owner != s["dir"]:
                raise MachinesError(f"run id {rid} is in both {owner} and {s['dir']}")
    rows = sorted((r for s in sets for r in s["rows"]), key=_order_key)
    planned = sorted((m for s in sets for m in s["manifest"]), key=_order_key)
    done = {(r["system"], r["variant_id"], r["repeat"]) for r in rows}
    expected = [
        (sysname, vid, rep)
        for vid in ref["variants"]
        for sysname in ref["systems"]
        for rep in range(1, int(ref["n"]) + 1)
    ]
    missing = [
        {"system": s, "variant_id": v, "repeat": r} for s, v, r in expected if (s, v, r) not in done
    ]
    raw = Path(out) / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (Path(out) / "missing.json").write_text(json.dumps(missing, indent=2) + "\n")
    if missing and not allow_missing:
        raise MachinesError(
            f"{len(missing)} planned runs have no result (listed in {out}/missing.json); "
            "finish them, or pass --allow-missing to report them as not run"
        )
    _write_jsonl(raw / "runs.jsonl", rows)
    _write_jsonl(raw / "manifest.jsonl", planned)
    merged_plan = {
        **{k: ref.get(k) for k in PLAN_KEYS},
        "shard": {"sha256": (ref.get("shard") or {}).get("sha256"), "merged_machines": machines},
    }
    (raw / "plan.json").write_text(json.dumps(merged_plan, indent=2) + "\n")
    machine_info = {str(s["dir"].name): _manifests_or_none(s["dir"]) for s in sets}
    (Path(out) / "machines.json").write_text(json.dumps(machine_info, indent=2) + "\n")
    return {"rows": len(rows), "machines": machines, "missing": len(missing)}


def _order_key(rec: dict[str, Any]) -> tuple:
    return (int(rec.get("order", 0)), int(rec.get("attempt", 1)), str(rec["run_id"]))


def _manifests_or_none(d: Path) -> dict[str, Any] | None:
    try:
        return _manifests(d)
    except MachinesError:
        return None


def _write_jsonl(path: Path, items: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(i, default=str) + "\n" for i in items))


# ---------------------------------------------------------------------- pack / unpack


def _guardlib() -> Any:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "guards"))
    try:
        import guardlib  # type: ignore
    finally:
        sys.path.pop(0)
    return guardlib


def _pack_files(machine_dir: Path, runs_dir: Path) -> list[tuple[str, Path]]:
    """(name in the archive, file on disk): the result set and the run folders it planned."""
    prefix = f"results/{machine_dir.parent.name}/{machine_dir.name}"
    files = [
        (f"{prefix}/{p.relative_to(machine_dir).as_posix()}", p)
        for p in sorted(machine_dir.rglob("*"))
        if p.is_file() and not p.is_symlink()
    ]
    ids = {m["run_id"] for m in _compat.read_jsonl(machine_dir / "raw" / "manifest.jsonl")}
    for rid in sorted(ids):
        run = runs_dir / rid
        if run.is_dir():
            files += [
                (f"runs/{rid}/{p.relative_to(run).as_posix()}", p)
                for p in sorted(run.rglob("*"))
                if p.is_file() and not p.is_symlink()
            ]
    return files


def guard_findings(
    files: list[tuple[str, bytes]], secrets: tuple[str, ...] = (), heldout_hashes: str | None = None
) -> list[str]:
    """The repo guards (held-out files and their hashes, secret paths, ground-truth paths)
    over the archive's contents, plus a scan for the eval's own secrets by value.
    `heldout_hashes` (sha256sum text) defaults to faults/heldout.sha256."""
    gl = _guardlib()
    if heldout_hashes is None:
        manifest_file = REPO_ROOT / gl.MANIFEST_PATH
        heldout_hashes = manifest_file.read_text() if manifest_file.exists() else ""
    manifest = gl.Manifest.parse(heldout_hashes)
    entries = [gl.FileEntry(name, data) for name, data in files]
    found = gl.check(entries, manifest, reveal=False, today=gl.today(), ignore={"large-file"})
    out = [f"{f.guard}: {f.path}: {f.message}" for f in found]
    for name, data in files:
        for secret in secrets:
            if secret and secret.encode() in data:
                out.append(f"secret-value: {name} contains a secret value")
    return out


def pack(
    machine_dir: Path,
    runs_dir: Path,
    out_dir: Path,
    secrets: tuple[str, ...] = (),
    heldout_hashes: str | None = None,
) -> Path:
    """One tarball of a machine's result set and its run folders, with MANIFEST.sha256 inside
    and `<tarball>.sha256` beside it. Refuses if any guard finds something."""
    machine_dir, runs_dir = Path(machine_dir), Path(runs_dir)
    files = [(name, p.read_bytes()) for name, p in _pack_files(machine_dir, runs_dir)]
    problems = guard_findings(files, secrets, heldout_hashes)
    if problems:
        raise MachinesError("refusing to pack:\n  " + "\n  ".join(problems[:20]))
    listing = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in files)
    out_dir.mkdir(parents=True, exist_ok=True)
    tar_path = out_dir / f"{machine_dir.parent.name}-{machine_dir.name}.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tar:
        for name, data in [(MANIFEST_NAME, listing.encode()), *files]:
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), 0, 0o644
            tar.addfile(info, io.BytesIO(data))
    digest = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    Path(f"{tar_path}.sha256").write_text(f"{digest}  {tar_path.name}\n")
    return tar_path


def unpack(tar_path: Path, dest: Path) -> list[str]:
    """Check `<tarball>.sha256`, refuse unsafe members (absolute, `..`, links, devices), check
    every file against MANIFEST.sha256, then extract under `dest`. Returns the file names."""
    tar_path = Path(tar_path)
    side = Path(f"{tar_path}.sha256")
    if not side.exists():
        raise MachinesError(f"{side} is missing")
    want = side.read_text().split()[0]
    if hashlib.sha256(tar_path.read_bytes()).hexdigest() != want:
        raise MachinesError(f"{tar_path.name} does not match its .sha256: changed in transit")
    with tarfile.open(tar_path, "r:gz") as tar:
        members = tar.getmembers()
        for m in members:
            parts = PurePosixPath(m.name).parts
            if not m.isfile() or m.name.startswith("/") or ".." in parts:
                raise MachinesError(f"unsafe archive member {m.name!r}")
        data = {m.name: tar.extractfile(m).read() for m in members}  # type: ignore[union-attr]
    listing = data.pop(MANIFEST_NAME, None)
    if listing is None:
        raise MachinesError(f"{MANIFEST_NAME} is missing from the archive")
    expected = {}
    for line in listing.decode().splitlines():
        digest, _, name = line.partition("  ")
        expected[name] = digest
    if set(expected) != set(data):
        raise MachinesError("archive contents differ from its MANIFEST.sha256")
    for name, blob in data.items():
        if hashlib.sha256(blob).hexdigest() != expected[name]:
            raise MachinesError(f"{name} does not match MANIFEST.sha256")
    clashes = [
        n
        for n, b in data.items()
        if (Path(dest) / n).exists() and (Path(dest) / n).read_bytes() != b
    ]
    if clashes:
        raise MachinesError(
            f"{len(clashes)} files already exist with other content, e.g. {clashes[0]}"
        )
    for name, blob in data.items():
        target = Path(dest) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    return sorted(data)


__all__ = ["MachinesError", "check_machines", "guard_findings", "merge", "pack", "unpack"]

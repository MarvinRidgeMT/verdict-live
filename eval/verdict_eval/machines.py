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
from verdict_eval.machine import FIXTURE, MUST_MATCH, WARN_ONLY

PLAN_KEYS = ("model_route", "systems", "n", "seed", "variants")
MANIFEST_NAME = "MANIFEST.sha256"
ALLOWED_TOPS = ("results", "runs")  # the only places unpack may write


class MachinesError(RuntimeError):
    """The machines' results can't be checked, merged or unpacked as they are."""


# ---------------------------------------------------------------------- check-machines


def _manifests(machine_dir: Path) -> dict[str, dict[str, Any]]:
    """start, end and any resume-*.json manifests of a result set."""
    folder = Path(machine_dir) / "machine"
    out = {}
    for which in ("start", "end"):
        f = folder / f"{which}.json"
        if not f.exists():
            raise MachinesError(
                f"{f} is missing: was this result set made by `run`, and did it finish?"
            )
        out[which] = json.loads(f.read_text())
    for f in sorted(folder.glob("resume-*.json")):
        out[f.stem] = json.loads(f.read_text())
    return out


def _machine_label(machine_dir: Path) -> str | None:
    plan = Path(machine_dir) / "raw" / "plan.json"
    if not plan.exists():
        return None
    return (json.loads(plan.read_text()).get("shard") or {}).get("machine")


def _validity(name: str, m: dict[str, Any], allow_fixture: bool) -> list[str]:
    """Problems with one manifest on its own: equal-but-broken machines must not pass."""
    if m.get("mode") == FIXTURE or m.get("image_digests") == FIXTURE:
        return [] if allow_fixture else [f"{name}: a fixture run, not a real machine"]
    out = []
    if m.get("split") == "heldout" and m.get("heldout_check") != "ok":
        out.append(f"{name}: held-out check is {m.get('heldout_check')!r}, not 'ok'")
    for key in ("git_sha", "node_image", "model", "route"):
        if not m.get(key):
            out.append(f"{name}: {key} was not recorded (probe failed)")
    if not m.get("image_digests"):
        out.append(f"{name}: image digests were not recorded (probe failed)")
    missing_tools = sorted(k for k, v in (m.get("tools") or {}).items() if not v)
    if missing_tools or not m.get("tools"):
        out.append(f"{name}: tool versions not recorded: {missing_tools or 'all'}")
    return out


def check_machines(
    dirs: list[Path], accept: tuple[str, ...] = (), allow_fixture: bool = False
) -> tuple[list[str], list[str]]:
    """(errors, warnings).

    Errors: a manifest that is broken on its own (held-out check not ok, a probe that recorded
    nothing, a fixture run); the same machine twice or an unlabelled result set; any difference
    in the fields that must match, between machines or between a run's start, resumes and end.
    Warnings: host differences (CPU, RAM, OS), and differences in fields named in `accept`
    (a documented deviation, e.g. a re-lock after a Deviations entry)."""
    if len(dirs) < 2:
        raise MachinesError("check-machines needs at least two result sets")
    errors, warnings = [], []
    labels = [_machine_label(Path(d)) for d in dirs]
    if None in labels:
        errors.append("a result set has no shard machine label (was it run with --shard?)")
    dupes = sorted({x for x in labels if x is not None and labels.count(x) > 1})
    if dupes:
        errors.append(f"machine(s) {dupes} appear more than once")
    records = [(f"{Path(d).name}/{w}", m) for d in dirs for w, m in _manifests(Path(d)).items()]
    ref_name, ref = records[0]
    for name, m in records:
        errors += _validity(name, m, allow_fixture)
        for key in (*MUST_MATCH, *WARN_ONLY):
            if m.get(key) == ref.get(key):
                continue
            msg = f"{key}: {name} has {_short(m.get(key))}, {ref_name} has {_short(ref.get(key))}"
            (warnings if key in WARN_ONLY or key in accept else errors).append(msg)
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


def merge(
    dirs: list[Path],
    out: Path,
    *,
    allow_missing: bool = False,
    check: bool = True,
    accept: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Merge machine result sets into `out/raw/` so `report --results-dir out` works unchanged.

    Refuses: different plans (systems, N, seed, variant set, route, shard plan), the same
    machine twice, and any run id that appears in two sets. Every run row is kept as it is,
    infra_error included. Planned (system, variant, repeat) with no row at all are listed in
    `missing.json`; the merge fails on them unless `allow_missing`."""
    if check and len(dirs) > 1:
        errors, _ = check_machines([Path(d) for d in dirs], accept)
        if errors:
            raise MachinesError(
                "machines are not equivalent (run check-machines):\n  " + "\n  ".join(errors[:20])
            )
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
    # Planned runs whose every attempt was excluded (infra_error, usage limit after the cap):
    # present in the rows, but reported as not run.
    excluded = {
        k
        for k in done
        if all(
            r.get("scored") is False
            for r in rows
            if (r["system"], r["variant_id"], r["repeat"]) == k
        )
    }
    unresolved = [{"system": s, "variant_id": v, "repeat": r} for s, v, r in sorted(excluded)]
    raw = Path(out) / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (Path(out) / "missing.json").write_text(
        json.dumps({"missing": missing, "excluded_only": unresolved}, indent=2) + "\n"
    )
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
    return {
        "rows": len(rows),
        "machines": machines,
        "missing": len(missing),
        "excluded_only": len(unresolved),
    }


HEADLINE_ARM = ["baseline", "verdict"]
ABLATION_ARM = ["verdict_sie_off"]
SHARED_PLAN_KEYS = ("model_route", "seed", "variants")


def combine_arms(headline: Path, ablation: Path, out: Path) -> dict[str, Any]:
    """One rows file for the report: the headline arm (Verdict + baseline) followed by the
    SIE-off arm (Verdict only), as v1's results/raw/ was built (docs/results/README.md).

    Both arms must have been planned over the same variants, seed and model route; run ids may
    not repeat. The headline plan is kept as plan.json, with the ablation plan under
    "ablation", so the report and its numbers for Verdict and the baseline are unchanged."""
    h, a = _load(Path(headline)), _load(Path(ablation))
    if sorted(h["plan"].get("systems") or []) != HEADLINE_ARM:
        raise MachinesError(f"{headline} is not the headline arm (systems {HEADLINE_ARM})")
    if sorted(a["plan"].get("systems") or []) != ABLATION_ARM:
        raise MachinesError(f"{ablation} is not the SIE-off arm (systems {ABLATION_ARM})")
    diff = [k for k in SHARED_PLAN_KEYS if h["plan"].get(k) != a["plan"].get(k)]
    if diff:
        raise MachinesError(f"the two arms were planned with different {diff}")
    ids = {r["run_id"] for r in h["manifest"] + h["rows"]}
    dup = sorted({r["run_id"] for r in a["manifest"] + a["rows"]} & ids)
    if dup:
        raise MachinesError(f"run ids in both arms: {dup[:5]}")
    raw = Path(out) / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    _write_jsonl(raw / "runs.jsonl", h["rows"] + a["rows"])
    _write_jsonl(raw / "manifest.jsonl", h["manifest"] + a["manifest"])
    plan = {**h["plan"], "ablation": a["plan"]}
    (raw / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    return {"headline_rows": len(h["rows"]), "ablation_rows": len(a["rows"])}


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
    `heldout_hashes` (sha256sum text) defaults to faults/heldout.sha256; every later held-out
    set's hash file on disk (faults/heldout-v2.sha256) is checked too."""
    gl = _guardlib()
    manifests = gl.load_manifests(REPO_ROOT)
    if heldout_hashes is not None:
        manifests["v1"] = gl.Manifest.parse(heldout_hashes)
    entries = [gl.FileEntry(name, data) for name, data in files]
    found = gl.check(
        entries,
        manifests["v1"],
        reveal=False,
        today=gl.today(),
        ignore={"large-file"},
        manifests=manifests,
        revealed=frozenset(),
    )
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
            if m.name != MANIFEST_NAME and parts[0] not in ALLOWED_TOPS:
                raise MachinesError(f"unexpected archive member {m.name!r} (only results/, runs/)")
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
    root = Path(dest).resolve()
    for name, blob in data.items():
        target = (root / name).resolve()
        if not target.is_relative_to(root):
            raise MachinesError(f"{name} would land outside {root}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    return sorted(data)


__all__ = ["MachinesError", "check_machines", "guard_findings", "merge", "pack", "unpack"]

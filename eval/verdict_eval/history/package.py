"""history-<date>.tar.zst for handing the data to Abhinav.

The project runs on Python 3.12, whose tarfile cannot write zstd, so the tar
stream is piped through the `zstd` CLI (brew install zstd).
Unpack with: zstd -dc history-<date>.tar.zst | tar -xf -
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tarfile
from datetime import date
from pathlib import Path

from .config import TMP_SUFFIX

ZSTD_LEVEL = "-19"


# Files rewritten by validate/summary themselves; they don't count as data.
REPORT_FILES = frozenset({"validation.json", "summary.json", "summary.md", "README.md"})


def history_fingerprint(root: Path) -> str:
    """sha256 over every entry under root: type, path, and file bytes or symlink target.
    Reports and partials are excluded. validate stores it; package refuses (before and
    after archiving) if the data changed since."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if rel.as_posix() in REPORT_FILES or any(x.endswith(TMP_SUFFIX) for x in rel.parts):
            continue
        if path.is_symlink():
            digest.update(b"L" + rel.as_posix().encode() + b"\0" + os.readlink(path).encode())
        elif path.is_dir():
            digest.update(b"D" + rel.as_posix().encode())
        else:
            digest.update(b"F" + rel.as_posix().encode() + b"\0")
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def archive_name(day: date) -> str:
    return f"history-{day.isoformat()}.tar.zst"


def _skip_partials(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    return None if any(part.endswith(TMP_SUFFIX) for part in Path(info.name).parts) else info


def package_history(
    root: Path, dest_dir: Path, day: date, expect_fingerprint: str | None = None
) -> Path:
    if not root.is_dir():
        raise FileNotFoundError(f"no history at {root}")
    if dest_dir.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"--dest {dest_dir} is inside {root}; the archive would include itself")
    zstd = shutil.which("zstd")
    if zstd is None:
        raise FileNotFoundError("zstd is not installed (brew install zstd / apt install zstd)")
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / archive_name(day)
    if out.exists():
        raise FileExistsError(f"{out} already exists; move it away first")

    partial = out.with_name(out.name + ".partial")
    try:
        with subprocess.Popen(
            [zstd, "-q", "-f", "-T0", ZSTD_LEVEL, "-o", str(partial)], stdin=subprocess.PIPE
        ) as proc:
            assert proc.stdin is not None
            try:
                with tarfile.open(fileobj=proc.stdin, mode="w|") as tar:
                    tar.add(root, arcname="history", filter=_skip_partials)
            finally:
                proc.stdin.close()
        if proc.returncode != 0:
            raise RuntimeError(f"zstd exited with {proc.returncode}")
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    if expect_fingerprint is not None and history_fingerprint(root) != expect_fingerprint:
        partial.unlink(missing_ok=True)  # the history changed while we were archiving it
        raise RuntimeError(f"{root} changed while it was being packaged; try again")
    partial.replace(out)
    return out


def list_archive(path: Path) -> list[str]:
    """Member names of a .tar.zst (used by tests and to spot-check an archive)."""
    zstd = shutil.which("zstd")
    if zstd is None:
        raise FileNotFoundError("zstd is not installed (brew install zstd)")
    with subprocess.Popen([zstd, "-dc", str(path)], stdout=subprocess.PIPE) as proc:
        assert proc.stdout is not None
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            names = [m.name for m in tar]
    if proc.returncode != 0:
        raise RuntimeError(f"zstd -d exited with {proc.returncode}")
    return names

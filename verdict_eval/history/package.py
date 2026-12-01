"""history-<date>.tar.zst for handing the data to Abhinav."""

from __future__ import annotations

import tarfile
from datetime import date
from pathlib import Path

from .config import TMP_SUFFIX


def archive_name(day: date) -> str:
    return f"history-{day.isoformat()}.tar.zst"


def package_history(root: Path, dest_dir: Path, day: date) -> Path:
    if not root.is_dir():
        raise FileNotFoundError(f"no history at {root}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / archive_name(day)
    if out.exists():
        raise FileExistsError(f"{out} already exists; move it away first")

    def skip_partials(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        return None if any(part.endswith(TMP_SUFFIX) for part in Path(info.name).parts) else info

    tmp = out.with_name(out.name + ".partial")
    with tarfile.open(tmp, "w:zst") as tar:
        tar.add(root, arcname="history", filter=skip_partials)
    tmp.replace(out)
    return out

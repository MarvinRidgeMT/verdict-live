"""Minimal `.env` loader (KEY=VALUE lines) so keys kept in a gitignored .env also count.

Real environment variables always win over the file. Values are never printed.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from pathlib import Path


def parse_env_file(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :]
        key, _, value = stripped.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def merged_env(base: Mapping[str, str], env_path: Path) -> dict[str, str]:
    """Return a new mapping: .env values underneath, real environment on top."""
    from_file = parse_env_file(env_path.read_text()) if env_path.is_file() else {}
    return {**from_file, **dict(base)}


def load_into(environ: MutableMapping[str, str], env_path: Path = Path(".env")) -> None:
    """Fill in keys missing from `environ` from a .env file (used by the demo runner)."""
    for key, value in merged_env(environ, env_path).items():
        environ.setdefault(key, value)


def key_present(env: Mapping[str, str], name: str) -> bool:
    return bool(env.get(name, "").strip())

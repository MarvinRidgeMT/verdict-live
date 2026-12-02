"""Settings for the evidence package, read from the environment (and an optional `.env`).

VERDICT_SIE=off            every SIE call raises SieDisabled (rules-only ablation)
VERDICT_SIE_OFF=a,b        turn off single jobs, e.g. "classify,relex"
SIE_MAX_USD=15             estimated-spend ceiling across the ledger (SieBudgetExceeded)
VERDICT_SIE_CACHE=dir      cache + ledger directory (default <repo>/.cache/sie)
SIE_API_KEY                read by sie-sdk; loaded from <repo>/.env when not already set
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent
DEFAULT_MAX_USD = 15.0


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env reader: KEY=VALUE lines; never overrides variables already set."""
    path = path or REPO_ROOT / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    sie_on: bool
    jobs_off: frozenset[str]
    max_usd: float
    cache_dir: Path

    def job_enabled(self, job: str) -> bool:
        return self.sie_on and job not in self.jobs_off


def settings(environ: dict[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    off = {j.strip() for j in env.get("VERDICT_SIE_OFF", "").split(",") if j.strip()}
    try:
        max_usd = float(env.get("SIE_MAX_USD", DEFAULT_MAX_USD))
    except ValueError:
        max_usd = DEFAULT_MAX_USD
    cache_dir = Path(env.get("VERDICT_SIE_CACHE") or REPO_ROOT / ".cache" / "sie")
    return Settings(
        sie_on=env.get("VERDICT_SIE", "on").strip().lower() != "off",
        jobs_off=frozenset(off),
        max_usd=max_usd,
        cache_dir=cache_dir,
    )


@cache
def models() -> dict:
    return yaml.safe_load((PACKAGE_DIR / "models.yaml").read_text(encoding="utf-8"))["jobs"]


@cache
def prices() -> dict[str, float]:
    doc = yaml.safe_load((PACKAGE_DIR / "prices.yaml").read_text(encoding="utf-8"))
    return {k: float(v) for k, v in doc["usd_per_million_tokens"].items()}


@cache
def cause_labels() -> tuple[str, ...]:
    doc = yaml.safe_load((REPO_ROOT / "faults" / "causes.yaml").read_text(encoding="utf-8"))
    return tuple(c["label"] for c in doc["causes"])


@cache
def cause_descriptions() -> dict[str, str]:
    doc = yaml.safe_load((REPO_ROOT / "faults" / "causes.yaml").read_text(encoding="utf-8"))
    return {c["label"]: c["description"] for c in doc["causes"]}

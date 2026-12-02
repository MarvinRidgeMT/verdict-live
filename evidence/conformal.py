"""Split conformal cause sets with a finite-sample coverage guarantee.

Given calibration incidents (scores per "label@Kind/ns/name", true cause keys), pick q_hat so a
new incident's set contains every true cause with probability >= 1 - alpha, assuming the new
incident is exchangeable with the calibration ones (same score source, same fault mix).

  LAC  nonconformity = 1 - p(true)                 set = {k : 1 - p_k <= q_hat}
  APS  nonconformity = mass of keys ranked at or above the true one
       set = smallest top-ranked prefix with mass >= q_hat
  Two faults: the nonconformity is the max over the true keys, so covering means covering both.
  A set larger than MAX_SET, or an empty set, means "unknown": the agent escalates.

    cal = fit(examples, alpha=0.1, method="lac", score_source="tier1")
    save(cal)                       # evidence/calibration/conformal.json + .sha256 (frozen)
    predict(scores, cal).members    # tuple of keys, best first

Agent hook (agreed interface, docs/agent/tier1.md): agent/evidence.py re-exports agent_hook()
as `conformal_set(dict) -> set[str]` (attribute `calibrated_on_tier1`). agent_hook() returns None
until conformal.json holds a Tier 1 calibration, so the agent keeps its labelled stub until then.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from evidence import config

# The agent's Tier 1 cause sets use conformal.json, calibrated on Tier 1 probabilities from train
# runs (the file the pre-registration cites). conformal-evidence.json is calibrated on the evidence
# package's own cause scores: a different score source, so the agent never uses it.
CALIBRATION_PATH = config.PACKAGE_DIR / "calibration" / "conformal.json"
EVIDENCE_CALIBRATION_PATH = config.PACKAGE_DIR / "calibration" / "conformal-evidence.json"
MAX_SET = 3
METHODS = ("lac", "aps")


class CalibrationMissing(RuntimeError):
    pass


@dataclass(frozen=True)
class Example:
    scores: Mapping[str, float]
    truth: frozenset[str]
    group: str = ""  # variant or other exchangeability group, for reporting only


@dataclass(frozen=True)
class Calibration:
    method: str
    alpha: float
    q_hat: float
    n: int
    score_source: str  # "tier1" (agent probabilities) or "evidence" (cause_scores)
    created_at: str
    max_set: int = MAX_SET
    data_digest: str = ""
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def calibrated_on_tier1(self) -> bool:
        return self.score_source == "tier1"


@dataclass(frozen=True)
class Result:
    members: tuple[str, ...]
    status: str  # ok | empty | too_big
    coverage_level: float


def _ranked(scores: Mapping[str, float]) -> list[tuple[str, float]]:
    return sorted(((k, float(v)) for k, v in scores.items()), key=lambda kv: (-kv[1], kv[0]))


def _normalised(scores: Mapping[str, float]) -> dict[str, float]:
    total = sum(max(0.0, float(v)) for v in scores.values())
    return {k: max(0.0, float(v)) / total for k, v in scores.items()} if total > 0 else {}


def nonconformity(scores: Mapping[str, float], truth: Iterable[str], method: str) -> float:
    truth = list(truth)
    if not truth:
        raise ValueError("calibration example without a true cause")
    if method == "lac":
        return max(1.0 - float(scores.get(t, 0.0)) for t in truth)
    if method == "aps":
        probs = _normalised(scores)
        if not probs:
            return 1.0
        cum, at = 0.0, {}
        for k, v in _ranked(probs):
            cum += v
            at[k] = cum
        return max(at.get(t, 1.0) for t in truth)
    raise ValueError(f"unknown method {method!r}")


def quantile(values: list[float], alpha: float) -> float:
    """Finite-sample conformal quantile: the ceil((n+1)(1-alpha))-th smallest value."""
    n = len(values)
    if n == 0:
        raise ValueError("no calibration examples")
    rank = math.ceil((n + 1) * (1 - alpha))
    if rank > n:
        return math.inf  # too few examples for this alpha: every set is "everything"
    return sorted(values)[rank - 1]


def digest(examples: Iterable[Example]) -> str:
    blob = json.dumps(
        [[sorted(e.scores.items()), sorted(e.truth)] for e in examples], separators=(",", ":")
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def fit(
    examples: list[Example],
    *,
    alpha: float = 0.1,
    method: str = "lac",
    score_source: str = "evidence",
    max_set: int = MAX_SET,
    notes: dict[str, Any] | None = None,
) -> Calibration:
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}")
    scores = [nonconformity(e.scores, e.truth, method) for e in examples]
    q = quantile(scores, alpha)
    return Calibration(
        method=method,
        alpha=alpha,
        q_hat=q,
        n=len(examples),
        score_source=score_source,
        created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        max_set=max_set,
        data_digest=digest(examples),
        notes=dict(notes or {}),
    )


def predict(scores: Mapping[str, float], cal: Calibration) -> Result:
    level = 1 - cal.alpha
    if math.isinf(cal.q_hat):
        return Result((), "too_big", level)
    if cal.method == "lac":
        members = tuple(k for k, v in _ranked(scores) if 1.0 - v <= cal.q_hat + 1e-12)
    else:
        probs, cum, chosen = _normalised(scores), 0.0, []
        for k, v in _ranked(probs):
            chosen.append(k)
            cum += v
            if cum >= cal.q_hat - 1e-12:
                break
        members = tuple(chosen)
    if not members:
        return Result((), "empty", level)
    if len(members) > cal.max_set:
        return Result((), "too_big", level)
    return Result(members, "ok", level)


def covered(scores: Mapping[str, float], truth: Iterable[str], cal: Calibration) -> bool:
    r = predict(scores, cal)
    return r.status == "ok" and set(truth) <= set(r.members)


def report(examples: list[Example], cal: Calibration) -> dict[str, Any]:
    results = [predict(e.scores, cal) for e in examples]
    cov = [
        r.status == "ok" and set(e.truth) <= set(r.members)
        for e, r in zip(examples, results, strict=True)
    ]
    sizes = [len(r.members) for r in results if r.status == "ok"]
    n = len(examples)
    return {
        "n": n,
        "target": 1 - cal.alpha,
        "coverage": round(sum(cov) / n, 4) if n else None,
        "unknown_rate": round(sum(r.status != "ok" for r in results) / n, 4) if n else None,
        "mean_set_size": round(sum(sizes) / len(sizes), 3) if sizes else None,
        "singletons": sum(s == 1 for s in sizes),
    }


# --- files ----------------------------------------------------------------------------------


def _canonical(cal: Calibration) -> str:
    d = asdict(cal)
    if math.isinf(d["q_hat"]):
        d["q_hat"] = "inf"
    return json.dumps(d, sort_keys=True, indent=1) + "\n"


def save(cal: Calibration, path: Path = CALIBRATION_PATH) -> str:
    """Write the calibration and its sha256 (path + '.sha256'). Returns the hash, which the
    pre-registration cites so the file can't change after the held-out run starts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = _canonical(cal)
    path.write_text(text, encoding="utf-8")
    h = hashlib.sha256(text.encode("utf-8")).hexdigest()
    path.with_name(path.name + ".sha256").write_text(f"{h}  {path.name}\n", encoding="utf-8")
    return h


def load(path: Path = CALIBRATION_PATH, *, verify: bool = True) -> Calibration:
    if not path.is_file():
        raise CalibrationMissing(f"no calibration at {path}; run `make evidence-calibrate`")
    text = path.read_text(encoding="utf-8")
    if verify:
        sha = path.with_name(path.name + ".sha256")
        want = sha.read_text(encoding="utf-8").split()[0] if sha.is_file() else None
        got = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if want != got:
            raise CalibrationMissing(f"{path} does not match its .sha256 (edited after freeze?)")
    d = json.loads(text)
    if d["q_hat"] == "inf":
        d["q_hat"] = math.inf
    return Calibration(**d)


def conformal_set(scores: dict[str, float]) -> set[str]:
    """Agent interface. Raises CalibrationMissing without a frozen calibration; returns an
    empty set (ask a human) when the set is empty or larger than MAX_SET."""
    cal = load()
    return set(predict(scores, cal).members)


conformal_set.calibrated_on_tier1 = False  # type: ignore[attr-defined]


def agent_hook(path: Path = CALIBRATION_PATH) -> Callable[[dict[str, float]], set[str]] | None:
    """What agent/evidence.py re-exports as `conformal_set`: None until a frozen calibration on
    Tier 1 probabilities exists (a q_hat fit on another score source would void the guarantee)."""
    try:
        cal = load(path)
    except CalibrationMissing:
        return None
    if not cal.calibrated_on_tier1:
        return None

    def hook(scores: dict[str, float]) -> set[str]:
        return set(predict(scores, cal).members)

    hook.calibrated_on_tier1 = cal.calibrated_on_tier1  # type: ignore[attr-defined]
    hook.calibration = cal  # type: ignore[attr-defined]
    return hook

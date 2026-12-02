"""Cause scores per (cause label, target Deployment): softmax regression over target signals.

One softmax per target over the cause labels plus "none" (this target is not a cause). Without
a fitted model (evidence/calibration/cause_model.json) a hand-set prior is used, documented in
PRIOR below; the fitted model starts from the prior and is fit with L2 toward it, so a small
training set refines it instead of replacing it. Fit with leave-one-variant-out (LOVO) so the
held-out scores used for conformal calibration never saw their own variant.

    scores = score_targets(signals)
    # {"memory_limit_too_low@Deployment/boutique/cartservice": 0.91, ...}
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from evidence import config
from evidence.features import FEATURES, TargetSignals
from evidence.graph import NAMESPACE

MODEL_PATH = config.PACKAGE_DIR / "calibration" / "cause_model.json"
NONE = "none"


def classes() -> list[str]:
    return [c for c in config.cause_labels() if c != "unknown"] + [NONE]


# Hand-set prior: feature -> weight per cause. Read as "this signal points at this cause".
PRIOR: dict[str, dict[str, float]] = {
    "memory_limit_too_low": {"oom": 6.0, "restarts": 1.5, "commit_touched": 1.0},
    "cpu_limit_too_low": {
        "latency_alert": 1.5,
        "timeout_to": 1.0,
        "commit_touched": 1.0,
        "quiet": 0.5,
    },
    "missing_env_var": {"missing_env_log": 5.0, "crashloop": 1.5, "commit_touched": 1.0},
    "wrong_env_value": {
        "bad_value_log": 2.0,
        "conn_err_from": 2.0,
        "commit_touched": 1.5,
        "crashloop": 0.5,
    },
    "probe_misconfigured": {
        "probe_failed": 4.0,
        "liveness_kill": 2.0,
        "not_ready": 1.0,
        "commit_touched": 1.0,
    },
    "bad_image_tag": {"image_pull": 6.0, "commit_touched": 1.0},
    "unschedulable_resources": {"pending": 6.0, "commit_touched": 1.0},
    "rollout_strategy_blocks": {"commit_touched": 2.0, "quiet": 0.5},
    "networkpolicy_blocks_dependency": {
        "conn_err_to": 1.5,
        "timeout_to": 2.0,
        "commit_networkpolicy": 3.0,
        "upstream_errors": 1.0,
    },
    "injected_latency": {
        "latency_alert": 2.0,
        "timeout_to": 2.0,
        "upstream_errors": 1.0,
        "commit_touched": 1.5,
    },
    "configmap_value_wrong": {"commit_configmap": 3.0, "bad_value_log": 1.5, "restarts": 0.5},
    "service_selector_mismatch": {"conn_err_to": 3.0, "commit_touched": 1.5, "quiet": 1.0},
    "benign_noise": {"error_lines": 1.0, "quiet": 1.5, "alerting": 0.5},
    NONE: {"quiet": 1.0},
}
PRIOR_BIAS: dict[str, float] = {NONE: 3.0, "benign_noise": -0.5}


def prior_weights() -> tuple[np.ndarray, np.ndarray]:
    cls = classes()
    w = np.zeros((len(cls), len(FEATURES)))
    b = np.full(len(cls), -1.0)
    for i, c in enumerate(cls):
        for f, v in PRIOR.get(c, {}).items():
            w[i, FEATURES.index(f)] = v
        b[i] = PRIOR_BIAS.get(c, -1.0)
    return w, b


def _softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max(axis=-1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=-1, keepdims=True)


class CauseModel:
    def __init__(self, w: np.ndarray, b: np.ndarray, source: str, meta: dict[str, Any]) -> None:
        self.w, self.b, self.source, self.meta = w, b, source, meta

    @classmethod
    def prior(cls) -> CauseModel:
        w, b = prior_weights()
        return cls(w, b, "prior", {})

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> CauseModel:
        if not path.is_file():
            return cls.prior()
        d = json.loads(path.read_text(encoding="utf-8"))
        if d.get("features") != list(FEATURES) or d.get("classes") != classes():
            return cls.prior()  # stale model: features or labels changed since it was fit
        return cls(np.array(d["w"]), np.array(d["b"]), "fitted", d.get("meta", {}))

    def save(self, path: Path = MODEL_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "features": list(FEATURES),
                    "classes": classes(),
                    "w": self.w.round(6).tolist(),
                    "b": self.b.round(6).tolist(),
                    "meta": self.meta,
                },
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )

    def proba(self, x: np.ndarray) -> np.ndarray:
        return _softmax(x @ self.w.T + self.b)


def fit(
    x: np.ndarray,
    y: Sequence[int],
    *,
    l2: float = 1.0,
    steps: int = 600,
    lr: float = 0.3,
    sample_weight: np.ndarray | None = None,
) -> CauseModel:
    """Softmax regression with L2 pulling weights toward the prior (full-batch gradient)."""
    w0, b0 = prior_weights()
    w, b = w0.copy(), b0.copy()
    n, k = len(y), w.shape[0]
    onehot = np.zeros((n, k))
    onehot[np.arange(n), list(y)] = 1.0
    sw = np.ones(n) if sample_weight is None else np.asarray(sample_weight, float)
    sw = sw / sw.sum()
    for _ in range(steps):
        p = _softmax(x @ w.T + b)
        g = (p - onehot) * sw[:, None]
        w -= lr * (g.T @ x + l2 / max(n, 1) * (w - w0))
        b -= lr * g.sum(axis=0)
    return CauseModel(w, b, "fitted", {"n": n, "l2": l2, "steps": steps})


def target_key(label: str, service: str) -> str:
    return f"{label}@Deployment/{NAMESPACE}/{service}"


def score_targets(
    signals: Mapping[str, TargetSignals], model: CauseModel | None = None, top: int = 12
) -> dict[str, float]:
    """{"label@Deployment/ns/svc": P(label | target)} for the top entries across targets.
    The incident-level 'benign' option is one key, benign_noise@<most alerting target>."""
    model = model or CauseModel.load()
    if not signals:
        return {}
    names = list(signals)
    x = np.array([signals[s].vector() for s in names])
    p = model.proba(x)
    cls = classes()
    out: dict[str, float] = {}
    for i, svc in enumerate(names):
        for j, c in enumerate(cls):
            if c != NONE:
                out[target_key(c, svc)] = float(p[i, j])
    ranked = sorted(out.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
    return {k: round(v, 6) for k, v in ranked}


def target_of(key: str) -> tuple[str, str]:
    label, _, target = key.partition("@")
    return label, target

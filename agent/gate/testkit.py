"""Test helpers for agent/gate (kept out of tests/ so test modules can import them,
like verdict_common/audit_testkit.py). Never imported by runtime code."""

from __future__ import annotations

import subprocess
from pathlib import Path

CART = "platform/manifests/boutique/cartservice.yaml"
FRONTEND = "platform/manifests/boutique/frontend.yaml"
INC = "inc-0123456789ab"
EV = "ev-aaaaaaaaaaaa"

EditMap = dict[str, tuple[str, str]]
RAISE_CART_MEMORY: EditMap = {CART: ("memory: 256Mi", "memory: 384Mi")}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def make_diff(repo: Path, edits: EditMap) -> str:
    """Apply text replacements to files, return `git diff`, restore the clean tree."""
    for rel, (old, new) in edits.items():
        path = repo / rel
        text = path.read_text()
        assert old in text, f"{old!r} not in {rel}"
        path.write_text(text.replace(old, new, 1))
    diff = git(repo, "diff")
    git(repo, "checkout", "--", ".")
    return diff


def cart_objects(memory: str = "384Mi", replicas: int = 2) -> tuple[dict, dict]:
    """(before, after) cartservice Deployment dicts for offline preview tests (no kustomize)."""

    def dep(mem: str) -> dict:
        return {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "cartservice", "namespace": "boutique"},
            "spec": {
                "replicas": replicas,
                "selector": {"matchLabels": {"app": "cartservice"}},
                "template": {
                    "metadata": {"labels": {"app": "cartservice"}},
                    "spec": {
                        "containers": [
                            {
                                "name": "server",
                                "image": "cartservice:v0.10.7",
                                "env": [{"name": "REDIS_PASSWORD", "value": "old-pw"}],
                                "resources": {"limits": {"memory": mem}},
                            }
                        ]
                    },
                },
            },
        }

    return dep("256Mi"), dep(memory)


def cart_analysis(memory: str = "384Mi"):
    """An Analysis of the cart memory raise, built from dicts (offline)."""
    from agent.gate.analysis import Analysis, ObjChange

    before, after = cart_objects(memory)
    key = ("Deployment", "boutique", "cartservice")
    service = {
        "kind": "Service",
        "metadata": {"name": "cartservice", "namespace": "boutique"},
        "spec": {"selector": {"app": "cartservice"}},
    }
    objects = {key: after, ("Service", "boutique", "cartservice"): service}
    return Analysis("patch", "a" * 40, (ObjChange(key, "modify", before, after),), objects=objects)


def sample_preview(memory: str = "384Mi") -> dict:
    """A sealed preview of the cart memory raise, dry run accepted."""
    from agent.gate import preview

    label = "Deployment/boutique/cartservice"
    return preview.build(
        cart_analysis(memory), {label: {"verdict": "accepted", "detail": "accepted"}}
    )

"""Test doubles for the fault suite: an in-memory cluster, a platform adapter and spec builders.

Lives in the package (not in faults/tests/) so test modules can import it under pytest's
importlib mode. Nothing here touches a real cluster.

FakePlatform.sync() behaves like P1's server-side apply: every object in the worktree's
platform/manifests replaces the live object of the same kind/namespace/name and gets the
`verdict/commit` annotation. Objects not in Git are left alone (no prune), like the real sync.
"""

from __future__ import annotations

import contextlib
import copy
import os
import random
import shutil
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from faults.catalog import Catalog, load_catalog
from faults.gitrepo import Git
from faults.model import Target, Variant, parse_variant
from faults.ops import apply_ops

FIXTURE_MANIFESTS = Path(__file__).parent / "tests" / "fixtures" / "manifests"


def _ref(kind: str, ns: str, name: str) -> str:
    return f"{kind}/{ns}/{name}"


class FakeKube:
    def __init__(self) -> None:
        self.objects: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, Any]] = []

    def put(self, doc: dict[str, Any]) -> None:
        meta = doc["metadata"]
        self.objects[_ref(doc["kind"], meta.get("namespace", "boutique"), meta["name"])] = (
            copy.deepcopy(doc)
        )

    def get(self, target: Target) -> dict[str, Any] | None:
        obj = self.objects.get(target.ref)
        return copy.deepcopy(obj) if obj is not None else None

    def patch_json(self, target: Target, ops: list[dict[str, Any]]) -> None:
        self.calls.append(("patch", (target.ref, copy.deepcopy(ops))))
        apply_ops(self.objects[target.ref], ops)

    def create(self, doc: dict[str, Any]) -> None:
        self.calls.append(("create", copy.deepcopy(doc)))
        ref = _ref(doc["kind"], doc["metadata"]["namespace"], doc["metadata"]["name"])
        if ref in self.objects:
            raise RuntimeError(f"{ref} already exists")
        self.put(doc)

    def replace(self, doc: dict[str, Any]) -> None:
        self.calls.append(("replace", copy.deepcopy(doc)))
        self.put(doc)

    def delete(self, target: Target) -> None:
        self.calls.append(("delete", target.ref))
        self.objects.pop(target.ref, None)

    def rollout_restart(self, target: Target) -> None:
        self.calls.append(("restart", target.ref))
        tmpl = self.objects[target.ref]["spec"]["template"]
        tmpl.setdefault("metadata", {}).setdefault("annotations", {})[
            "kubectl.kubernetes.io/restartedAt"
        ] = "2026-11-30T12:00:00Z"


class FakePlatform:
    def __init__(self, repo: Path, seed: int = 7) -> None:
        self.repo = repo
        self.git = Git(repo)
        self.kube = FakeKube()
        self.rng = random.Random(seed)
        self.healthy = True
        self.sync_ok = True
        # Off by default so family tests see only their own commit; engine/leak tests opt in.
        self.background_commits = (0, 0)
        self.sleeps: list[float] = []
        self.syncs: list[str] = []
        self.runlogs: list[dict[str, Any]] = []
        self.lock_depth = 0
        self._now = datetime.now(UTC)  # after the base commit, like a real run

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        self.lock_depth += 1
        try:
            yield
        finally:
            self.lock_depth -= 1

    def cluster_healthy(self) -> bool:
        return self.healthy

    def sync(self, worktree: Path) -> bool:
        assert self.lock_depth > 0, "sync must run under the cluster lock"
        if not self.sync_ok:
            return False
        sha = self.git.head(cwd=worktree)
        self.syncs.append(sha)
        for path in sorted((worktree / "platform" / "manifests").rglob("*.yaml")):
            if path.name == "kustomization.yaml":
                continue
            for doc in yaml.safe_load_all(path.read_text()):
                if not doc:
                    continue
                doc.setdefault("metadata", {}).setdefault("namespace", "boutique")
                doc["metadata"].setdefault("annotations", {})["verdict/commit"] = sha
                self.kube.put(doc)
        return True

    def baseline(self) -> FakePlatform:
        """Bring the fake cluster to the Git state, as `make cluster-up` would."""
        self.lock_depth += 1
        self.sync(self.repo)
        self.lock_depth -= 1
        self.syncs.clear()
        return self

    def new_run_id(self) -> str:
        return f"run-{self.rng.getrandbits(48):012x}"

    def runlog(self, run_id: str, tool: str, ok: bool, latency_ms: int, summary: str) -> None:
        self.runlogs.append({"run_id": run_id, "tool": tool, "ok": ok, "summary": summary})

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self._now += timedelta(seconds=seconds)

    def now(self) -> datetime:
        self._now += timedelta(milliseconds=250)
        return self._now


def _git(repo: Path, *args: str) -> str:
    # The base commit is days old, as in a real repo, so background history has room.
    stamp = (datetime.now(UTC) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S%z")
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": stamp,
        "GIT_COMMITTER_DATE": stamp,
        "GIT_AUTHOR_NAME": "Setup",
        "GIT_AUTHOR_EMAIL": "setup@shop.example.com",
        "GIT_COMMITTER_NAME": "Setup",
        "GIT_COMMITTER_EMAIL": "setup@shop.example.com",
    }
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def make_repo(root: Path) -> Path:
    """A throwaway git repo holding the fixture manifests under platform/manifests."""
    shutil.copytree(FIXTURE_MANIFESTS, root / "platform" / "manifests")
    (root / ".gitignore").write_text(".worktrees/\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "add boutique manifests")
    return root


def git_log(repo: Path, rev: str) -> list[dict[str, str]]:
    out = _git(repo, "log", "--format=%H%x1f%an <%ae>%x1f%s", rev)
    keys = ("sha", "author", "message")
    return [dict(zip(keys, line.split("\x1f"), strict=True)) for line in out.splitlines()]


def variant(**overrides: Any) -> Variant:
    raw: dict[str, Any] = {
        "id": "v-sample",
        "family": "oom",
        "split": "train",
        "method": "commit",
        "targets": [
            {
                "kind": "Deployment",
                "namespace": "boutique",
                "name": "cartservice",
                "container": "server",
            }
        ],
        "params": {"memory_limit": "48Mi"},
        "onset_delay_s": [0, 0],
        "decoy_commit": False,
        "distractor": None,
        "expected_alerts": ["ContainerOOMKilled"],
        "timeout_s": 600,
    }
    raw.update(overrides)
    return parse_variant(raw, "sample")


def catalog_with(*variants: Variant) -> Catalog:
    base = load_catalog(include_heldout=False)
    return Catalog(
        causes=base.causes,
        causes_version=base.causes_version,
        fix_classes=base.fix_classes,
        stories=base.stories,
        variants={v.id: v for v in variants},
        ground_truth={},
    )

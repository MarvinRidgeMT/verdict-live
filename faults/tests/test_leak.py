"""Leak test: everything a run exposes must be free of the fault vocabulary, variant ids and cause
labels: commit messages and authors, branch names, the YAML of every object we touched or created,
kubectl patch bodies, and run-log summaries. The private record in faults/.runs/ is the only place
allowed to name the variant."""

from __future__ import annotations

import json

import pytest
import yaml

from faults.authors import AUTHORS, message_pools, render_message
from faults.catalog import load_catalog
from faults.engine import inject
from faults.testing import git_log
from faults.vocab import find_leaks

CATALOG = load_catalog()
# Held-out variants too when their files are on this machine (never in CI).
VARIANT_IDS = [v.id for v in CATALOG.select()]
FORBIDDEN = sorted(set(CATALOG.variants) | set(CATALOG.causes))
SERVICES = (
    "adservice",
    "cartservice",
    "checkoutservice",
    "currencyservice",
    "emailservice",
    "frontend",
    "paymentservice",
    "productcatalogservice",
    "recommendationservice",
    "redis-cart",
    "shippingservice",
)


def _assert_clean(text: str, where: str) -> None:
    hits = find_leaks(text, FORBIDDEN)
    assert hits == [], f"{where} leaks {hits}: {text[:300]}"


def test_baseline_fixture_manifests_are_clean(platform):
    for ref, obj in platform.kube.objects.items():
        _assert_clean(yaml.safe_dump(obj), ref)


def test_every_message_template_is_clean_for_every_service():
    import random

    rng = random.Random(0)
    for kind, templates in message_pools().items():
        for template in templates:
            for svc in SERVICES:
                text = template.format_map(
                    _Default(
                        svc=svc, value="64Mi", tag="v0.10.7", dep="redis-cart", env="REDIS_ADDR"
                    )
                )
                _assert_clean(text, f"template {kind!r}")
        _assert_clean(render_message(kind, {"svc": "cartservice"}, rng), kind)
    for a in AUTHORS:
        _assert_clean(a.ident, "author")


class _Default(dict):
    def __missing__(self, key: str) -> str:
        return "x"


@pytest.mark.parametrize("variant_id", VARIANT_IDS)
def test_injection_exposes_nothing(variant_id, platform, runs_dir):
    platform.background_commits = (5, 15)  # scan background history too
    rec = inject(variant_id, platform=platform, catalog=CATALOG, runs_dir=runs_dir)
    _assert_clean(rec.branch, "branch name")
    for entry in git_log(platform.repo, rec.branch):
        _assert_clean(entry["message"] + " " + entry["author"], "commit")
    for commit in rec.commits:  # what each commit adds to the files, not just its message
        diff = platform.git.run("show", "--format=", "--unified=0", commit["sha"])
        added = "\n".join(
            line[1:]
            for line in diff.splitlines()
            if line.startswith("+") and not line.startswith("+++")
        )
        _assert_clean(added, f"diff of {commit['role']} commit")
    touched = {
        f"{s['target']['kind']}/{s['target']['namespace']}/{s['target']['name']}"
        for s in rec.snapshots
    }
    for ref in touched:
        obj = platform.kube.objects.get(ref)
        if obj is not None:
            _assert_clean(yaml.safe_dump(obj), f"live {ref}")
            annotations = obj["metadata"].get("annotations") or {}
            assert set(annotations) <= {"verdict/commit"}, f"{ref} got annotations {annotations}"
            labels = obj["metadata"].get("labels") or {}
            assert all(not find_leaks(f"{k} {v}", FORBIDDEN) for k, v in labels.items())
    for kind, payload in platform.kube.calls:
        _assert_clean(json.dumps(payload), f"kubectl {kind}")
    for line in platform.runlogs:
        _assert_clean(json.dumps({k: v for k, v in line.items() if k != "run_id"}), "runlog")

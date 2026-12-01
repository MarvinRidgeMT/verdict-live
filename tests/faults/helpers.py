"""Helpers to build variants and catalogs in tests without touching the real suite files."""

from __future__ import annotations

from typing import Any

from faults.catalog import Catalog, load_catalog
from faults.model import Variant, parse_variant


def variant(**overrides: Any) -> Variant:
    raw: dict[str, Any] = {
        "id": "v-test", "family": "oom", "split": "train", "method": "commit",
        "targets": [{"kind": "Deployment", "namespace": "boutique", "name": "cartservice",
                     "container": "server"}],
        "params": {"memory_limit": "48Mi"}, "onset_delay_s": [0, 0], "decoy_commit": False,
        "distractor": None, "expected_alerts": ["ContainerOOMKilled"], "timeout_s": 600,
    }
    raw.update(overrides)
    return parse_variant(raw, "test")


def catalog_with(*variants: Variant) -> Catalog:
    base = load_catalog(include_heldout=False)
    return Catalog(causes=base.causes, causes_version=base.causes_version,
                   fix_classes=base.fix_classes, stories=base.stories,
                   variants={v.id: v for v in variants}, ground_truth={})

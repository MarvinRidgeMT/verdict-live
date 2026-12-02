"""verify renders what `make sync` applies (P1's sync_transform), byte for byte."""

from __future__ import annotations

import copy
import hashlib
import json

import pytest

from verify import sync_compat

DOCS = [
    {
        "kind": "ConfigMap",
        "metadata": {"name": "cart-cfg", "namespace": "boutique"},
        "data": {"REDIS_ADDR": "redis-cart:6379"},
    },
    {
        "kind": "Deployment",
        "metadata": {"name": "cartservice", "namespace": "boutique"},
        "spec": {
            "template": {
                "metadata": {"labels": {"app": "cartservice"}},
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "env": [
                                {
                                    "name": "REDIS_ADDR",
                                    "valueFrom": {
                                        "configMapKeyRef": {"name": "cart-cfg", "key": "REDIS_ADDR"}
                                    },
                                }
                            ],
                        }
                    ]
                },
            }
        },
    },
    {
        "kind": "Deployment",
        "metadata": {"name": "frontend", "namespace": "boutique"},
        "spec": {"template": {"metadata": {}, "spec": {"containers": [{"name": "server"}]}}},
    },
]


def test_fallback_hash_matches_the_documented_algorithm():
    out = sync_compat.add_config_hashes_fallback(copy.deepcopy(DOCS))
    payload = json.dumps(
        [["cart-cfg", {"data": {"REDIS_ADDR": "redis-cart:6379"}, "binaryData": {}}]],
        sort_keys=True,
    )
    expected = hashlib.sha256(payload.encode()).hexdigest()[:16]
    annotations = out[1]["spec"]["template"]["metadata"]["annotations"]
    assert annotations == {"verdict/config-hash": expected}
    assert "annotations" not in out[2]["spec"]["template"]["metadata"]  # reads no ConfigMap


def test_fallback_does_not_mutate_its_input():
    docs = copy.deepcopy(DOCS)
    sync_compat.add_config_hashes_fallback(docs)
    assert docs == DOCS


@pytest.mark.skipif(
    sync_compat.upstream_path() is None, reason="P1's scripts/sync_transform.py not merged here yet"
)
def test_fallback_agrees_with_p1_sync_transform():
    upstream = sync_compat._upstream()
    assert upstream(copy.deepcopy(DOCS)) == sync_compat.add_config_hashes_fallback(
        copy.deepcopy(DOCS)
    )

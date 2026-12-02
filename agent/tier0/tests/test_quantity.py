import math

import pytest

from agent.tier0.quantity import QuantityError, to_bytes, to_mi_ceil

MI = 1024 * 1024


@pytest.mark.parametrize(
    "q,expected",
    [
        ("24Mi", 24 * MI),
        ("1Gi", 1024 * MI),
        ("512Ki", 512 * 1024),
        ("512M", 512_000_000),
        ("1G", 10**9),
        ("100000", 100_000),
        ("1.5Gi", 1536 * MI),
        ("0", 0),
    ],
)
def test_to_bytes(q, expected):
    assert to_bytes(q) == expected


@pytest.mark.parametrize("q", ["", "abc", "-1Mi", "12Xi", "1e3", "NaN"])
def test_to_bytes_rejects_garbage(q):
    with pytest.raises(QuantityError):
        to_bytes(q)


def test_to_mi_ceil_rounds_up_to_whole_mi():
    assert to_mi_ceil(37748736) == "36Mi"
    assert to_mi_ceil(37748737) == "37Mi"
    assert to_mi_ceil(512_000_000) == "489Mi"


def test_to_mi_ceil_rejects_non_finite():
    for v in (math.nan, math.inf, -1):
        with pytest.raises(QuantityError):
            to_mi_ceil(v)

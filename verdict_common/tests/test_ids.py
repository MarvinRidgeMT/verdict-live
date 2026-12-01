import re

import pytest

from verdict_common.ids import is_valid_id, new_id


def test_shape() -> None:
    value = new_id("inc")
    assert re.fullmatch(r"inc-[0-9a-f]{12}", value)
    assert is_valid_id(value)


def test_unique_across_10k_calls() -> None:
    ids = [new_id("ev") for _ in range(10_000)]
    assert len(set(ids)) == len(ids)


@pytest.mark.parametrize("prefix", ["", "x", "INC", "inc-", "cartservice_oom", "1inc", "ev id"])
def test_rejects_bad_prefixes(prefix: str) -> None:
    with pytest.raises(ValueError):
        new_id(prefix)


def test_is_valid_id_rejects_descriptive_ids() -> None:
    assert not is_valid_id("inc-cartservice-oom")
    assert not is_valid_id("inc-3F9A1C0B7E2D")

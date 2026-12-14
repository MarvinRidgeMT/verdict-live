"""`scrub_group_key` must stay linear (security audit 2026-12-13).

The receiver calls `scrub` on every webhook body it keeps, on its event loop. The old
`_PAIR` pattern tried a label name at every character of a word run, so a 1 MB groupKey of
letters (a 1 MB body is allowed) took about an hour and froze the receiver. A label name can
only start where a word run starts now; real groupKeys (`{}:{a="b", c="d"}`) are unchanged.
"""

from __future__ import annotations

import time

from mcp_read.sanitize import REDACTED, scrub, scrub_group_key


def test_group_key_of_one_megabyte_is_scrubbed_in_linear_time():
    for payload in ("a" * 1_000_000, "a1_" * 300_000, "1a" * 500_000, "_" * 1_000_000):
        key = "{}:{" + payload + "}"
        started = time.perf_counter()
        assert scrub_group_key(key) == key
        assert time.perf_counter() - started < 1.0  # 5.7 s at 40 KB before the fix


def test_group_key_scrubbing_unchanged():
    key = '{}:{alertname="PodOOM", variant="oom-cart-a",fault_id="x", x="a\\"b", y_1="c"}'
    assert scrub_group_key(key) == (
        f'{{}}:{{alertname="PodOOM", variant="{REDACTED}",fault_id="{REDACTED}",'
        f' x="a\\"b", y_1="c"}}'
    )
    # A key at the very start of the string, and one with no separator before it.
    assert scrub_group_key('variant="x"') == f'variant="{REDACTED}"'
    assert scrub_group_key('{variant="x"}') == f'{{variant="{REDACTED}"}}'
    # A name is matched as a whole word, as before: `my_variant` is sensitive (SENSITIVE_KEY
    # counts a term after `_`), `myvariant` is not (the term must start a word).
    assert scrub_group_key('{my_variant="x"}') == f'{{my_variant="{REDACTED}"}}'
    assert scrub_group_key('{myvariant="x"}') == '{myvariant="x"}'


def test_scrub_passes_group_key_through_the_linear_path():
    body = {"groupKey": "{}:{" + "x" * 200_000 + "}", "alerts": []}
    started = time.perf_counter()
    assert scrub(body)["groupKey"] == body["groupKey"]
    assert time.perf_counter() - started < 1.0

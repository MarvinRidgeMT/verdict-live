"""verify/metrics.yaml must use the names P1 measured on the live stack."""

from __future__ import annotations

import pytest

from verify.checks import metrics_config
from verify.config import REPO_ROOT

DOC = REPO_ROOT / "docs" / "platform" / "metrics.md"


@pytest.mark.skipif(not DOC.exists(), reason="docs/platform/metrics.md not merged yet (P1)")
def test_metric_names_match_docs_platform_metrics():
    text = DOC.read_text(encoding="utf-8")
    m = metrics_config()
    names = [
        m["spanmetrics"]["calls_total"],
        m["spanmetrics"]["duration_bucket"],
        m["spanmetrics"]["error_status"],
        m["spanmetrics"]["server_span_kind"],
        m["cadvisor"]["working_set"],
        m["cadvisor"]["memory_limit"],
    ]
    missing = [n for n in names if n not in text]
    assert not missing, f"not in docs/platform/metrics.md: {missing}"


def test_untraced_services_are_not_required_to_have_data():
    m = metrics_config()
    assert not set(m["require_data"]) & set(m["untraced_services"])

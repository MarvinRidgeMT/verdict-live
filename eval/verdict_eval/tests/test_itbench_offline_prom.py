import pytest
from itbench_fixtures import CART_POD, NS, write_scenario
from verdict_eval.itbench.offline_prom import SnapshotProm
from verdict_eval.itbench.snapshot import Snapshot

from mcp_read import tools as t
from mcp_read.prom import PromQLRejected
from mcp_read.timeutil import frozen_clock

MEM = f'container_memory_working_set_bytes{{pod_name="{CART_POD}"}}'
CALLS = "traces_span_metrics_calls_total"


@pytest.fixture
def snap(itbench_scenario, tmp_path):
    return Snapshot.open(itbench_scenario, tmp_path / "cache")


@pytest.fixture
def prom(snap):
    return SnapshotProm(snap)


def _vector(data):
    assert data["resultType"] == "vector"
    return {tuple(sorted(s["metric"].items())): float(s["value"][1]) for s in data["result"]}


def test_instant_selector_takes_last_sample(prom):
    data = prom.instant_query(MEM)
    assert len(data["result"]) == 1
    series = data["result"][0]
    assert series["metric"]["__name__"] == "container_memory_working_set_bytes"
    assert series["metric"]["pod_name"] == CART_POD
    assert float(series["value"][1]) == 109.0


def test_matchers(prom):
    def codes(q):
        return {s["metric"]["status_code"] for s in prom.instant_query(q)["result"]}

    assert codes(f'{CALLS}{{status_code=~".*ERROR"}}') == {"STATUS_CODE_ERROR"}
    assert codes(f'{CALLS}{{status_code!="STATUS_CODE_ERROR"}}') == {"STATUS_CODE_UNSET"}
    assert codes(f'{CALLS}{{status_code!~"STATUS_CODE_E.*", service_name="frontend"}}') == {
        "STATUS_CODE_UNSET"
    }
    # Prometheus regexes are anchored: "ERROR" alone does not match "STATUS_CODE_ERROR".
    assert codes(f'{CALLS}{{status_code=~"ERROR"}}') == set()


def test_sum_by_prefix_and_postfix(prom):
    for q in (f"sum by (service_name) ({CALLS})", f"sum({CALLS}) by (service_name)"):
        assert _vector(prom.instant_query(q)) == {(("service_name", "frontend"),): 180.0}


def test_other_aggregations(prom):
    assert _vector(prom.instant_query(f"count({CALLS})")) == {(): 2.0}
    assert _vector(prom.instant_query(f"max({CALLS})")) == {(): 90.0}
    avg = _vector(prom.instant_query(f"avg without (status_code) ({CALLS})"))
    assert list(avg.values()) == [pytest.approx(90.0)]
    (key,) = avg
    assert ("service_name", "frontend") in key
    assert all(k not in ("status_code", "__name__") for k, _ in key)


def test_rate_and_increase(prom):
    # Samples in the 5 min up to "now" (21:39): 50..90 at 21:35..21:39, a slope of 1/6 per s.
    q = f'{CALLS}{{status_code="STATUS_CODE_ERROR"}}[5m]'
    rate = _vector(prom.instant_query(f"rate({q})"))
    assert list(rate.values()) == [pytest.approx(30 / 180)]
    assert all(k != "__name__" for key in rate for k, _ in key)
    increase = _vector(prom.instant_query(f"increase({q})"))
    assert list(increase.values()) == [pytest.approx(30 / 180 * 300)]
    summed = _vector(prom.instant_query(f"sum by (service_name) (rate({CALLS}[5m]))"))
    assert summed == {(("service_name", "frontend"),): pytest.approx(2 * 30 / 180)}


def test_rate_handles_counter_reset(snap):
    prom = SnapshotProm(snap)
    samples = [(0.0, 10.0), (60.0, 20.0), (120.0, 5.0), (180.0, 15.0)]
    # 10 -> 20 (+10), reset to 5 (+5), 5 -> 15 (+10): 25 over 180 s.
    assert prom._rate(samples) == pytest.approx(25 / 180)


def test_range_query_steps(prom, snap):
    data = prom.range_query(MEM, minutes=10, step_s=60)
    assert data["resultType"] == "matrix"
    values = data["result"][0]["values"]
    # Steps 21:29..21:39; nothing is within the 5-min lookback at 21:29 (first sample 21:30).
    assert len(values) == 10
    assert values[-1][0] == pytest.approx(snap.end.timestamp())
    assert [float(v) for _, v in values] == [100.0 + i for i in range(10)]


def test_unsupported_promql_is_explained(prom):
    with pytest.raises(ValueError, match="supported"):
        prom.instant_query(f"histogram_quantile(0.9, {CALLS})")
    with pytest.raises(ValueError, match="supported"):
        prom.instant_query(f"{CALLS} / 2")


def test_unknown_metric_suggests_names(prom):
    with pytest.raises(ValueError, match="container_memory_working_set_bytes"):
        prom.instant_query("container_memory_working_set")


def test_guard_still_applies(prom):
    with pytest.raises(PromQLRejected):
        prom.instant_query('{__name__=~"container.*"}')
    with pytest.raises(PromQLRejected):
        prom.range_query(MEM, minutes=999, step_s=60)


def test_prom_query_tool_through_verdict_read(prom, snap):
    b = t.Backends(kube=None, prom=prom, jaeger=None, git=None, default_namespace=NS)
    with frozen_clock(snap.end):
        out = t.prom_query(b, f"sum by (status_code) (rate({CALLS}[5m]))", 10, 60)
    assert "2 series" in out
    assert "STATUS_CODE_ERROR" in out


CPU = "container_cpu_usage_seconds_total"


def test_mixed_series_are_refused_not_answered(tmp_path):
    # The flat files lost the container label, so two counters share one label set.
    snap = Snapshot.open(write_scenario(tmp_path / "flat", fmt="flat"), tmp_path / "cache")
    prom = SnapshotProm(snap)
    for q in (CPU, f"rate({CPU}[5m])", f"sum({CPU})"):
        with pytest.raises(ValueError, match="mixed"):
            prom.instant_query(q)
    assert snap.mixed_metrics == frozenset({CPU})
    assert float(prom.instant_query(MEM)["result"][0]["value"][1]) == 109.0  # others still work


def test_series_with_full_labels_are_answered(tmp_path):
    snap = Snapshot.open(write_scenario(tmp_path / "otel", fmt="otel"), tmp_path / "cache")
    assert snap.mixed_metrics == frozenset()
    rates = SnapshotProm(snap).instant_query(f"rate({CPU}[5m])")["result"]
    assert sorted(float(r["value"][1]) for r in rates) == pytest.approx([1 / 60, 50 / 60])


def test_range_selector_inside_aggregation_is_refused(prom):
    with pytest.raises(ValueError, match="rate"):
        prom.instant_query(f"sum({CALLS}[5m])")


def test_bad_string_and_bad_regex_are_clear_errors(prom):
    with pytest.raises(ValueError, match="string"):
        prom.instant_query(f'{CALLS}{{status_code="\\x"}}')
    with pytest.raises(ValueError, match="regex"):
        prom.instant_query(f'{CALLS}{{status_code=~"("}}')


def test_unsupported_function_is_named(prom):
    with pytest.raises(ValueError, match="histogram_quantile"):
        prom.instant_query(f"histogram_quantile(0.9, {CALLS})")


def test_too_many_series_asks_to_narrow(prom, monkeypatch):
    import verdict_eval.itbench.offline_prom as op

    monkeypatch.setattr(op, "MAX_SERIES", 1)
    with pytest.raises(ValueError, match="narrow"):
        prom.instant_query(CALLS)
    monkeypatch.setattr(op, "MAX_SERIES", 100)
    monkeypatch.setattr(op, "MAX_ROWS", 3)
    with pytest.raises(ValueError, match="narrow"):
        prom.instant_query(CALLS)


@pytest.mark.parametrize(
    "regex",
    ["(a+)+b", "(x*)*", "(?=x)y", "(a)\\\\1", "x" * 300, "(a|aa)+$", "(a?)+$", "(ab)*",
     "a+a+a+a+a+a+a+a+a+b", ".+" * 10 + "X", ".*a.*b.*c",
     "a?" * 24 + "a" * 24 + "b", "(a|aa)" * 26 + "b", "(ab|cd)(ef|gh)(ij|kl)"],
)  # fmt: skip
def test_regexes_that_could_hang_or_that_re2_rejects_are_refused(prom, regex):
    with pytest.raises(ValueError, match="regex"):
        prom.instant_query(f'{CALLS}{{status_code=~"{regex}"}}')


@pytest.mark.parametrize(
    "regex",
    [".*ERROR", "STATUS_CODE_(ERROR|UNSET)", "[A-Z_]+ERROR", "STATUS_CODE_ERROR|x", ".*ERR.*"],
)  # fmt: skip
def test_ordinary_regexes_still_work(prom, regex):
    out = prom.instant_query(f'{CALLS}{{status_code=~"{regex}"}}')
    assert "STATUS_CODE_ERROR" in {s["metric"]["status_code"] for s in out["result"]}


def test_row_cap_applies_after_exact_label_matchers(prom, monkeypatch):
    import verdict_eval.itbench.offline_prom as op

    monkeypatch.setattr(op, "MAX_ROWS", 15)  # CALLS has 20 samples in the hour, 10 per code
    with pytest.raises(ValueError, match="narrow"):
        prom.range_query(CALLS, minutes=60, step_s=60)
    ok = prom.range_query(f'{CALLS}{{status_code="STATUS_CODE_ERROR"}}', minutes=60, step_s=60)
    assert len(ok["result"]) == 1

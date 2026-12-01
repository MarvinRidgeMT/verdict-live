"""Deterministic claim checks: confirmed / contradicted / unverifiable, with observed numbers."""

from datetime import UTC, datetime, timedelta

import pytest

from evidence.human.checks import CheckContext, check_claim
from evidence.human.claims import Claim

SAID = datetime(2026, 12, 1, 19, 20, tzinfo=UTC)
WINDOW = (SAID - timedelta(minutes=20), SAID)


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _claim(kind, service, quote, *, metric=None, time_start=None, precision=None) -> Claim:
    return Claim(
        claim_id="cl-000000000001",
        kind=kind,
        said_at=_iso(SAID),
        service=service,
        service_text=service,
        time_start=_iso(time_start) if time_start else None,
        time_end=None,
        time_text="x" if time_start else None,
        time_precision_s=precision,
        metric=metric,
        value=None,
        quote=quote,
        confidence=0.9,
        extractor="rules",
        source={"file": "thread.jsonl", "offset_or_segment": {"line": 1}},
    )


def series(values, start=None, step=15, metric=None):
    start = start or (SAID - timedelta(minutes=15))
    ts = start.timestamp()
    return [
        {"metric": metric or {}, "values": [[ts + i * step, str(v)] for i, v in enumerate(values)]}
    ]


class FakeProm:
    def __init__(self, rules):
        self.rules, self.queries = rules, []

    def range(self, promql, start, end, step_s):
        self.queries.append(promql)
        for needles, result in self.rules:
            if all(n in promql for n in needles):
                if isinstance(result, Exception):
                    raise result
                return result
        return []


class FakeKube:
    def __init__(self, objects=None, error=None):
        self.objects, self.error = objects or {}, error

    def get(self, kind, namespace):
        if self.error:
            raise self.error
        return self.objects.get(kind, [])


def _ctx(prom=None, kube=None, incident=None):
    logged = []

    def log(tool, args, ok, summary, latency_ms=0.0):
        logged.append((tool, ok, summary))
        return f"ev-{len(logged):012x}"

    ctx = CheckContext(
        prom=prom or FakeProm([]),
        kube=kube or FakeKube(),
        incident=incident,
        window=WINDOW,
        log=log,
    )
    return ctx, logged


ERR = 'status_code="STATUS_CODE_ERROR"'
SERVER = 'span_kind="SPAN_KIND_SERVER"'


def _span_rules(service, err, total, label="service_name"):
    sel = f'{label}="{service}"'
    return [
        ((ERR, sel), series(err)),
        (("traces_span_metrics_calls_total", sel), series(total)),
    ]


def test_payment_down_contradicted() -> None:
    prom = FakeProm(_span_rules("paymentservice", [0, 0, 0, 0], [2.0, 2.1, 1.9, 2.0]))
    ctx, logged = _ctx(prom)
    res = check_claim(
        _claim("symptom", "paymentservice", "payment is down", metric="availability"), ctx
    )
    assert res.result == "contradicted"
    assert res.observed["max_error_ratio"] == 0.0
    assert res.observed["mean_rps"] == pytest.approx(2.0)
    assert res.evidence_ids and all(e.startswith("ev-") for e in res.evidence_ids)
    assert all(tool == "promql" for tool, _, _ in logged)


def test_checkout_errors_confirmed() -> None:
    prom = FakeProm(_span_rules("checkoutservice", [0, 0.5, 1.0], [2, 2, 2]))
    ctx, _ = _ctx(prom)
    res = check_claim(
        _claim("symptom", "checkoutservice", "checkout errors", metric="error_rate"), ctx
    )
    assert res.result == "confirmed" and res.observed["max_error_ratio"] == 0.5


def test_checkout_crashloop_confirmed() -> None:
    prom = FakeProm([(("CrashLoopBackOff", 'pod=~"checkoutservice-.*"'), series([0, 1, 1]))])
    ctx, _ = _ctx(prom)
    res = check_claim(
        _claim("symptom", "checkoutservice", "checkout keeps crashing", metric="restarts"), ctx
    )
    assert res.result == "confirmed" and res.observed["crashloop"] is True


def test_restarts_contradicted_when_zero() -> None:
    prom = FakeProm(
        [
            (("restarts_total", 'pod=~"cartservice-.*"'), series([0, 0, 0])),
            (("CrashLoopBackOff",), series([0, 0, 0])),
        ]
    )
    ctx, _ = _ctx(prom)
    res = check_claim(
        _claim("symptom", "cartservice", "cart keeps restarting", metric="restarts"), ctx
    )
    assert res.result == "contradicted"


def test_latency_confirmed() -> None:
    prom = FakeProm(
        [(("histogram_quantile", 'service_name="productcatalogservice"'), series([2, 410, 420]))]
    )
    ctx, _ = _ctx(prom)
    claim = _claim("symptom", "productcatalogservice", "catalog is slow", metric="latency_p95")
    res = check_claim(claim, ctx)
    assert res.result == "confirmed" and res.observed["max_p95_ms"] == 420


def test_latency_nan_samples_ignored() -> None:
    prom = FakeProm([(("histogram_quantile",), series(["NaN", "NaN"]))])
    ctx, _ = _ctx(prom)
    res = check_claim(_claim("symptom", "frontend", "site is slow", metric="latency_p95"), ctx)
    assert res.result == "unverifiable"


def test_unknown_service_unverifiable() -> None:
    ctx, logged = _ctx()
    claim = _claim("symptom", None, "the CDN is slow", metric="latency_p95")
    res = check_claim(claim, ctx)
    assert res.result == "unverifiable"
    assert "service" in res.reason
    assert logged == []  # nothing to query


def test_untraced_service_uses_client_spans() -> None:
    sel = 'span_name=~"hipstershop[.]CartService/.*"'
    prom = FakeProm(
        [
            ((ERR, sel, 'span_kind="SPAN_KIND_CLIENT"'), series([0.4, 0.5])),
            (("traces_span_metrics_calls_total", sel), series([1, 1])),
        ]
    )
    ctx, _ = _ctx(prom)
    res = check_claim(_claim("symptom", "cartservice", "cart errors", metric="error_rate"), ctx)
    assert res.result == "confirmed"
    assert all('service_name="cartservice"' not in q for q in prom.queries)


def test_no_traffic_is_unverifiable_not_contradicted() -> None:
    prom = FakeProm(_span_rules("emailservice", [0, 0], [0, 0]))
    ctx, _ = _ctx(prom)
    res = check_claim(_claim("symptom", "emailservice", "emails failing", metric="error_rate"), ctx)
    assert res.result == "unverifiable"


def test_time_onset_confirmed_within_tolerance() -> None:
    onset = SAID - timedelta(minutes=18)
    prom = FakeProm(
        [
            (
                (ERR, 'service_name="checkoutservice"'),
                series([0, 0, 0.3, 0.4], start=onset - timedelta(seconds=30)),
            ),
            (
                ("traces_span_metrics_calls_total",),
                series([1, 1, 1, 1], start=onset - timedelta(seconds=30)),
            ),
        ]
    )
    ctx, _ = _ctx(prom)
    claim = _claim(
        "time",
        "checkoutservice",
        "since about 2",
        time_start=SAID - timedelta(minutes=20),
        precision=600,
    )
    res = check_claim(claim, ctx)
    assert res.result == "confirmed"
    assert res.observed["onset"] == _iso(onset)


def test_time_onset_contradicted() -> None:
    onset = SAID - timedelta(minutes=5)
    prom = FakeProm(
        [
            ((ERR,), series([0, 0.3], start=onset - timedelta(seconds=15))),
            (
                ("traces_span_metrics_calls_total",),
                series([1, 1], start=onset - timedelta(seconds=15)),
            ),
        ]
    )
    ctx, _ = _ctx(prom)
    claim = _claim(
        "time",
        "checkoutservice",
        "since 1pm",
        time_start=SAID - timedelta(hours=1, minutes=20),
        precision=120,
    )
    assert check_claim(claim, ctx).result == "contradicted"


def test_time_uses_alert_start_when_earlier() -> None:
    alert_start = SAID - timedelta(minutes=19)
    incident = {
        "alerts": [
            {
                "name": "HighErrorRate",
                "starts_at": _iso(alert_start),
                "labels": {"service": "checkoutservice"},
            }
        ]
    }
    ctx, _ = _ctx(incident=incident)
    claim = _claim(
        "time",
        "checkoutservice",
        "since about 2",
        time_start=SAID - timedelta(minutes=20),
        precision=600,
    )
    res = check_claim(claim, ctx)
    assert res.result == "confirmed" and res.observed["onset_source"] == "alert"


def _commit(ts, files):
    return {"sha": "a" * 40, "ts": _iso(ts), "author": "dev", "message": "tune", "files": files}


def test_commit_confirms_suspected_cause() -> None:
    incident = {
        "recent_commits": [
            _commit(SAID - timedelta(minutes=25), ["platform/manifests/boutique/cartservice.yaml"])
        ]
    }
    ctx, _ = _ctx(incident=incident)
    res = check_claim(_claim("suspected_cause", "cartservice", "someone changed cart"), ctx)
    assert res.result == "confirmed"
    assert res.observed["commits"][0]["sha"] == "a" * 12


def _deploy(name, managers, restarted_at=None):
    ann = {"kubectl.kubernetes.io/restartedAt": restarted_at} if restarted_at else {}
    return {
        "metadata": {
            "name": name,
            "managedFields": [{"manager": m, "operation": op, "time": t} for m, op, t in managers],
        },
        "spec": {"template": {"metadata": {"annotations": ann}}},
    }


def test_drift_confirms_suspected_cause() -> None:
    kube = FakeKube(
        {
            "deployments": [
                _deploy(
                    "productcatalogservice",
                    [
                        ("verdict-sync", "Apply", _iso(SAID - timedelta(hours=3))),
                        ("kubectl-patch", "Update", _iso(SAID - timedelta(minutes=22))),
                    ],
                )
            ]
        }
    )
    ctx, _ = _ctx(kube=kube, incident={"recent_commits": []})
    res = check_claim(
        _claim("suspected_cause", "productcatalogservice", "someone changed catalog"), ctx
    )
    assert res.result == "confirmed"
    assert res.observed["drift"][0]["manager"] == "kubectl-patch"


def test_no_commit_no_drift_contradicts() -> None:
    kube = FakeKube(
        {"deployments": [_deploy("paymentservice", [("verdict-sync", "Apply", _iso(SAID))])]}
    )
    ctx, _ = _ctx(kube=kube, incident={"recent_commits": []})
    res = check_claim(_claim("suspected_cause", "paymentservice", "payment deploy broke it"), ctx)
    assert res.result == "contradicted"


def test_suspected_cause_without_incident_or_kube_is_unverifiable() -> None:
    ctx, _ = _ctx(kube=FakeKube(error=RuntimeError("forbidden")), incident=None)
    res = check_claim(_claim("suspected_cause", "cartservice", "someone changed cart"), ctx)
    assert res.result == "unverifiable" and "forbidden" in res.reason


def _rs(name, created):
    return {
        "metadata": {
            "name": name,
            "creationTimestamp": _iso(created),
            "ownerReferences": [{"kind": "Deployment", "name": "cartservice"}],
        }
    }


def _pod(name, rs, created):
    return {
        "metadata": {
            "name": name,
            "creationTimestamp": _iso(created),
            "ownerReferences": [{"kind": "ReplicaSet", "name": rs}],
        }
    }


def test_same_rs_replacement_confirms_restart() -> None:
    kube = FakeKube(
        {
            "replicasets": [_rs("cartservice-aaa", SAID - timedelta(hours=2))],
            "pods": [_pod("cartservice-aaa-x1", "cartservice-aaa", SAID - timedelta(minutes=6))],
            "deployments": [_deploy("cartservice", [])],
        }
    )
    ctx, logged = _ctx(kube=kube)
    claim = _claim(
        "action_taken",
        "cartservice",
        "I killed the cart pod",
        time_start=SAID - timedelta(minutes=8),
        precision=120,
    )
    res = check_claim(claim, ctx)
    assert res.result == "confirmed"
    assert res.observed["replacement_pods"] == ["cartservice-aaa-x1"]
    assert {tool for tool, _, _ in logged} == {"kube_get"}


def test_rollout_pod_does_not_confirm_restart() -> None:
    created = SAID - timedelta(minutes=6)
    kube = FakeKube(
        {
            "replicasets": [
                _rs("cartservice-aaa", SAID - timedelta(hours=2)),
                _rs("cartservice-bbb", created),
            ],
            "pods": [
                _pod("cartservice-aaa-old", "cartservice-aaa", SAID - timedelta(hours=2)),
                _pod("cartservice-bbb-new", "cartservice-bbb", created + timedelta(seconds=1)),
            ],
            "deployments": [_deploy("cartservice", [])],
        }
    )
    ctx, _ = _ctx(kube=kube)
    res = check_claim(_claim("action_taken", "cartservice", "I restarted cart"), ctx)
    assert res.result == "contradicted"


def test_restarted_at_annotation_confirms() -> None:
    kube = FakeKube(
        {
            "deployments": [
                _deploy("cartservice", [], restarted_at=_iso(SAID - timedelta(minutes=3)))
            ]
        }
    )
    ctx, _ = _ctx(kube=kube)
    res = check_claim(_claim("action_taken", "cartservice", "I bounced cart"), ctx)
    assert res.result == "confirmed"


def test_unsupported_action_verb_unverifiable() -> None:
    ctx, _ = _ctx()
    res = check_claim(_claim("action_taken", "cartservice", "I scaled cart to 3"), ctx)
    assert res.result == "unverifiable"


def test_scope_only_x_confirmed() -> None:
    prom = FakeProm(
        [
            (
                (ERR, "sum by (service_name)"),
                series([0.4], metric={"service_name": "checkoutservice"})
                + series([0.0], metric={"service_name": "paymentservice"}),
            ),
            (
                ("traces_span_metrics_calls_total", "sum by (service_name)"),
                series([1], metric={"service_name": "checkoutservice"})
                + series([1], metric={"service_name": "paymentservice"}),
            ),
        ]
    )
    ctx, _ = _ctx(prom)
    res = check_claim(_claim("scope", "checkoutservice", "only checkout is affected"), ctx)
    assert res.result == "confirmed" and res.observed["affected"] == ["checkoutservice"]


def test_scope_some_users_unverifiable() -> None:
    ctx, _ = _ctx()
    assert check_claim(_claim("scope", None, "some users see errors"), ctx).result == "unverifiable"


def test_reader_error_marks_unverifiable() -> None:
    prom = FakeProm([(("traces_span_metrics",), RuntimeError("Prometheus error: timeout"))])
    ctx, logged = _ctx(prom)
    res = check_claim(
        _claim("symptom", "paymentservice", "payment is down", metric="error_rate"), ctx
    )
    assert res.result == "unverifiable"
    assert "timeout" in res.reason
    assert any(ok is False for _, ok, _ in logged)

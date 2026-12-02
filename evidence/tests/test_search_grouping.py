from evidence import grouping, search


def test_bm25_finds_the_right_runbook():
    assert search.search("container OOMKilled exit 137 memory limit", k=1)[0]["cause"] == (
        "memory_limit_too_low"
    )
    assert search.search("ImagePullBackOff manifest unknown tag", k=1)[0]["cause"] == (
        "bad_image_tag"
    )
    assert search.search("FailedScheduling Insufficient memory Pending", k=1)[0]["cause"] == (
        "unschedulable_resources"
    )
    hits = search.search("readiness probe failed", k=3)
    assert hits[0]["method"] == "bm25" and len({(h["cause"], h["section"]) for h in hits}) == 3


def test_every_cause_has_a_runbook():
    from evidence import config

    causes = {c.cause for c in search.corpus()}
    assert causes == set(config.cause_labels()) - {"unknown"}


def test_hybrid_with_reranker(fake_sie):
    hits = search.search("OOMKilled memory limit", k=2, use_sie=True)
    assert hits[0]["method"] == "hybrid+rerank"


def test_hybrid_falls_back_when_rerank_down(fake_sie):
    fake_sie.fail.add("score")
    hits = search.search("OOMKilled memory limit", k=2, use_sie=True)
    assert hits[0]["method"] == "hybrid"


def _alert(name, svc, minute, sec=0):
    return {
        "name": name,
        "status": "firing",
        "starts_at": f"2026-12-03T14:{minute:02d}:{sec:02d}Z",
        "labels": {"service": svc},
        "annotations": {"summary": f"{name} on {svc}"},
    }


def test_storm_on_one_path_is_one_group():
    storm = [
        _alert("KubePodCrashLooping", "cartservice", 1),
        _alert("HighErrorRate", "frontend", 2),
        _alert("DependencyErrorRate", "checkoutservice", 2, 30),
        _alert("HighLatencyP95", "frontend", 3),
    ]
    assert len(grouping.group(storm, use_sie=False)) == 1


def test_unrelated_or_late_alerts_split():
    alerts = [
        _alert("A", "adservice", 1),
        _alert("B", "paymentservice", 1),
        _alert("C", "adservice", 30),
    ]
    assert len(grouping.group(alerts, use_sie=False)) == 3


def test_assign_hook():
    open_groups = {"inc-1": [_alert("A", "cartservice", 1)]}
    assert grouping.assign(_alert("B", "frontend", 2), open_groups, use_sie=False) == "inc-1"
    assert (
        grouping.assign(
            _alert("C", "adservice", 2),
            {"inc-2": [_alert("D", "paymentservice", 2)]},
            use_sie=False,
        )
        is None
    )

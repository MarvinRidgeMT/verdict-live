from evidence import errors, graph, templates
from evidence.text import mask


def test_mask_and_templates_group_variable_parts():
    lines = [
        f"2026-12-03T14:0{i}:00Z ERROR request {i} failed after {i * 10}ms to 10.0.0.{i}:7070"
        for i in range(5)
    ] + ["INFO started"]
    tpls = templates.mine(lines)
    assert tpls[0].count == 5 and tpls[0].error
    assert "<NUM>" in mask("took 120ms") and "<IP>" in mask("dial 10.1.2.3:80")


def test_novelty_with_baseline():
    t = templates.mine(["panic: boom"])[0]
    assert templates.novelty(t, 1, {t.template_id}) == 0.0
    assert templates.novelty(t, 1, set()) == 1.0


def test_rule_entities_per_language():
    def labels(line):
        return {(e["label"], e["text"]) for e in errors.extract(line)}

    assert ("exception_type", "runtime error: index out of range") in labels(
        "panic: runtime error: index out of range"
    )
    assert ("exception_type", "System.OutOfMemoryException") in labels(
        "Unhandled exception. System.OutOfMemoryException: boom"
    )
    assert ("exception_type", "ECONNREFUSED") in labels("Error: connect ECONNREFUSED 10.0.0.1:7000")
    assert ("exception_type", "ValueError") in labels("ValueError: bad port")
    assert ("exception_type", "java.lang.IllegalStateException") in labels(
        "Exception in thread main java.lang.IllegalStateException: x"
    )
    got = labels(
        "rpc error: code = Unavailable desc = dial tcp cartservice:7070: connect: "
        'connection refused"}'
    )
    assert ("grpc_code", "Unavailable") in got and ("remote_host", "cartservice") in got
    assert ("remote_port", "7070") in got
    assert not any('"' in t for _, t in got)


def test_dependency_graph_from_manifests():
    assert "cartservice" in graph.calls()["frontend"]
    assert graph.related("frontend", "cartservice") and graph.related("cartservice", "frontend")
    assert not graph.related("adservice", "paymentservice")
    assert graph.service_of_pod("cartservice-6b7d9c8f5-x2k4q") == "cartservice"
    assert graph.service_of_pod("nope-123") is None


def test_event_with_null_count_counts_once():
    # Real core/v1 Events often have count: null (requests.md, incident schema vs producers).
    from evidence import facts

    ev = {
        "ts": "2026-12-03T14:04:02Z",
        "type": "Warning",
        "reason": "BackOff",
        "object": {"kind": "Pod", "name": "cartservice-6b7d9c8f5-x2k4q", "namespace": "boutique"},
        "message": "Back-off restarting failed container server",
        "count": None,
    }
    (fact,) = facts.event_facts({"events": [ev]})
    assert fact["value"]["count"] == 1 and "x1 " in fact["text"] and "None" not in fact["text"]

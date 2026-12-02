from pathlib import Path

import pytest

from agent.tier1.depgraph import DepGraph

MANIFESTS = Path(__file__).parent / "fixtures" / "manifests"


@pytest.fixture(scope="module")
def graph() -> DepGraph:
    return DepGraph.from_manifests(MANIFESTS)


def test_frontend_calls(graph):
    assert graph.calls("frontend") >= {
        "productcatalogservice",
        "currencyservice",
        "cartservice",
        "recommendationservice",
        "shippingservice",
        "checkoutservice",
        "adservice",
    }


def test_undeployed_and_collector_hosts_ignored(graph):
    assert "shoppingassistantservice" not in graph.calls("frontend")
    assert all("otel" not in s for s in graph.services)


def test_transitive_deps(graph):
    assert "redis-cart" in graph.deps("frontend")
    assert "frontend" not in graph.deps("frontend")
    assert graph.deps("redis-cart") == frozenset()


def test_unknown_service_has_no_deps(graph):
    assert graph.calls("nope") == frozenset() and graph.deps("nope") == frozenset()


@pytest.mark.parametrize(
    ("target", "service"),
    [
        ("Deployment/boutique/cartservice", "cartservice"),
        ("Service/boutique/currencyservice", "currencyservice"),
        ("NetworkPolicy/boutique/productcatalogservice", "productcatalogservice"),
        ("ConfigMap/boutique/cartservice-config", "cartservice"),
        ("Deployment/boutique/not-a-service", None),
        ("Deployment/other-ns/cartservice", None),
        ("garbage", None),
    ],
)
def test_service_of(graph, target, service):
    assert graph.service_of(target) == service


def test_prompt_lists_edges(graph):
    text = graph.to_prompt()
    assert "frontend -> " in text and "cartservice -> redis-cart" in text


def test_pinned_graph_matches_known_good_manifests(graph):
    pinned = DepGraph.load_pinned()
    assert pinned.edges == graph.edges
    assert pinned.configmap_owner == graph.configmap_owner


def test_networkpolicy_with_odd_name_uses_live_selector(graph):
    def lookup(kind, name):
        return "currencyservice" if name == "deny-most" else None

    assert graph.service_of("NetworkPolicy/boutique/deny-most", lookup) == "currencyservice"
    assert graph.service_of("NetworkPolicy/boutique/other", lookup) is None
    assert graph.service_of("NetworkPolicy/boutique/deny-most") is None

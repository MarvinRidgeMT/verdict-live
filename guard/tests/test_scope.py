from pathlib import Path

from guard.diffcheck import load_manifests
from guard.scope import incident_scope

FILES = load_manifests(Path(__file__).resolve().parents[2])


def test_deployment_brings_its_service_and_configmaps() -> None:
    scope = incident_scope(["Deployment/boutique/cartservice"], FILES)
    assert scope == (
        "Deployment/boutique/cartservice",
        "Service/boutique/cartservice",
        "ConfigMap/boutique/cartservice-config",
    )


def test_service_brings_its_deployment() -> None:
    scope = incident_scope(["Service/boutique/frontend"], FILES)
    assert "Deployment/boutique/frontend" in scope
    assert "ConfigMap/boutique/frontend-config" in scope


def test_nothing_else_is_added() -> None:
    scope = incident_scope(["Deployment/boutique/cartservice"], FILES)
    assert not any("redis-cart" in ref or "frontend" in ref for ref in scope)
    assert (
        incident_scope(["deploy/boutique/cartservice"], FILES)[0]
        == "Deployment/boutique/cartservice"
    )

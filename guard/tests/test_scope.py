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


SYNTH = {
    "platform/manifests/shop/other.yaml": """\
apiVersion: apps/v1
kind: Deployment
metadata: {name: other, namespace: shop}
spec:
  selector: {matchLabels: {app: other}}
  template:
    metadata: {labels: {app: other}}
    spec:
      containers: [{name: other, image: x}]
""",
    "platform/manifests/shop/api.yaml": """\
apiVersion: apps/v1
kind: Deployment
metadata: {name: api, namespace: shop}
spec:
  selector: {matchLabels: {app: api}}
  template:
    metadata: {labels: {app: api, tier: web}}
    spec:
      containers: [{name: api, image: x}]
      volumes:
      - name: cfg
        projected:
          sources: [{configMap: {name: api-extra}}]
---
apiVersion: v1
kind: Service
metadata: {name: api, namespace: shop}
spec: {selector: {app: other}}
---
apiVersion: v1
kind: Service
metadata: {name: public-api, namespace: shop}
spec: {selector: {app: api}}
""",
}


def test_services_are_matched_by_selector_not_name() -> None:
    scope = incident_scope(["Deployment/shop/api"], SYNTH)
    assert "Service/shop/public-api" in scope
    assert "Service/shop/api" not in scope
    assert "ConfigMap/shop/api-extra" in scope


def test_service_alert_finds_the_workloads_it_selects() -> None:
    assert "Deployment/shop/api" in incident_scope(["Service/shop/public-api"], SYNTH)
    assert "Deployment/shop/api" not in incident_scope(["Service/shop/api"], SYNTH)


def test_service_selecting_nothing_falls_back_to_its_namesake() -> None:
    path = "platform/manifests/shop/api.yaml"
    broken = {path: SYNTH[path].replace("selector: {app: other}", "selector: {app: nobody}")}
    assert "Deployment/shop/api" in incident_scope(["Service/shop/api"], broken)

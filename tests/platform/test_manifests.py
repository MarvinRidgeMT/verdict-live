"""Offline checks on platform/manifests (no cluster needed).

They guard the properties other sessions rely on: every container has requests and
limits (OOM / throttling faults), nothing floats on a moving tag, nothing in labels or
annotations hints at faults, and cartservice reads REDIS_ADDR from a ConfigMap.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MANIFESTS = ROOT / "platform" / "manifests"
FAULT_WORDS = ("fault", "inject", "chaos", "ground", "heldout")
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}
INSTRUMENTED = {
    "frontend",
    "checkoutservice",
    "productcatalogservice",
    "currencyservice",
    "paymentservice",
    "emailservice",
    "recommendationservice",
}
COLLECTOR_ADDR = "otel-collector.monitoring.svc.cluster.local:4317"


def _build(path: Path) -> list[dict]:
    if shutil.which("kubectl") is None:
        pytest.skip("kubectl not installed")
    out = subprocess.run(
        ["kubectl", "kustomize", str(path)], capture_output=True, text=True, check=True
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


@pytest.fixture(scope="module")
def objects() -> list[dict]:
    return _build(MANIFESTS)


def _pod_spec(obj: dict) -> dict | None:
    if obj["kind"] not in WORKLOAD_KINDS:
        return None
    spec = obj["spec"]
    if obj["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    return spec["template"]["spec"]


def _containers(obj: dict) -> list[dict]:
    spec = _pod_spec(obj)
    if spec is None:
        return []
    return spec.get("initContainers", []) + spec["containers"]


def _workload(objects: list[dict], name: str, namespace: str = "boutique") -> dict:
    for o in objects:
        meta = o["metadata"]
        if (
            o["kind"] == "Deployment"
            and meta["name"] == name
            and meta.get("namespace") == namespace
        ):
            return o
    raise AssertionError(f"Deployment {namespace}/{name} not found")


def test_kustomize_builds(objects: list[dict]) -> None:
    kinds = {o["kind"] for o in objects}
    assert {"Namespace", "Deployment", "Service", "ConfigMap"} <= kinds


def test_boutique_has_every_service_the_fault_suite_needs(objects: list[dict]) -> None:
    needed = {
        "cartservice",
        "redis-cart",
        "frontend",
        "checkoutservice",
        "productcatalogservice",
        "currencyservice",
        "recommendationservice",
        "paymentservice",
        "shippingservice",
        "adservice",
        "emailservice",
        "loadgenerator",
    }
    have = {
        o["metadata"]["name"]
        for o in objects
        if o["kind"] == "Deployment" and o["metadata"].get("namespace") == "boutique"
    }
    assert needed <= have, f"missing: {needed - have}"


def test_every_container_has_requests_and_limits(objects: list[dict]) -> None:
    missing = []
    for o in objects:
        for c in _containers(o):
            res = c.get("resources", {})
            for section in ("requests", "limits"):
                for key in ("cpu", "memory"):
                    if key not in res.get(section, {}):
                        missing.append(f"{o['metadata']['name']}/{c['name']} {section}.{key}")
    assert not missing, missing


def test_no_latest_or_floating_tags(objects: list[dict]) -> None:
    bad = []
    for o in objects:
        for c in _containers(o):
            image = c["image"]
            if "@sha256:" in image:
                continue
            tag = image.rsplit("/", 1)[-1].partition(":")[2]
            # A pinned tag carries a version number; "latest", "alpine", "" do not.
            if not tag or tag == "latest" or not re.search(r"\d+\.\d+", tag):
                bad.append(image)
    assert not bad, bad


def test_no_fault_words_in_labels_or_annotations(objects: list[dict]) -> None:
    def metas(o: dict):
        yield o["metadata"]
        spec = _pod_spec(o)
        if spec is not None:
            yield o["spec"]["template"].get("metadata", {})

    hits = []
    for o in objects:
        for meta in metas(o):
            for field in ("labels", "annotations"):
                for k, v in (meta.get(field) or {}).items():
                    text = f"{k}={v}".lower()
                    hits += [f"{o['metadata']['name']}: {text}" for w in FAULT_WORDS if w in text]
    assert not hits, hits


def test_cartservice_redis_addr_from_configmap(objects: list[dict]) -> None:
    container = _workload(objects, "cartservice")["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e for e in container["env"]}
    ref = env["REDIS_ADDR"]["valueFrom"]["configMapKeyRef"]
    assert ref == {"name": "cartservice-config", "key": "REDIS_ADDR"}
    cm = next(
        o
        for o in objects
        if o["kind"] == "ConfigMap" and o["metadata"]["name"] == "cartservice-config"
    )
    assert cm["data"]["REDIS_ADDR"] == "redis-cart:6379"


def test_tracing_env_points_at_collector(objects: list[dict]) -> None:
    for name in INSTRUMENTED:
        container = _workload(objects, name)["spec"]["template"]["spec"]["containers"][0]
        env = {e["name"]: e.get("value") for e in container["env"]}
        assert env.get("ENABLE_TRACING") == "1", name
        assert env.get("COLLECTOR_SERVICE_ADDR") == COLLECTOR_ADDR, name
        assert env.get("OTEL_SERVICE_NAME") == name, name


def test_loadgenerator_is_light(objects: list[dict]) -> None:
    container = _workload(objects, "loadgenerator")["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert 5 <= int(env["USERS"]) <= 10


def test_frontend_exposed_on_nodeport_30080(objects: list[dict]) -> None:
    svc = next(
        o
        for o in objects
        if o["kind"] == "Service" and o["metadata"]["name"] == "frontend-external"
    )
    assert svc["spec"]["type"] == "NodePort"
    assert svc["spec"]["ports"][0]["nodePort"] == 30080


def test_collector_otlp_exposed_on_nodeports_for_the_host(objects: list[dict]) -> None:
    svc = next(
        o
        for o in objects
        if o["kind"] == "Service" and o["metadata"]["name"] == "otel-collector-host"
    )
    assert svc["spec"]["type"] == "NodePort"
    assert svc["spec"]["selector"] == {"app": "otel-collector"}
    ports = {p["name"]: (p["targetPort"], p["nodePort"]) for p in svc["spec"]["ports"]}
    assert ports == {"otlp-grpc": (4317, 30317), "otlp-http": (4318, 30318)}


def test_every_nodeport_is_published_by_kind(objects: list[dict]) -> None:
    # A NodePort that kind doesn't map to the host is unreachable from the host.
    kind_cfg = (ROOT / "platform" / "kind.yaml").read_text()
    mapped = {int(m) for m in re.findall(r"containerPort:\s*(\d+)", kind_cfg)}
    node_ports = {
        p["nodePort"]
        for o in objects
        if o["kind"] == "Service" and o["spec"].get("type") == "NodePort"
        for p in o["spec"]["ports"]
        if "nodePort" in p
    }
    assert node_ports <= mapped, node_ports - mapped


def test_rendered_helm_output_is_not_applied_by_sync(objects: list[dict]) -> None:
    # Helm owns the kube-prometheus-stack objects; sync must never apply them.
    helm_owned = [
        o["metadata"]["name"]
        for o in objects
        if (o["metadata"].get("labels") or {}).get("app.kubernetes.io/managed-by") == "Helm"
    ]
    assert not helm_owned, helm_owned


RENDERED = MANIFESTS / "monitoring" / "rendered.yaml"


def _rendered() -> list[dict]:
    return [d for d in yaml.safe_load_all(RENDERED.read_text()) if d]


def test_rendered_ksm_allowlists_endpointslice_service_name() -> None:
    # ServiceNoEndpoints joins EndpointSlices to Services through this label.
    ksm = next(
        d
        for d in _rendered()
        if d["kind"] == "Deployment" and "kube-state-metrics" in d["metadata"]["name"]
    )
    args = " ".join(ksm["spec"]["template"]["spec"]["containers"][0]["args"])
    assert "endpointslices=[kubernetes.io/service-name]" in args, args


def test_rendered_ksm_has_no_access_to_secrets() -> None:
    roles = [
        d
        for d in _rendered()
        if d["kind"] == "ClusterRole" and "kube-state-metrics" in d["metadata"]["name"]
    ]
    assert roles
    for role in roles:
        for rule in role.get("rules", []):
            assert "secrets" not in rule.get("resources", []), rule


def test_rendered_routes_alerts_to_verdict_incident() -> None:
    import base64

    secret = next(
        d
        for d in _rendered()
        if d["kind"] == "Secret" and d["metadata"]["name"].startswith("alertmanager-")
    )
    config = yaml.safe_load(base64.b64decode(secret["data"]["alertmanager.yaml"]))
    route = config["route"]
    assert route["receiver"] == "verdict-incident"
    assert route["group_by"] == ["namespace", "alertname"]
    assert (route["group_wait"], route["group_interval"], route["repeat_interval"]) == (
        "30s",
        "1m",
        "30m",
    )
    receiver = next(r for r in config["receivers"] if r["name"] == "verdict-incident")
    assert receiver["webhook_configs"][0]["url"].endswith(":9095/alerts")


def _rules(objects: list[dict]) -> dict[str, dict]:
    rule = next(o for o in objects if o["kind"] == "PrometheusRule")
    return {r["alert"]: r for g in rule["spec"]["groups"] for r in g["rules"]}


def test_all_alert_rules_present_with_required_labels(objects: list[dict]) -> None:
    rules = _rules(objects)
    expected = {
        "PodCrashLooping",
        "ContainerOOMKilled",
        "PodNotReady",
        "DeploymentRolloutStuck",
        "ServiceNoEndpoints",
        "HighErrorRate",
        "HighLatencyP95",
        "ImagePullFailing",
        "DependencyErrorRate",
    }
    assert expected <= set(rules)
    for name, r in rules.items():
        assert r["labels"]["severity"] in {"critical", "warning", "info"}, name
        assert "summary" in r["annotations"], name
        assert "service" in r["expr"], name  # every rule yields a service label


def test_dependency_error_rate_watches_untraced_services(objects: list[dict]) -> None:
    rule = _rules(objects)["DependencyErrorRate"]
    assert 'span_kind="SPAN_KIND_CLIENT"' in rule["expr"]
    assert "hipstershop[.](Cart|Shipping|Ad)Service" in rule["expr"]
    assert "hipstershop.(" not in rule["expr"]  # "." would match any character
    assert "> 0.05" in rule["expr"]
    assert rule["for"] == "2m"
    assert rule["labels"]["severity"] == "warning"


def test_audit_policy_records_deployment_writes_in_boutique_at_request_level() -> None:
    policy = yaml.safe_load((ROOT / "platform" / "audit" / "policy.yaml").read_text())
    rules = policy["rules"]
    idx = next(
        i
        for i, r in enumerate(rules)
        if r["level"] == "Request" and "boutique" in r.get("namespaces", [])
    )
    rule = rules[idx]
    assert set(rule["verbs"]) >= {"patch", "update"}
    resources = {res for g in rule["resources"] for res in g["resources"]}
    assert {"deployments", "deployments/scale"} <= resources
    generic_writes = next(
        i for i, r in enumerate(rules) if r["level"] == "Metadata" and "resources" not in r
    )
    assert idx < generic_writes, "must come before the generic Metadata write rule"

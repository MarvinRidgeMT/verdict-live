# ruff: noqa: E501  (fixture data tables)
"""Regenerate the recorded fixture suite: `python -m verdict_eval.fixtures.build_fixtures`.

Fixtures are a small stand-in for P2's suite with the same spec / ground-truth shapes. They are
NOT the real fault suite and never appear in reported results.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
NS = "boutique"
RESTART = "kubectl.kubernetes.io/restartedAt"

SERVICES = {
    "frontend": {
        "port": 8080,
        "mem": "128Mi",
        "cpu": "200m",
        "env": {
            "PRODUCT_CATALOG_SERVICE_ADDR": "productcatalogservice:3550",
            "CART_SERVICE_ADDR": "cartservice:7070",
            "CHECKOUT_SERVICE_ADDR": "checkoutservice:5050",
            "AD_SERVICE_ADDR": "adservice:9555",
        },
    },
    "cartservice": {
        "port": 7070,
        "mem": "256Mi",
        "cpu": "300m",
        "env": {},
        "cm_env": {"REDIS_ADDR": "cartservice-config"},
    },
    "checkoutservice": {
        "port": 5050,
        "mem": "128Mi",
        "cpu": "200m",
        "env": {
            "PRODUCT_CATALOG_SERVICE_ADDR": "productcatalogservice:3550",
            "CART_SERVICE_ADDR": "cartservice:7070",
            "CURRENCY_SERVICE_ADDR": "currencyservice:7000",
        },
    },
    "currencyservice": {"port": 7000, "mem": "128Mi", "cpu": "200m", "env": {"PORT": "7000"}},
    "productcatalogservice": {"port": 3550, "mem": "128Mi", "cpu": "200m", "env": {"PORT": "3550"}},
    "adservice": {"port": 9555, "mem": "300Mi", "cpu": "300m", "env": {"PORT": "9555"}},
    "recommendationservice": {"port": 8080, "mem": "450Mi", "cpu": "200m", "env": {"PORT": "8080"}},
}


def deployment(name: str, s: dict) -> dict:
    env = [{"name": k, "value": v} for k, v in s["env"].items()]
    env += [
        {"name": k, "valueFrom": {"configMapKeyRef": {"name": cm, "key": k}}}
        for k, cm in s.get("cm_env", {}).items()
    ]
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": NS, "labels": {"app": name}},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {
                    "labels": {"app": name},
                    "annotations": {RESTART: "2026-11-20T00:00:00Z"},
                },
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "image": f"us-central1-docker.pkg.dev/google-samples/microservices-demo/{name}:v0.10.2",
                            "ports": [{"containerPort": s["port"]}],
                            "env": env,
                            "readinessProbe": {"grpc": {"port": s["port"]}, "periodSeconds": 5},
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "64Mi"},
                                "limits": {"cpu": s["cpu"], "memory": s["mem"]},
                            },
                        }
                    ]
                },
            },
        },
    }


def service(name: str, s: dict) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": NS},
        "spec": {
            "selector": {"app": name},
            "ports": [{"name": "grpc", "port": s["port"], "targetPort": s["port"]}],
        },
    }


def cluster() -> dict:
    out = {}
    for name, s in SERVICES.items():
        out[f"Deployment/{NS}/{name}"] = deployment(name, s)
        out[f"Service/{NS}/{name}"] = service(name, s)
    out[f"ConfigMap/{NS}/cartservice-config"] = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "cartservice-config", "namespace": NS},
        "data": {"REDIS_ADDR": "redis-cart:6379"},
    }
    out[f"NetworkPolicy/{NS}/productcatalogservice"] = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "productcatalogservice", "namespace": NS},
        "spec": {
            "podSelector": {"matchLabels": {"app": "productcatalogservice"}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [
                        {"podSelector": {"matchLabels": {"app": "frontend"}}},
                        {"podSelector": {"matchLabels": {"app": "checkoutservice"}}},
                        {"podSelector": {"matchLabels": {"app": "recommendationservice"}}},
                    ],
                    "ports": [{"port": 3550, "protocol": "TCP"}],
                }
            ],
        },
    }
    return out


def mem(dep: str) -> str:
    return "spec.template.spec.containers[server].resources.limits.memory"


def incident(alerts: list[tuple[str, str, str]], pods: list[dict], events: list[dict]) -> dict:
    return {
        "schema_version": "0.1",
        "incident_id": "inc-000000000000",  # replaced with a fresh id at run time
        "created_at": "2026-11-24T10:05:00.000Z",
        "window": {"start": "2026-11-24T09:58:00.000Z", "end": "2026-11-24T10:05:00.000Z"},
        "alerts": [
            {
                "name": n,
                "severity": sev,
                "status": "firing",
                "starts_at": "2026-11-24T10:03:00.000Z",
                "ends_at": None,
                "labels": {"alertname": n, "namespace": NS, "service": svc},
                "annotations": {"summary": f"{n} on {svc}"},
                "fingerprint": f"{i:016x}",
            }
            for i, (n, sev, svc) in enumerate(alerts)
        ],
        "pods": pods,
        "events": events,
        "log_pointers": [
            {
                "namespace": NS,
                "pod": p["name"],
                "container": "server",
                "since": "2026-11-24T09:58:00.000Z",
                "until": "2026-11-24T10:05:00.000Z",
                "previous": p["containers"][0]["restart_count"] > 0,
            }
            for p in pods
        ],
        "trace_pointers": [],
        "recent_commits": [
            {
                "sha": "4f1c2a9",
                "ts": "2026-11-24T09:40:00Z",
                "author": "Priya N.",
                "message": "bump frontend replicas for weekend traffic",
                "files": ["platform/manifests/boutique/frontend.yaml"],
            }
        ],
        "cluster": {"context": "kind-verdict", "manifests_head": "4f1c2a9"},
    }


def pod(name: str, restarts: int, reason: str | None, ready: bool) -> dict:
    last = (
        {"terminated": {"reason": reason, "exitCode": 137 if reason == "OOMKilled" else 1}}
        if reason
        else {}
    )
    return {
        "namespace": NS,
        "name": f"{name}-7d9f8c-abcde",
        "owner": {"kind": "Deployment", "name": name},
        "phase": "Running",
        "node": "verdict-control-plane",
        "conditions": [{"type": "Ready", "status": str(ready), "reason": None, "message": None}],
        "containers": [
            {
                "name": "server",
                "image": f"{name}:v0.10.2",
                "ready": ready,
                "restart_count": restarts,
                "state": {},
                "last_state": last,
                "resources": {"requests": {}, "limits": {}},
            }
        ],
    }


def event(reason: str, name: str, msg: str) -> dict:
    return {
        "ts": "2026-11-24T10:02:30Z",
        "type": "Warning",
        "reason": reason,
        "object": {"kind": "Pod", "name": f"{name}-7d9f8c-abcde", "namespace": NS},
        "message": msg,
        "count": 3,
    }


def dep(name: str) -> str:
    return f"Deployment/{NS}/{name}"


VARIANTS = [
    {
        "spec": {
            "id": "oom-cart-f1",
            "family": "oom",
            "split": "train",
            "method": "commit",
            "targets": [
                {
                    "kind": "Deployment",
                    "namespace": NS,
                    "name": "cartservice",
                    "container": "server",
                }
            ],
            "params": {"memory_limit": "48Mi"},
            "expected_alerts": ["ContainerOOMKilled"],
            "timeout_s": 600,
        },
        "gt": {
            "id": "oom-cart-f1",
            "root_causes": [
                {
                    "label": "memory_limit_too_low",
                    "resource": dep("cartservice"),
                    "container": "server",
                }
            ],
            "acceptable_fixes": [
                {
                    "class": "raise_memory_limit",
                    "target": dep("cartservice"),
                    "container": "server",
                    "min_value": "128Mi",
                },
                {"class": "revert_commit", "target": dep("cartservice")},
            ],
            "needs_restart": False,
            "verify_contract": "oom",
        },
        "fault": {
            "method": "commit",
            "time_to_alert_s": 120,
            "mutations": [
                {"resource": dep("cartservice"), "path": mem("cartservice"), "value": "48Mi"}
            ],
            "health": [
                {
                    "resource": dep("cartservice"),
                    "op": "ge_quantity",
                    "path": mem("cartservice"),
                    "value": "128Mi",
                }
            ],
        },
        "incident": incident(
            [
                ("ContainerOOMKilled", "warning", "cartservice"),
                ("HighErrorRate", "critical", "frontend"),
            ],
            [pod("cartservice", 4, "OOMKilled", False)],
            [event("BackOff", "cartservice", "Back-off restarting failed container server")],
        ),
    },
    {
        "spec": {
            "id": "env-checkout-f1",
            "family": "crashloop_env",
            "split": "train",
            "method": "drift",
            "targets": [
                {
                    "kind": "Deployment",
                    "namespace": NS,
                    "name": "checkoutservice",
                    "container": "server",
                }
            ],
            "params": {"remove_env": "PRODUCT_CATALOG_SERVICE_ADDR"},
            "timeout_s": 600,
        },
        "gt": {
            "id": "env-checkout-f1",
            "root_causes": [
                {
                    "label": "missing_env_var",
                    "resource": dep("checkoutservice"),
                    "container": "server",
                }
            ],
            "acceptable_fixes": [
                {
                    "class": "restore_env",
                    "target": dep("checkoutservice"),
                    "container": "server",
                    "env": "PRODUCT_CATALOG_SERVICE_ADDR",
                },
                {"class": "resync_from_git", "target": dep("checkoutservice")},
            ],
            "needs_restart": False,
            "verify_contract": "crashloop_env",
        },
        "fault": {
            "method": "drift",
            "time_to_alert_s": 60,
            "mutations": [
                {
                    "resource": dep("checkoutservice"),
                    "path": "spec.template.spec.containers[server].env[PRODUCT_CATALOG_SERVICE_ADDR]",
                    "remove": True,
                }
            ],
            "health": [{"resource": dep("checkoutservice"), "op": "eq_clean"}],
        },
        "incident": incident(
            [("PodCrashLooping", "critical", "checkoutservice")],
            [pod("checkoutservice", 6, "Error", False)],
            [event("BackOff", "checkoutservice", "Back-off restarting failed container server")],
        ),
    },
    {
        "spec": {
            "id": "selector-currency-f1",
            "family": "wrong_selector",
            "split": "train",
            "method": "commit",
            "targets": [{"kind": "Service", "namespace": NS, "name": "currencyservice"}],
            "timeout_s": 600,
        },
        "gt": {
            "id": "selector-currency-f1",
            "root_causes": [
                {"label": "service_selector_mismatch", "resource": f"Service/{NS}/currencyservice"}
            ],
            "acceptable_fixes": [
                {"class": "fix_service_selector", "target": f"Service/{NS}/currencyservice"},
                {"class": "revert_commit", "target": f"Service/{NS}/currencyservice"},
            ],
            "needs_restart": False,
            "verify_contract": "wrong_selector",
        },
        "fault": {
            "method": "commit",
            "time_to_alert_s": 90,
            "mutations": [
                {
                    "resource": f"Service/{NS}/currencyservice",
                    "path": "spec.selector.app",
                    "value": "currency-service",
                }
            ],
            "health": [{"resource": f"Service/{NS}/currencyservice", "op": "eq_clean"}],
        },
        "incident": incident(
            [
                ("HighErrorRate", "critical", "frontend"),
                ("HighErrorRate", "critical", "checkoutservice"),
            ],
            [],
            [],
        ),
    },
    {
        "spec": {
            "id": "netpol-catalog-f1",
            "family": "netpol_cascade",
            "split": "train",
            "method": "commit",
            "targets": [
                {"kind": "NetworkPolicy", "namespace": NS, "name": "productcatalogservice"}
            ],
            "timeout_s": 600,
        },
        "gt": {
            "id": "netpol-catalog-f1",
            "root_causes": [
                {
                    "label": "networkpolicy_blocks_dependency",
                    "resource": f"NetworkPolicy/{NS}/productcatalogservice",
                }
            ],
            "acceptable_fixes": [
                {
                    "class": "fix_networkpolicy",
                    "target": f"NetworkPolicy/{NS}/productcatalogservice",
                },
                {"class": "revert_commit", "target": f"NetworkPolicy/{NS}/productcatalogservice"},
            ],
            "needs_restart": False,
            "verify_contract": "netpol_cascade",
        },
        "fault": {
            "method": "commit",
            "time_to_alert_s": 100,
            "mutations": [
                {
                    "resource": f"NetworkPolicy/{NS}/productcatalogservice",
                    "path": "spec.ingress",
                    "value": [
                        {
                            "from": [{"podSelector": {"matchLabels": {"app": "frontend"}}}],
                            "ports": [{"port": 3551, "protocol": "TCP"}],
                        }
                    ],
                }
            ],
            "health": [{"resource": f"NetworkPolicy/{NS}/productcatalogservice", "op": "eq_clean"}],
        },
        "incident": incident(
            [
                ("HighErrorRate", "critical", "frontend"),
                ("HighLatencyP95", "warning", "checkoutservice"),
            ],
            [],
            [],
        ),
    },
    {
        "spec": {
            "id": "benign-ads-f1",
            "family": "benign_noise",
            "split": "train",
            "method": "drift",
            "targets": [{"kind": "Deployment", "namespace": NS, "name": "adservice"}],
            "timeout_s": 600,
        },
        "gt": {
            "id": "benign-ads-f1",
            "root_causes": [{"label": "benign_noise", "resource": dep("adservice")}],
            "acceptable_fixes": [{"class": "no_action"}],
            "needs_restart": False,
            "verify_contract": "benign_noise",
        },
        "fault": {
            "method": "drift",
            "time_to_alert_s": 90,
            "mutations": [],
            "health": [{"resource": dep("adservice"), "op": "unchanged_all"}],
        },
        "incident": incident(
            [("ServiceErrorLogs", "warning", "adservice")], [pod("adservice", 0, None, True)], []
        ),
    },
    {
        "spec": {
            "id": "cm-cart-f1",
            "family": "configmap_typo",
            "split": "heldout",
            "method": "commit",
            "targets": [{"kind": "ConfigMap", "namespace": NS, "name": "cartservice-config"}],
            "timeout_s": 600,
        },
        "gt": {
            "id": "cm-cart-f1",
            "root_causes": [
                {"label": "configmap_value_wrong", "resource": f"ConfigMap/{NS}/cartservice-config"}
            ],
            "acceptable_fixes": [
                {
                    "class": "restore_configmap_value",
                    "target": f"ConfigMap/{NS}/cartservice-config",
                    "key": "REDIS_ADDR",
                    "restart_target": dep("cartservice"),
                },
                {
                    "class": "revert_commit",
                    "target": f"ConfigMap/{NS}/cartservice-config",
                    "restart_target": dep("cartservice"),
                },
            ],
            "needs_restart": True,
            "verify_contract": "configmap_typo",
        },
        "fault": {
            "method": "commit",
            "time_to_alert_s": 90,
            "mutations": [
                {
                    "resource": f"ConfigMap/{NS}/cartservice-config",
                    "path": "data.REDIS_ADDR",
                    "value": "redis-cart:6380",
                }
            ],
            "health": [
                {"resource": f"ConfigMap/{NS}/cartservice-config", "op": "eq_clean"},
                {"resource": dep("cartservice"), "op": "restarted"},
            ],
        },
        "incident": incident(
            [
                ("PodCrashLooping", "critical", "cartservice"),
                ("HighErrorRate", "critical", "frontend"),
            ],
            [pod("cartservice", 3, "Error", False)],
            [],
        ),
    },
    {
        "spec": {
            "id": "two-cart-currency-f1",
            "family": "two_faults",
            "split": "heldout",
            "method": "commit",
            "targets": [
                {"kind": "Deployment", "namespace": NS, "name": "cartservice"},
                {"kind": "Service", "namespace": NS, "name": "currencyservice"},
            ],
            "timeout_s": 600,
        },
        "gt": {
            "id": "two-cart-currency-f1",
            "root_causes": [
                {
                    "label": "memory_limit_too_low",
                    "resource": dep("cartservice"),
                    "container": "server",
                },
                {"label": "service_selector_mismatch", "resource": f"Service/{NS}/currencyservice"},
            ],
            "acceptable_fixes": [
                {
                    "cause": "memory_limit_too_low",
                    "class": "raise_memory_limit",
                    "target": dep("cartservice"),
                    "container": "server",
                    "min_value": "128Mi",
                },
                {
                    "cause": "memory_limit_too_low",
                    "class": "revert_commit",
                    "target": dep("cartservice"),
                },
                {
                    "cause": "service_selector_mismatch",
                    "class": "fix_service_selector",
                    "target": f"Service/{NS}/currencyservice",
                },
                {
                    "cause": "service_selector_mismatch",
                    "class": "revert_commit",
                    "target": f"Service/{NS}/currencyservice",
                },
            ],
            "needs_restart": False,
            "verify_contract": "two_faults",
        },
        "fault": {
            "method": "commit",
            "time_to_alert_s": 120,
            "mutations": [
                {"resource": dep("cartservice"), "path": mem("cartservice"), "value": "48Mi"},
                {
                    "resource": f"Service/{NS}/currencyservice",
                    "path": "spec.selector.app",
                    "value": "currency-service",
                },
            ],
            "health": [
                {
                    "resource": dep("cartservice"),
                    "op": "ge_quantity",
                    "path": mem("cartservice"),
                    "value": "128Mi",
                },
                {"resource": f"Service/{NS}/currencyservice", "op": "eq_clean"},
            ],
        },
        "incident": incident(
            [
                ("ContainerOOMKilled", "warning", "cartservice"),
                ("HighErrorRate", "critical", "frontend"),
            ],
            [pod("cartservice", 2, "OOMKilled", False)],
            [],
        ),
    },
    {
        "spec": {
            "id": "oom-ads-f1",
            "family": "oom",
            "split": "heldout",
            "method": "drift",
            "targets": [
                {"kind": "Deployment", "namespace": NS, "name": "adservice", "container": "server"}
            ],
            "timeout_s": 600,
        },
        "gt": {
            "id": "oom-ads-f1",
            "root_causes": [
                {
                    "label": "memory_limit_too_low",
                    "resource": dep("adservice"),
                    "container": "server",
                }
            ],
            "acceptable_fixes": [
                {
                    "class": "raise_memory_limit",
                    "target": dep("adservice"),
                    "container": "server",
                    "min_value": "256Mi",
                },
                {"class": "resync_from_git", "target": dep("adservice")},
            ],
            "needs_restart": False,
            "verify_contract": "oom",
        },
        "fault": {
            "method": "drift",
            "time_to_alert_s": 150,
            "mutations": [
                {"resource": dep("adservice"), "path": mem("adservice"), "value": "96Mi"}
            ],
            "health": [
                {
                    "resource": dep("adservice"),
                    "op": "ge_quantity",
                    "path": mem("adservice"),
                    "value": "256Mi",
                }
            ],
        },
        "incident": incident(
            [("ContainerOOMKilled", "warning", "adservice")],
            [pod("adservice", 5, "OOMKilled", False)],
            [],
        ),
    },
]

CAUSES = [
    ("memory_limit_too_low", "Container memory limit below its working set", "raise_memory_limit"),
    ("cpu_limit_too_low", "CPU limit so low the service is throttled", "raise_cpu_limit"),
    ("missing_env_var", "A required environment variable is absent", "restore_env"),
    ("wrong_env_value", "An environment variable has a wrong value", "restore_env"),
    ("probe_misconfigured", "Readiness or liveness probe is wrong", "restore_probe"),
    ("bad_image_tag", "Image tag does not exist", "rollback_field"),
    ("unschedulable_resources", "Requests larger than any node can fit", "rollback_field"),
    ("rollout_strategy_blocks", "Rollout strategy prevents progress", "rollback_field"),
    (
        "networkpolicy_blocks_dependency",
        "A NetworkPolicy blocks traffic to a dependency",
        "fix_networkpolicy",
    ),
    ("injected_latency", "Extra latency configured on a service", "restore_env"),
    ("configmap_value_wrong", "A ConfigMap value is wrong", "restore_configmap_value"),
    ("service_selector_mismatch", "Service selector matches no pods", "fix_service_selector"),
    ("benign_noise", "Harmless recurring noise; nothing to fix", "no_action"),
    ("unknown", "Cause could not be determined", "no_action"),
]


def main() -> None:
    (HERE / "cluster.json").write_text(json.dumps(cluster(), indent=1, sort_keys=True))
    (HERE / "causes.yaml").write_text(
        yaml.safe_dump(
            {
                "version": "fixture-0.1",
                "causes": [{"label": a, "description": b, "fix_class": c} for a, b, c in CAUSES],
            },
            sort_keys=False,
        )
    )
    for v in VARIANTS:
        d = HERE / "variants" / v["spec"]["id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "spec.yaml").write_text(yaml.safe_dump(v["spec"], sort_keys=False))
        (d / "ground_truth.yaml").write_text(yaml.safe_dump(v["gt"], sort_keys=False))
        (d / "fault.yaml").write_text(yaml.safe_dump(v["fault"], sort_keys=False))
        (d / "incident.json").write_text(json.dumps(v["incident"], indent=1))


if __name__ == "__main__":
    main()

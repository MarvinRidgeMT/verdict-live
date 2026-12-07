"""Transforms make sync applies to the kustomize output before server-side apply.

- add_config_hashes: each workload whose pods read a ConfigMap from this build (env
  configMapKeyRef, envFrom configMapRef, configMap volume) gets a pod-template
  annotation with a hash of those ConfigMaps' data. Env and files from a ConfigMap are
  read at pod start, so without this a committed ConfigMap fix would never reach the
  running pods. The hash changes only when the data changes, so other commits do not
  restart anything.
- split_namespaces: Namespace objects first, so namespaced objects never race them.
- cap_lite_cpu_requests: when VERDICT_PROFILE=lite (the two-CPU GitHub runner), cap existing
  workload CPU requests at 20m. Limits and every normal demo/eval manifest stay unchanged.

CLI (used by platform/sync.sh):
    python scripts/sync_transform.py <built.yaml> <namespaces-out.yaml> <rest-out.yaml>
    prints "<kind> <namespace> <name>" for every workload to wait on.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Iterator

import yaml

CONFIG_HASH_ANNOTATION = "verdict/config-hash"
WORKLOAD_KINDS = ("Deployment", "StatefulSet", "DaemonSet")
LITE_CPU_REQUEST_M = 20


def _configmap_refs(pod_spec: dict) -> Iterator[str]:
    for c in pod_spec.get("initContainers", []) + pod_spec.get("containers", []):
        for env in c.get("env", []):
            ref = (env.get("valueFrom") or {}).get("configMapKeyRef")
            if ref:
                yield ref["name"]
        for src in c.get("envFrom", []):
            if "configMapRef" in src:
                yield src["configMapRef"]["name"]
    for vol in pod_spec.get("volumes", []):
        if "configMap" in vol:
            yield vol["configMap"]["name"]


def add_config_hashes(docs: list[dict]) -> list[dict]:
    """Return new docs with CONFIG_HASH_ANNOTATION set on workloads that read ConfigMaps."""
    configmaps = {
        (d["metadata"].get("namespace"), d["metadata"]["name"]): {
            "data": d.get("data") or {},
            "binaryData": d.get("binaryData") or {},
        }
        for d in docs
        if d["kind"] == "ConfigMap"
    }
    out = []
    for doc in docs:
        if doc["kind"] not in WORKLOAD_KINDS:
            out.append(doc)
            continue
        ns = doc["metadata"].get("namespace")
        template = doc["spec"]["template"]
        names = sorted({n for n in _configmap_refs(template["spec"]) if (ns, n) in configmaps})
        if not names:
            out.append(doc)
            continue
        payload = json.dumps([[n, configmaps[(ns, n)]] for n in names], sort_keys=True)
        digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
        new_meta = {
            **template.get("metadata", {}),
            "annotations": {
                **(template.get("metadata", {}).get("annotations") or {}),
                CONFIG_HASH_ANNOTATION: digest,
            },
        }
        new_template = {**template, "metadata": new_meta}
        out.append({**doc, "spec": {**doc["spec"], "template": new_template}})
    return out


def split_namespaces(docs: list[dict]) -> tuple[list[dict], list[dict]]:
    namespaces = [d for d in docs if d["kind"] == "Namespace"]
    rest = [d for d in docs if d["kind"] != "Namespace"]
    return namespaces, rest


def _millicpu(value: object) -> int | None:
    raw = str(value).strip()
    try:
        if raw.endswith("m"):
            return int(raw[:-1])
        return int(float(raw) * 1000)
    except ValueError:
        return None


def cap_lite_cpu_requests(docs: list[dict], cap_m: int = LITE_CPU_REQUEST_M) -> list[dict]:
    """Cap existing pod CPU requests for the CI-only lite profile.

    The public GitHub runner has two allocatable CPUs. Kubernetes control-plane pods plus the
    normal workload requests fill both CPUs before seven workloads schedule. Lite CI only checks
    cluster construction/status, so it uses smaller requests without changing runtime limits or
    the manifests used by demos, faults, or evaluation.
    """
    out = []
    for doc in docs:
        if doc["kind"] not in WORKLOAD_KINDS:
            out.append(doc)
            continue
        new_doc = {**doc, "spec": {**doc["spec"]}}
        template = {**doc["spec"]["template"]}
        pod_spec = {**template["spec"]}
        for key in ("initContainers", "containers"):
            containers = []
            for container in pod_spec.get(key, []):
                resources = container.get("resources") or {}
                requests = resources.get("requests") or {}
                cpu_m = _millicpu(requests.get("cpu")) if "cpu" in requests else None
                if cpu_m is not None and cpu_m > cap_m:
                    requests = {**requests, "cpu": f"{cap_m}m"}
                    resources = {**resources, "requests": requests}
                    container = {**container, "resources": resources}
                containers.append(container)
            if key in pod_spec:
                pod_spec[key] = containers
        template["spec"] = pod_spec
        new_doc["spec"]["template"] = template
        out.append(new_doc)
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 64
    built, ns_out, rest_out = argv
    with open(built, encoding="utf-8") as fh:
        docs = [d for d in yaml.safe_load_all(fh) if d]
    docs = add_config_hashes(docs)
    if os.environ.get("VERDICT_PROFILE") == "lite":
        docs = cap_lite_cpu_requests(docs)
    namespaces, rest = split_namespaces(docs)
    with open(ns_out, "w", encoding="utf-8") as fh:
        yaml.safe_dump_all(namespaces, fh, sort_keys=False)
    with open(rest_out, "w", encoding="utf-8") as fh:
        yaml.safe_dump_all(rest, fh, sort_keys=False)
    for d in rest:
        if d["kind"] in WORKLOAD_KINDS:
            meta = d["metadata"]
            print(d["kind"].lower(), meta.get("namespace", "default"), meta["name"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

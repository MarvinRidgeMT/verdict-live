"""Render the fix-test copy: the patched target Deployment rewritten for `verdict-shadow`.

The copy keeps the image, env, probes and limits of the patched Deployment, but:
- lives in `verdict-shadow` as `<name>-shadow` with 1 replica;
- carries only `{app: <name>-shadow, verdict/copy: <id>}` labels, so no production Service
  selects it;
- reaches real dependencies in `boutique` by fully qualified DNS name;
- talks to a throwaway `redis-cart-shadow` instead of production `redis-cart`;
- runs with tracing off (`ENABLE_TRACING=0`), so its spans can't move production
  spanmetrics or fire alerts mid-incident;
- requests no more CPU/memory than the original (Git HEAD before the patch);
- gets no service-account token and no `verdict/*` annotations.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from verify.shadow.manifests import DEFAULT_NAMESPACE, ObjKey
from verify.shadow.scope import VERDICT_ANNOTATION_PREFIX

SHADOW_NAMESPACE = "verdict-shadow"
SHADOW_SUFFIX = "-shadow"
COPY_LABEL = "verdict/copy"
APP_LABEL = "app"
ADDRESS_ENV_SUFFIX = "_ADDR"
CLUSTER_DOMAIN = "svc.cluster.local"
# Online Boutique's tracing switch; the copy always runs with tracing off.
TRACING_ENV = "ENABLE_TRACING"
TRACING_OFF = "0"

# Stateful dependencies a copy must never write to, and their throwaway stand-ins.
STATEFUL_SUBSTITUTES = {"redis-cart": "redis-cart-shadow"}
# Env/ConfigMap keys that address a stateful dependency. Their value must be a hostname form
# we can redirect (never an IP or a foreign domain), wherever the value comes from.
STATEFUL_ENV_KEYS = frozenset({"REDIS_ADDR"})

_SHORT_ADDRESS = re.compile(r"^([a-z0-9](?:[-a-z0-9]*[a-z0-9])?):(\d{1,5})$")
_STATEFUL_ADDRESS = re.compile(
    r"^(?P<host>[a-z0-9-]+)(?:\.boutique(?:\.svc(?:\.cluster\.local)?)?)?:(?P<port>\d{1,5})$"
)
_STATEFUL_ANYWHERE = re.compile(
    r"(?<![-\w.])(?:"
    + "|".join(map(re.escape, STATEFUL_SUBSTITUTES))
    + r")(?:\.boutique(?:\.svc(?:\.cluster\.local)?)?)?(?![-\w])"
)
_QUANTITY = re.compile(r"^([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(Ki|Mi|Gi|Ti|Pi|Ei|m|k|M|G|T|P|E)?$")
_MULTIPLIERS = {
    None: Decimal(1),
    "m": Decimal("0.001"),
    "k": Decimal(10) ** 3,
    "M": Decimal(10) ** 6,
    "G": Decimal(10) ** 9,
    "T": Decimal(10) ** 12,
    "P": Decimal(10) ** 15,
    "E": Decimal(10) ** 18,
    "Ki": Decimal(2) ** 10,
    "Mi": Decimal(2) ** 20,
    "Gi": Decimal(2) ** 30,
    "Ti": Decimal(2) ** 40,
    "Pi": Decimal(2) ** 50,
    "Ei": Decimal(2) ** 60,
}


class ShadowRenderError(ValueError):
    """The copy can't be rendered; the message says why."""


@dataclass(frozen=True)
class ShadowBundle:
    objects: tuple[dict[str, Any], ...]
    substitutions: tuple[str, ...]


def parse_quantity(text: Any) -> Decimal:
    """Kubernetes resource quantity -> Decimal (`100m` -> 0.1, `64Mi` -> 67108864)."""
    match = _QUANTITY.match(str(text).strip())
    if not match:
        raise ShadowRenderError(f"unreadable resource quantity {text!r}")
    try:
        return Decimal(match.group(1)) * _MULTIPLIERS[match.group(2)]
    except InvalidOperation as exc:
        raise ShadowRenderError(f"unreadable resource quantity {text!r}") from exc


def selects(service: dict[str, Any], pod_labels: dict[str, str], pod_namespace: str) -> bool:
    """True if `service` would route traffic to a pod with these labels in that namespace."""
    namespace = (service.get("metadata") or {}).get("namespace") or DEFAULT_NAMESPACE
    selector = (service.get("spec") or {}).get("selector") or {}
    if namespace != pod_namespace or not selector:
        return False
    return all(pod_labels.get(k) == v for k, v in selector.items())


class _Renderer:
    def __init__(self, all_after: dict[ObjKey, dict[str, Any]], fixtest_id: str) -> None:
        self.all_after = all_after
        self.fixtest_id = fixtest_id
        self.substitutions: list[str] = []

    def labels(self, name: str) -> dict[str, str]:
        return {APP_LABEL: name, COPY_LABEL: self.fixtest_id}

    def metadata(self, name: str, labels: dict[str, str] | None = None) -> dict[str, Any]:
        return {
            "name": name,
            "namespace": SHADOW_NAMESPACE,
            "labels": labels or {COPY_LABEL: self.fixtest_id},
        }

    def address(self, value: str) -> str:
        stateful = _STATEFUL_ADDRESS.match(value)
        if stateful and stateful.group("host") in STATEFUL_SUBSTITUTES:
            value = f"{stateful.group('host')}:{stateful.group('port')}"
        match = _SHORT_ADDRESS.match(value)
        if not match or match.group(1) == "localhost":
            return value
        host, port = match.groups()
        if host in STATEFUL_SUBSTITUTES:
            stand_in = STATEFUL_SUBSTITUTES[host]
            note = f"{host} -> {stand_in} (throwaway, in {SHADOW_NAMESPACE})"
            if note not in self.substitutions:
                self.substitutions.append(note)
            return f"{stand_in}:{port}"
        return f"{host}.{DEFAULT_NAMESPACE}.{CLUSTER_DOMAIN}:{port}"

    def stateful_address(self, key: str, value: str) -> str:
        """Redirect a stateful address to its stand-in; refuse anything we can't redirect.

        A wrong host (e.g. `redis-kart`) is kept, qualified, so a wrong fix still fails.
        """
        match = _STATEFUL_ADDRESS.match(value)
        if not match:
            raise ShadowRenderError(
                f"{key}={value!r} can't be redirected to a throwaway stand-in, so the copy "
                "could reach production state"
            )
        return self.address(f"{match.group('host')}:{match.group('port')}")

    def _configmap_value(self, ref: dict[str, Any], key: str) -> str:
        cm = self.all_after.get(ObjKey("ConfigMap", DEFAULT_NAMESPACE, str(ref.get("name"))))
        data = (cm or {}).get("data") or {}
        if ref.get("key") not in data:
            raise ShadowRenderError(f"{key} reads a ConfigMap key that doesn't exist")
        return str(data[ref["key"]])

    def env_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(entry)
        name = str(out.get("name", ""))
        if name in STATEFUL_ENV_KEYS:
            if "value" in out:
                return {**out, "value": self.stateful_address(name, str(out["value"]))}
            ref = (out.get("valueFrom") or {}).get("configMapKeyRef")
            if not ref:
                raise ShadowRenderError(f"{name} comes from a source the copy can't check")
            # Resolve to a checked literal, whatever key the ConfigMap stores it under.
            value = self._configmap_value(ref, name)
            return {"name": name, "value": self.stateful_address(name, value)}
        if name.endswith(ADDRESS_ENV_SUFFIX) and "value" in out:
            out["value"] = self.address(str(out["value"]))
        ref = (out.get("valueFrom") or {}).get("configMapKeyRef")
        if ref and ref.get("name"):
            ref["name"] = ref["name"] + SHADOW_SUFFIX
        return out

    def container(self, after: dict[str, Any], before: dict[str, Any] | None) -> dict[str, Any]:
        out = copy.deepcopy(after)
        if "env" in out:
            out["env"] = [self.env_entry(e) for e in out["env"]]
        for source in out.get("envFrom") or []:
            if (source.get("configMapRef") or {}).get("name"):
                source["configMapRef"]["name"] += SHADOW_SUFFIX
        out["resources"] = clamp_requests(
            out.get("resources") or {}, (before or {}).get("resources") or {}
        )
        return self.tracing_off(after, out)

    def _envfrom_tracing_value(self, container: dict[str, Any]) -> str | None:
        for source in container.get("envFrom") or []:
            name = (source.get("configMapRef") or {}).get("name")
            cm = self.all_after.get(ObjKey("ConfigMap", DEFAULT_NAMESPACE, str(name)))
            data = (cm or {}).get("data") or {}
            if TRACING_ENV in data:
                return str(data[TRACING_ENV])
        return None

    def tracing_off(self, original: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
        """Force ENABLE_TRACING=0 so the copy's spans never reach production spanmetrics.

        Every v0.10.7 service enables tracing only when ENABLE_TRACING == "1" and reads
        COLLECTOR_SERVICE_ADDR only then, so the address is left as is. An explicit env
        entry overrides one from envFrom.
        """
        off = {"name": TRACING_ENV, "value": TRACING_OFF}
        entries = out.get("env") or []
        explicit = [e for e in entries if e.get("name") == TRACING_ENV]
        if explicit:
            if explicit[0] == off:
                return out
            out["env"] = [dict(off) if e.get("name") == TRACING_ENV else e for e in entries]
        elif self._envfrom_tracing_value(original) not in (None, TRACING_OFF):
            out["env"] = [*entries, dict(off)]
        else:
            return out
        self.substitutions.append(
            f"tracing off: {TRACING_ENV}={TRACING_OFF} on container {out.get('name')}"
        )
        return out

    def _configmap_entry(self, key: str, value: Any) -> Any:
        if key in STATEFUL_ENV_KEYS:
            return self.stateful_address(key, str(value))
        return self.address(str(value)) if key.endswith(ADDRESS_ENV_SUFFIX) else value

    def configmap(self, cm: dict[str, Any]) -> dict[str, Any]:
        data = {k: self._configmap_entry(str(k), v) for k, v in (cm.get("data") or {}).items()}
        out: dict[str, Any] = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": self.metadata(cm["metadata"]["name"] + SHADOW_SUFFIX),
            "data": data,
        }
        if cm.get("binaryData"):
            out["binaryData"] = copy.deepcopy(cm["binaryData"])
        return out


def _effective_request(resources: dict[str, Any], resource: str) -> Any:
    """What Kubernetes reserves: the request, or the limit when no request is set."""
    requests = resources.get("requests") or {}
    if resource in requests and requests[resource] is not None:
        return requests[resource]
    return (resources.get("limits") or {}).get(resource)


def clamp_requests(after: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    """Keep the patched limits; write explicit requests no larger than the original's.

    Per resource, the request is min(patched effective request, original effective
    request), where "effective" means the request or else the limit. A resource the
    original never reserved gets an explicit "0", so Kubernetes can't default it to the
    (possibly raised) limit.
    """
    out = copy.deepcopy(after)
    resources = [*(after.get("requests") or {}), *(after.get("limits") or {})]
    requests: dict[str, Any] = {}
    for resource in dict.fromkeys(resources):
        patched = _effective_request(after, resource)
        original = _effective_request(before, resource)
        original = "0" if original is None else original
        keep = parse_quantity(patched) <= parse_quantity(original)
        requests[resource] = patched if keep else original
    if requests:
        out["requests"] = requests
    return out


def _pod_spec(r: _Renderer, after: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    pod = copy.deepcopy(after["spec"]["template"]["spec"])
    pod.pop("serviceAccountName", None)
    pod.pop("serviceAccount", None)
    pod["automountServiceAccountToken"] = False
    before_pod = before["spec"]["template"]["spec"]
    for field in ("containers", "initContainers"):
        originals = {c.get("name"): c for c in before_pod.get(field) or []}
        if field in pod:
            pod[field] = [r.container(c, originals.get(c.get("name"))) for c in pod[field]]
    for volume in pod.get("volumes") or []:
        if (volume.get("configMap") or {}).get("name"):
            volume["configMap"]["name"] += SHADOW_SUFFIX
        for source in (volume.get("projected") or {}).get("sources") or []:
            if (source.get("configMap") or {}).get("name"):
                source["configMap"]["name"] += SHADOW_SUFFIX
    return pod


def _deployment(r: _Renderer, after: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    name = after["metadata"]["name"] + SHADOW_SUFFIX
    labels = r.labels(name)
    template_meta = after["spec"]["template"].get("metadata") or {}
    annotations = {
        k: v
        for k, v in (template_meta.get("annotations") or {}).items()
        if not str(k).startswith(VERDICT_ANNOTATION_PREFIX)
    }
    template: dict[str, Any] = {
        "metadata": {"labels": dict(labels)},
        "spec": _pod_spec(r, after, before),
    }
    if annotations:
        template["metadata"]["annotations"] = annotations
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": r.metadata(name, labels),
        "spec": {"replicas": 1, "selector": {"matchLabels": dict(labels)}, "template": template},
    }


def _stand_in(r: _Renderer, original: str, stand_in: str) -> list[dict[str, Any]]:
    source = r.all_after.get(ObjKey("Deployment", DEFAULT_NAMESPACE, original))
    if source is None:
        raise ShadowRenderError(
            f"can't substitute {original}: no {original} Deployment in "
            "platform/manifests to copy the image from"
        )
    labels = r.labels(stand_in)
    pod = copy.deepcopy(source["spec"]["template"]["spec"])
    containers = [{k: v for k, v in c.items() if k != "volumeMounts"} for c in pod["containers"]]
    first = containers[0]
    if pod.get("volumes") or []:
        mount_name = pod["volumes"][0]["name"]
        first["volumeMounts"] = [{"name": mount_name, "mountPath": "/data"}]
        volumes = [{"name": mount_name, "emptyDir": {}}]
    else:
        volumes = []
    port = (first.get("ports") or [{}])[0].get("containerPort", 6379)
    spec: dict[str, Any] = {"automountServiceAccountToken": False, "containers": containers}
    if volumes:
        spec["volumes"] = volumes
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": r.metadata(stand_in, labels),
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": dict(labels)},
            "template": {"metadata": {"labels": dict(labels)}, "spec": spec},
        },
    }
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": r.metadata(stand_in, labels),
        "spec": {
            "type": "ClusterIP",
            "selector": dict(labels),
            "ports": [{"name": "tcp", "port": port, "targetPort": port}],
        },
    }
    return [deployment, service]


def render_shadow(
    target_after: dict[str, Any],
    target_before: dict[str, Any],
    configmaps_after: dict[ObjKey, dict[str, Any]],
    all_after: dict[ObjKey, dict[str, Any]],
    fixtest_id: str,
) -> ShadowBundle:
    """Build every object the copy needs. Inputs are never modified."""
    r = _Renderer(all_after, fixtest_id)
    objects = [r.configmap(cm) for _, cm in sorted(configmaps_after.items())]
    objects.append(_deployment(r, target_after, target_before))
    for original, stand_in in STATEFUL_SUBSTITUTES.items():
        if any(note.startswith(f"{original} ->") for note in r.substitutions):
            objects.extend(_stand_in(r, original, stand_in))
    leftover = _STATEFUL_ANYWHERE.search(json.dumps(objects))
    if leftover:
        raise ShadowRenderError(
            f"the copy would still reach production {leftover.group(0)}; refusing to render"
        )
    return ShadowBundle(objects=tuple(objects), substitutions=tuple(r.substitutions))

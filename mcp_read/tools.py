"""verdict-read tool implementations as plain functions over injectable backends.

Each function returns the tool body as text; ``server.py`` adds docstrings, output caps,
run-log lines and evidence ids. Nothing in this module (or anything it calls) writes to the
cluster or to Git.
"""

from __future__ import annotations

import copy
import difflib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import yaml

from mcp_read import kube as k
from mcp_read.gitread import GitReader
from mcp_read.jaeger import JaegerClient, is_telemetry_noise, now_s, span_tree, trace_summary
from mcp_read.prom import PromClient, summarize_instant, summarize_range
from mcp_read.sanitize import scrub
from mcp_read.timeutil import now_utc

MAX_SINCE_MINUTES = 360
MAX_GIT_SINCE_MINUTES = 60 * 24 * 14
MAX_LOG_TAIL = 2000
LOG_LIMIT_BYTES = 2_000_000
GREP_SCAN_LINES = 5000

_STRIP_ANNOTATIONS = ("kubectl.kubernetes.io/last-applied-configuration",)


@dataclass
class Backends:
    kube: k.KubeReader
    prom: PromClient
    jaeger: JaegerClient
    git: GitReader
    default_namespace: str = "boutique"
    extra: dict[str, Any] = field(default_factory=dict)


def _clamp(value: Any, lo: int, hi: int, name: str) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    return max(lo, min(hi, num))


def _table(rows: list[dict[str, Any]], cols: list[str]) -> str:
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    head = "  ".join(c.upper().ljust(widths[c]) for c in cols)
    body = ["  ".join(str(r.get(c, "")).ljust(widths[c]) for c in cols) for r in rows]
    return "\n".join([head, *body])


# -- Kubernetes ----------------------------------------------------------------------------------


def list_pods(b: Backends, namespace: str) -> str:
    ns = k.validate_namespace(namespace)
    pods = b.kube.list_objects("Pod", ns)
    if not pods:
        return f"no pods in namespace {ns}"
    owners = k.replicaset_owners(b.kube.list_objects("ReplicaSet", ns))
    now = now_utc()
    rows = sorted((k.pod_summary(p, owners, now) for p in pods), key=lambda r: r["name"])
    unhealthy = sum(1 for r in rows if r["status"] != "Running" or not _all_ready(r["ready"]))
    return f"{len(rows)} pods in {ns}; {unhealthy} not Running+Ready\n" + _table(
        rows, ["name", "owner", "phase", "status", "ready", "restarts", "age", "node"]
    )


def _all_ready(ready: str) -> bool:
    have, _, want = ready.partition("/")
    return have == want and want != "0"


def strip_object(obj: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(obj)
    meta = out.get("metadata", {})
    for key in ("managedFields", "resourceVersion", "uid", "selfLink"):
        meta.pop(key, None)
    ann = meta.get("annotations")
    if isinstance(ann, dict):
        for key in _STRIP_ANNOTATIONS:
            ann.pop(key, None)
        if not ann:
            meta.pop("annotations", None)
    return scrub(out)


def get_resource(b: Backends, kind: str, name: str, namespace: str) -> str:
    canon = k.canonical_kind(kind)
    if canon == "Secret":
        raise PermissionError("Secrets are not available through verdict-read.")
    if canon not in k.GET_RESOURCE_KINDS:
        raise ValueError(f"kind {kind!r} not allowed; use one of {', '.join(k.GET_RESOURCE_KINDS)}")
    obj = b.kube.get_object(
        canon, name, None if canon == "Node" else k.validate_namespace(namespace)
    )
    if obj.get("kind") == "Secret":  # defence in depth
        raise PermissionError("Secrets are not available through verdict-read.")
    where = "" if canon == "Node" else f" in {namespace}"
    return f"{canon}/{name}{where}\n" + yaml.safe_dump(
        strip_object(obj), sort_keys=False, width=120
    )


def get_events(b: Backends, namespace: str, since_minutes: int, involved_object: str | None) -> str:
    ns = k.validate_namespace(namespace)
    minutes = _clamp(since_minutes, 1, MAX_SINCE_MINUTES, "since_minutes")
    events = k.normalize_events(
        b.kube.list_objects("Event", ns),
        since=now_utc() - timedelta(minutes=minutes),
        involved_object=involved_object,
    )
    scope = f" for {involved_object}" if involved_object else ""
    if not events:
        return f"no events in {ns} in the last {minutes} min{scope}"
    lines = [f"{len(events)} distinct events in {ns}, last {minutes} min{scope} (oldest first)"]
    for e in events:
        obj = e["object"]
        lines.append(
            f"{e['ts']}  {e['type'] or '-'}  {e['reason'] or '-'}  "
            f"{obj['kind']}/{obj['name']}  x{e['count']}  {e['message']}"
        )
    return "\n".join(lines)


def get_logs(
    b: Backends,
    pod: str,
    container: str | None,
    since_minutes: int,
    tail: int,
    previous: bool,
    grep: str | None,
    namespace: str,
) -> str:
    ns = k.validate_namespace(namespace)
    k.validate_name(pod)
    minutes = _clamp(since_minutes, 1, MAX_SINCE_MINUTES, "since_minutes")
    tail_n = _clamp(tail, 1, MAX_LOG_TAIL, "tail")
    pod_obj = b.kube.get_object("Pod", pod, ns)
    names = [c.get("name") for c in pod_obj.get("spec", {}).get("containers", [])]
    if container is None:
        if not names:
            raise ValueError(f"pod {pod} has no containers")
        container = names[0]
    elif container not in names:
        raise ValueError(f"container {container!r} not in pod {pod}; containers: {names}")
    text = b.kube.pod_logs(
        ns,
        pod,
        container,
        minutes * 60,
        GREP_SCAN_LINES if grep else tail_n,
        bool(previous),
        LOG_LIMIT_BYTES,
    )
    lines = text.splitlines()
    if grep:
        matcher = _grep_matcher(grep)
        lines = [ln for ln in lines if matcher(ln)]
    lines = lines[-tail_n:]
    which = "previous" if previous else "current"
    filt = f", grep={grep!r}" if grep else ""
    header = (
        f"logs {ns}/{pod}/{container} ({which} instance, last {minutes} min, "
        f"{len(lines)} lines{filt}; newest last)"
    )
    body = header + ("\n" + "\n".join(lines) if lines else "\n(no matching lines)")
    # Optional backend note about where these lines come from (the offline snapshot replay
    # uses it to say a multi-container pod's lines are mixed); added after grep and tail so
    # neither can drop it, and never counted as a log line.
    note_fn = b.extra.get("log_note")
    note = note_fn(ns, pod) if note_fn else None
    return body + (f"\n{note}" if note else "")


def _grep_matcher(pattern: str) -> Callable[[str], bool]:
    """Case-insensitive literal substrings; ``a|b`` matches either. No regex: the pattern comes
    from model output and a regex could backtrack catastrophically (ReDoS) over 5000 lines."""
    if len(pattern) > 200:
        raise ValueError("grep pattern longer than 200 characters")
    needles = [n.strip().lower() for n in pattern.split("|") if n.strip()]
    if not needles:
        raise ValueError("grep pattern is empty")
    return lambda line: any(n in line.lower() for n in needles)


# -- Prometheus ----------------------------------------------------------------------------------


def prom_query(b: Backends, promql: str, minutes: int, step_s: int) -> str:
    minutes_n = int(minutes)
    step = _clamp(step_s, 5, 3600, "step_s")
    data = b.prom.range_query(promql, minutes=minutes_n, step_s=step)
    return f"range query, last {minutes_n} min: {promql}\n" + summarize_range(data, step)


def prom_instant(b: Backends, promql: str) -> str:
    return f"instant query: {promql}\n" + summarize_instant(b.prom.instant_query(promql))


# -- Jaeger --------------------------------------------------------------------------------------


def jaeger_search(
    b: Backends, service: str, errors_only: bool, lookback_minutes: int, limit: int
) -> str:
    minutes = _clamp(lookback_minutes, 1, MAX_SINCE_MINUTES, "lookback_minutes")
    limit_n = _clamp(limit, 1, 20, "limit")
    known = b.jaeger.services()
    if service not in known:
        raise ValueError(f"unknown service {service!r}; Jaeger knows: {', '.join(known)}")
    end = now_s()
    # Over-fetch: OTLP exporter self-traces (telemetry noise) are dropped before the limit.
    traces = b.jaeger.search(service, end - minutes * 60, end, limit_n * 3, errors_only)
    real = [s for s in map(trace_summary, traces) if not is_telemetry_noise(s)][:limit_n]
    summaries = sorted(real, key=lambda s: s.get("start") or "")
    kind = "error traces" if errors_only else "traces"
    if not summaries:
        return f"no {kind} for {service} in the last {minutes} min"
    lines = [f"{len(summaries)} {kind} for {service}, last {minutes} min (oldest first)"]
    for s in summaries:
        lines.append(
            f"- {s['trace_id']} root={s['root']} start={s['start']} "
            f"duration={s['duration_ms']}ms spans={s['spans']} "
            f"error_spans={s['error_spans']} services={','.join(s['services'])}"
            + (f" first_error={s['first_error']}" if s.get("first_error") else "")
        )
    return "\n".join(lines)


def jaeger_trace(b: Backends, trace_id: str) -> str:
    trace = b.jaeger.trace(trace_id.strip())
    s = trace_summary(trace)
    head = (
        f"trace {s['trace_id']} root={s['root']} start={s['start']} "
        f"duration={s['duration_ms']}ms spans={s['spans']} error_spans={s['error_spans']}"
    )
    return head + "\n" + "\n".join(span_tree(trace))


# -- Git -----------------------------------------------------------------------------------------


def _deployed_ref(b: Backends) -> str:
    """Resolve the commit the cluster runs: the sync stamp, honoured only inside the Git-resolved
    run branch history (GitReader.resolve_ref), else that branch tip."""
    try:
        stamp = k.deployed_commit(b.kube, [b.default_namespace])
    except (k.KubeError, ValueError, OSError, RuntimeError):
        stamp = None
    return b.git.resolve_ref(stamp)


def git_log(b: Backends, path: str, since_minutes: int, limit: int) -> str:
    minutes = _clamp(since_minutes, 1, MAX_GIT_SINCE_MINUTES, "since_minutes")
    limit_n = _clamp(limit, 1, 100, "limit")
    ref = _deployed_ref(b)
    commits = b.git.log(path, since=now_utc() - timedelta(minutes=minutes), limit=limit_n, ref=ref)
    if not commits:
        return f"no commits touching {path} in the last {minutes} min (at {ref[:12]})"
    lines = [
        f"{len(commits)} commits touching {path}, last {minutes} min, newest first "
        f"(deployed ref {ref})"
    ]
    for c in commits:
        msg = c["message"].splitlines()[0] if c["message"] else ""
        lines.append(f"- {c['sha']} {c['ts']} {c['author']}: {msg}")
        lines.extend(f"    {f}" for f in c["files"])
    return "\n".join(lines)


def git_show(b: Backends, sha: str, path: str | None) -> str:
    # Only commits reachable from the ref git_log reads, so git_show sees what git_log lists.
    sha = sha.strip() if isinstance(sha, str) else sha
    shown = b.git.show(sha, path, ref=_deployed_ref(b))
    if shown is None:
        return f"commit {sha}: not available (no readable files in this commit)"
    return shown


# kinds whose live-only fields are not defaulted by the API server, so extra live keys are drift
_STRICT_KEYS = {
    "resources",
    "limits",
    "requests",
    "env",
    "envFrom",
    "data",
    "binaryData",
    "selector",
    "matchLabels",
    "podSelector",
    "ingress",
    "egress",
    "livenessProbe",
    "readinessProbe",
    "startupProbe",
    "image",
    "command",
    "args",
    "replicas",
    "nodeSelector",
    "ports",
    "policyTypes",
    "valueFrom",
    "configMapKeyRef",
}
# Strict keys the API server fills in when Git omits them: only a non-default value is drift.
_API_DEFAULTS = {"replicas": 1}
_ALL_LIVE_CHILDREN = {"limits", "requests", "data", "binaryData", "matchLabels", "nodeSelector"}
_IGNORED_ANNOTATION_PREFIXES = ("verdict/", "deployment.kubernetes.io/", "kubectl.kubernetes.io/")
_ABSENT = "<absent in live object>"


def _project(git: Any, live: Any, strict: bool = False) -> Any:
    """Live value shaped like the Git value, so API-server defaults don't show as drift."""
    if isinstance(git, dict):
        if not isinstance(live, dict):
            return _ABSENT if live is None else live
        keys = list(git)
        keys += [
            kk
            for kk in live
            if kk not in git
            and (strict or kk in _STRICT_KEYS)
            and not (kk in _API_DEFAULTS and live[kk] == _API_DEFAULTS[kk])
        ]
        return {
            kk: (
                _project(git[kk], live.get(kk), kk in _ALL_LIVE_CHILDREN) if kk in git else live[kk]
            )
            for kk in keys
            if kk in git or kk in live
        }
    if isinstance(git, list):
        if not isinstance(live, list):
            return _ABSENT if live is None else live
        if all(isinstance(i, dict) and "name" in i for i in git + live) and git:
            live_by = {i["name"]: i for i in live}
            out = [_project(g, live_by.get(g["name"])) for g in git]
            out += [i for i in live if i["name"] not in {g["name"] for g in git}]
            return out
        return [_project(g, live[i] if i < len(live) else None) for i, g in enumerate(git)] + live[
            len(git) :
        ]
    return live if live is not None else _ABSENT


def _clean_meta(obj: dict[str, Any]) -> dict[str, Any]:
    out = {kk: v for kk, v in obj.items() if kk not in ("status", "_file", "apiVersion")}
    meta = out.get("metadata") or {}
    keep = {kk: meta[kk] for kk in ("name", "labels", "annotations") if kk in meta}
    if isinstance(keep.get("annotations"), dict):
        keep["annotations"] = {
            a: v
            for a, v in keep["annotations"].items()
            if not a.startswith(_IGNORED_ANNOTATION_PREFIXES)
        }
        if not keep["annotations"]:
            keep.pop("annotations")
    out["metadata"] = keep
    return scrub(out)


def git_diff_live(b: Backends, kind: str, name: str, namespace: str) -> str:
    canon = k.canonical_kind(kind)
    if canon == "Secret":
        raise PermissionError("Secrets are not available through verdict-read.")
    if canon not in k.GET_RESOURCE_KINDS:
        raise ValueError(f"kind {kind!r} not allowed; use one of {', '.join(k.GET_RESOURCE_KINDS)}")
    ns = None if canon == "Node" else k.validate_namespace(namespace)
    k.validate_name(name)
    ref = _deployed_ref(b)
    declared = [
        o
        for o in b.git.manifest_objects(ref)
        if o.get("kind") == canon
        and o["metadata"].get("name") == name
        and o["metadata"].get("namespace") in (None, ns)
    ]
    try:
        live = b.kube.get_object(canon, name, ns)
    except k.KubeError as exc:
        if exc.status != 404:
            raise
        live = None
    where = f"{canon}/{name}" + (f" in {ns}" if ns else "")
    if not declared and live is None:
        return f"{where}: not declared in Git at {ref[:12]} and not found in the cluster"
    if not declared:
        return (
            f"{where}: exists in the cluster but is NOT declared in Git at {ref[:12]} "
            "(created or kept out of band)"
        )
    git_obj = _clean_meta(declared[0])
    if live is None:
        return f"{where}: declared in Git ({declared[0]['_file']}) but missing from the cluster"
    projected = _project(git_obj, _clean_meta(live))
    git_yaml = yaml.safe_dump(git_obj, sort_keys=True, width=120).splitlines()
    live_yaml = yaml.safe_dump(projected, sort_keys=True, width=120).splitlines()
    diff = list(
        difflib.unified_diff(
            git_yaml, live_yaml, f"git:{ref[:12]}:{declared[0]['_file']}", "live", lineterm="", n=3
        )
    )
    if not diff:
        return (
            f"{where}: no drift. Live object matches Git at {ref[:12]} for every field "
            "declared in Git (API-server defaults ignored)."
        )
    return (
        f"{where}: DRIFT between Git at {ref[:12]} and the live object "
        "(- git, + live; fields Git doesn't declare are ignored unless they matter)\n"
        + "\n".join(diff)
    )

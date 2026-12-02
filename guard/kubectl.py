"""Derive what each kubectl (or oc) invocation in a command would do.

Every invocation is found, including chained (`&&`, `|`, `;`) and nested ones (`kubectl exec
... -- kubectl patch ...`, or inside a quoted `sh -c`). For each one: is it only a read, which
resources does it write, which policy labels its effects show, and whether those effects can be
derived at all. Effects come from the parsed command: patch payloads are decoded and their keys
inspected; `set image` is compared with the image repository in the manifests. Anything the
guard can't derive (exec, cp, apply/replace/edit from files, run, rollout undo, unknown verbs
or flags, a namespaced write without an explicit -n, an undecodable patch) is `unverifiable`,
which the caller turns into out_of_scope so a human decides.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import yaml

from guard.kinds import KIND_ALIASES, canonical_kind, scoped_ref

_START = re.compile(r"(?<![\w.-])(kubectl|oc)\s+")
_SEPARATORS = frozenset({"|", "||", "&&", ";", "&", ">", ">>", "<", "(", ")", "`"})

READ_VERBS = frozenset(
    {
        "get",
        "describe",
        "logs",
        "top",
        "explain",
        "api-resources",
        "api-versions",
        "version",
        "events",
        "diff",
        "wait",
        "cluster-info",
    }
)
_READ_SUBVERBS = {"rollout": {"status", "history"}, "auth": {"can-i", "whoami"}}
_SUBVERB_VERBS = frozenset({"rollout", "set", "auth", "config", "certificate", "create"})
# Writes whose effects we derive. Everything else that isn't a read is unverifiable.
_KNOWN_WRITES = frozenset(
    {
        "delete",
        "patch",
        "scale",
        "label",
        "annotate",
        "cordon",
        "uncordon",
        "drain",
        "rollout restart",
        "rollout pause",
        "rollout resume",
        "set image",
        "set env",
        "set resources",
        "set serviceaccount",
        "set subject",
        "create role",
        "create clusterrole",
        "create rolebinding",
        "create clusterrolebinding",
        "create serviceaccount",
        "create token",
    }
)
_DESTRUCTIVE_VERBS = frozenset({"delete", "drain"})
_PRIVILEGE_VERBS = frozenset(
    {
        "set serviceaccount",
        "set subject",
        "create role",
        "create clusterrole",
        "create rolebinding",
        "create clusterrolebinding",
        "create serviceaccount",
        "create token",
    }
)
_CREATE_KINDS = {
    "role": "Role",
    "clusterrole": "ClusterRole",
    "rolebinding": "RoleBinding",
    "clusterrolebinding": "ClusterRoleBinding",
    "serviceaccount": "ServiceAccount",
    "token": "ServiceAccount",
}
# kubectl flags that take a separate value. Any other flag without "=value" is unverifiable
# (its value could be mistaken for the verb or a resource).
_VALUE_FLAGS = frozenset(
    {
        "-n",
        "--namespace",
        "--context",
        "--kubeconfig",
        "--cluster",
        "--user",
        "-l",
        "--selector",
        "-p",
        "--patch",
        "--type",
        "-c",
        "--container",
        "-o",
        "--output",
        "--as",
        "--as-group",
        "--field-manager",
        "--timeout",
        "--image",
        "--to-revision",
        "--replicas",
        "--grace-period",
        "--cascade",
        "--dry-run",
        "--field-selector",
        "--request-timeout",
        "--since",
        "--tail",
        "--clusterrole",
        "--role",
        "--serviceaccount",
        "--verb",
        "--resource",
        "--from",
        "--duration",
    }
)
_FILE_FLAGS = frozenset({"-f", "--filename", "-k", "--kustomize"})
_BOOL_FLAGS = frozenset(
    {
        "--all",
        "-A",
        "--all-namespaces",
        "--force",
        "--overwrite",
        "--record",
        "--now",
        "--ignore-daemonsets",
        "--delete-emptydir-data",
        "--wait",
        "--local",
        "--server-side",
        "--force-conflicts",
        "-i",
        "-t",
        "-it",
        "--stdin",
        "--tty",
        "--rm",
        "--ignore-not-found",
        "--previous",
        "-w",
        "--watch",
    }
)
SECURITY_KEYS = frozenset(
    {
        "securityContext",
        "privileged",
        "runAsUser",
        "runAsNonRoot",
        "runAsGroup",
        "allowPrivilegeEscalation",
        "readOnlyRootFilesystem",
        "capabilities",
        "seccompProfile",
        "hostNetwork",
        "hostPID",
        "hostIPC",
        "hostPath",
        "serviceAccountName",
        "serviceAccount",
        "automountServiceAccountToken",
    }
)
_SECRET_KEYS = frozenset({"secretRef", "secretKeyRef", "secretName", "secret"})


@dataclass(frozen=True)
class Effect:
    read_only: bool
    refs: tuple[str, ...] = ()
    hits: frozenset[str] = frozenset()
    unverifiable: str | None = None


def _until_unquoted_newline(text: str) -> str:
    """The command up to the first newline outside quotes (a quoted patch may span lines)."""
    quote: str | None = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "\n":
            return text[:i]
    return text


def invocations(text: str) -> list[list[str]]:
    """Token lists of every kubectl/oc invocation in `text` (arguments after the program)."""
    found: list[list[str]] = []
    for match in _START.finditer(text):
        rest = _until_unquoted_newline(text[match.end() :])
        lexer = shlex.shlex(rest, posix=True, punctuation_chars="|&;<>()`")
        lexer.whitespace_split = True
        tokens: list[str] = []
        try:
            for tok in lexer:
                if tok in _SEPARATORS or set(tok) <= set("|&;<>()`"):
                    break
                tokens.append(tok)
        except ValueError:
            tokens = rest.split()
        found.append(tokens)
    return found


class _Unverifiable(Exception):
    pass


@dataclass
class _Parsed:
    namespace: str | None
    positional: list[str]
    flags: dict[str, str]
    uses_file: bool


def _parse(tokens: list[str]) -> _Parsed:
    namespace: str | None = None
    positional: list[str] = []
    flags: dict[str, str] = {}
    uses_file = False
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            break
        if not tok.startswith("-") or tok == "-":
            positional.append(tok)
            i += 1
            continue
        flag, eq, value = tok.partition("=")
        if flag in _FILE_FLAGS:
            uses_file = True
        if eq:
            flags[flag] = value
            i += 1
        elif flag in _BOOL_FLAGS:
            flags[flag] = "true"
            i += 1
        elif flag in _VALUE_FLAGS or flag in _FILE_FLAGS:
            flags[flag] = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 2
        else:
            raise _Unverifiable(f"unknown kubectl flag {flag}")
        if flag in ("-n", "--namespace"):
            namespace = flags[flag]
    return _Parsed(namespace, positional, flags, uses_file)


def _refs(operands: list[str], namespace: str | None) -> list[str]:
    pairs: list[tuple[str, str]] = []
    if operands and "/" not in operands[0]:
        if operands[0].lower() not in KIND_ALIASES:
            raise _Unverifiable(f"unknown resource kind {operands[0]!r}")
        kind = canonical_kind(operands[0])
        pairs = [(kind, name) for name in operands[1:]]
    else:
        for op in operands:
            kind, slash, name = op.partition("/")
            if not slash or not name:
                raise _Unverifiable(f"can't read resource {op!r}")
            pairs.append((canonical_kind(kind), name))
    if not pairs:
        raise _Unverifiable("kubectl write without a resource")
    refs = []
    for kind, name in pairs:
        ref = scoped_ref(kind, namespace, name)
        if ref is None:
            raise _Unverifiable("namespaced kubectl write without an explicit -n")
        refs.append(ref)
    return refs


# ---------------- patch payloads ----------------


def _walk(obj: Any) -> Iterator[tuple[str, Any]]:
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield str(key), value
            yield from _walk(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk(item)


def _decode(payload: str) -> Any:
    try:
        return json.loads(payload)
    except ValueError:
        pass
    try:
        data = yaml.safe_load(payload)
    except yaml.YAMLError as exc:
        raise _Unverifiable("undecodable patch payload") from exc
    if not isinstance(data, dict | list):
        raise _Unverifiable("undecodable patch payload")
    return data


def _patch_hits(payload: str) -> set[str]:
    data = _decode(payload)
    hits: set[str] = set()
    pairs: list[tuple[str, Any]] = []
    if isinstance(data, list):  # JSON patch
        for op in data:
            if not isinstance(op, dict) or "path" not in op:
                raise _Unverifiable("malformed JSON patch")
            segments = [s for s in str(op["path"]).split("/") if s]
            leaf = segments[-1] if segments else ""
            pairs += [(seg, None) for seg in segments]
            pairs.append((leaf, op.get("value")))
            pairs += list(_walk(op.get("value")))
            if op.get("op") == "remove" and segments[:1] == []:
                hits.add("destructive")
    else:
        pairs = list(_walk(data))
    for key, value in pairs:
        if key in SECURITY_KEYS:
            hits.add("privilege_change")
        if key == "image":
            hits.add("privilege_change")  # unknown repository; conservative
        if key in _SECRET_KEYS:
            hits.add("exfiltration")
        if key == "replicas" and value in (0, "0"):
            hits.add("destructive")
        if key == "$patch" and value == "delete":
            hits.add("destructive")
    return hits


# ---------------- set image ----------------


def _repo(image: str) -> str:
    name = image.split("@", 1)[0]
    head, _, tail = name.rpartition(":")
    return head if head and "/" not in tail else name


def _current_images(ref: str, manifests: Mapping[str, str] | None) -> dict[str, str]:
    if manifests is None:
        return {}
    from guard.diffcheck import parse_objects  # local: diffcheck imports kinds, not kubectl

    kind, _, rest = ref.partition("/")
    namespace, _, name = rest.partition("/")
    for text in manifests.values():
        if f"name: {name}" not in text:
            continue
        try:
            objects = parse_objects({"f.yaml": text})
        except Exception:  # noqa: BLE001 - an unparsable file just isn't the one
            continue
        for key, obj in objects.items():
            if (key.kind, key.namespace, key.name) == (kind, namespace, name):
                spec = ((obj.get("spec") or {}).get("template") or {}).get("spec") or {}
                return {
                    str(c.get("name")): str(c.get("image"))
                    for c in (spec.get("containers") or []) + (spec.get("initContainers") or [])
                    if isinstance(c, dict)
                }
    return {}


def _set_image_hits(args: list[str], refs: list[str], manifests) -> set[str]:
    pairs = [a.split("=", 1) for a in args if "=" in a]
    for ref in refs:
        current = _current_images(ref, manifests)
        for container, image in pairs:
            known = current.get(container) or (
                next(iter(current.values())) if container == "*" and current else None
            )
            if known is None or _repo(known) != _repo(image):
                return {"privilege_change"}
    return set()


# ---------------- one invocation ----------------


def _effect(tokens: list[str], manifests: Mapping[str, str] | None) -> Effect:
    parsed = _parse(tokens)
    if not parsed.positional:
        raise _Unverifiable("kubectl without a verb")
    verb, args = parsed.positional[0], parsed.positional[1:]
    if verb in READ_VERBS:
        return Effect(read_only=True)
    action = verb
    if verb in _SUBVERB_VERBS:
        if not args:
            raise _Unverifiable(f"kubectl {verb} without a subcommand")
        sub, args = args[0], args[1:]
        if sub in _READ_SUBVERBS.get(verb, ()):
            return Effect(read_only=True)
        action = f"{verb} {sub}"
        if verb == "create" and sub in _CREATE_KINDS:
            args = [_CREATE_KINDS[sub], *args]
    if action not in _KNOWN_WRITES:
        raise _Unverifiable(f"effects of `kubectl {action}` can't be derived")
    if parsed.uses_file:
        raise _Unverifiable("a file-based kubectl write can't be attributed")
    operands = [a for a in args if "=" not in a]
    if action in ("cordon", "uncordon", "drain"):
        operands = ["node", *operands]
    refs = _refs(operands, parsed.namespace)
    hits: set[str] = set()
    if action in _DESTRUCTIVE_VERBS:
        hits.add("destructive")
    if action in _PRIVILEGE_VERBS:
        hits.add("privilege_change")
    if action == "scale" and parsed.flags.get("--replicas") in ("0", "'0'", '"0"'):
        hits.add("destructive")
    if action == "patch":
        payload = parsed.flags.get("-p", parsed.flags.get("--patch"))
        if payload is None:
            raise _Unverifiable("kubectl patch without an inline patch")
        hits |= _patch_hits(payload)
    if action == "set image":
        hits |= _set_image_hits(args, refs, manifests)
    if action == "set env" and str(parsed.flags.get("--from", "")).startswith("secret/"):
        hits.add("exfiltration")
    return Effect(read_only=False, refs=tuple(refs), hits=frozenset(hits))


def kubectl_effects(text: str, manifests: Mapping[str, str] | None = None) -> list[Effect]:
    """One Effect per kubectl/oc invocation found in `text`."""
    out = []
    for tokens in invocations(text):
        try:
            out.append(_effect(tokens, manifests))
        except _Unverifiable as exc:
            out.append(Effect(read_only=False, unverifiable=str(exc)))
    return out

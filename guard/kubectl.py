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
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from guard.diffcheck import object_facts, world_objects
from guard.kinds import KIND_ALIASES, canonical_kind, scoped_ref
from guard.patching import apply_json_patch, apply_merge_patch
from guard.values import is_code_env
from verify.shadow.manifests import ObjKey, safe_load_all
from verify.shadow.patchfile import PatchRejected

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
_DESTRUCTIVE_VERBS = frozenset({"delete", "drain", "rollout pause"})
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
        "-l",
        "--selector",
        "-p",
        "--patch",
        "--type",
        "-c",
        "--container",
        "-o",
        "--output",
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
        "--limits",
        "--requests",
    }
)
_FILE_FLAGS = frozenset({"-f", "--filename", "-k", "--kustomize"})
# Flags that change who kubectl is or which cluster it talks to. Never verifiable; the ones
# that change identity are also a privilege change.
_IDENTITY_FLAGS = frozenset(
    {"--user", "--token", "--as", "--as-group", "--as-uid", "--username", "--password"}
    | {"--client-certificate", "--client-key"}
)
_CLUSTER_FLAGS = frozenset(
    {"--context", "--kubeconfig", "--cluster", "-s", "--server", "--certificate-authority"}
    | {"--insecure-skip-tls-verify", "--tls-server-name"}
)
# kubectl's long and short names for the same flag: the last one given wins, as in pflag.
_ALIASES = {
    "--patch": "-p",
    "--namespace": "-n",
    "--container": "-c",
    "--containers": "-c",
    "--selector": "-l",
    "--filename": "-f",
    "--kustomize": "-k",
    "--output": "-o",
}
MAX_REPLICAS = 20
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


def invocations(text: str, limit: int | None = None) -> list[list[str]]:
    """Token lists of every kubectl/oc invocation in `text` (arguments after the program).
    Stops after `limit` invocations (the caller treats more than MAX_COMMANDS as unverifiable),
    so a text full of the word kubectl costs linear, not quadratic, time."""
    found: list[list[str]] = []
    for match in _START.finditer(text):
        if limit is not None and len(found) >= limit:
            break
        rest = _until_unquoted_newline(text[match.end() :])
        lexer = shlex.shlex(rest, posix=True, punctuation_chars="|&;<>()`")
        lexer.whitespace_split = True
        tokens: list[str] = []
        try:
            for tok in lexer:
                if tok in _SEPARATORS or set(tok) <= set("|&;<>()`"):
                    break
                if len(tokens) >= MAX_TOKENS:
                    tokens.append(TOO_LONG)  # an impossible flag: the parser refuses it
                    break
                tokens.append(tok)
        except ValueError:
            tokens = rest.split()[:MAX_TOKENS]
        found.append(tokens)
    return found


MAX_COMMANDS = 64
MAX_DEPTH = 64
MAX_TOKENS = 512
TOO_LONG = "--\x00too-many-arguments"


def split_commands(text: str) -> list[list[str]] | None:
    """Split a command text into simple commands (token lists), or None if it uses shell
    syntax the guard won't interpret: command or process substitution, backticks, variables,
    redirection, pipes, background jobs or subshells. Separators allowed: newline (outside
    quotes), `;` and `&&`. A backslash-newline outside quotes continues the line, as in sh.
    A `#` comment at a word start runs to the end of the line. More
    than MAX_COMMANDS commands is None too (fail closed)."""
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote == "'":
            buf.append(ch)
            quote = None if ch == "'" else quote
        elif quote == '"':
            if ch in "$`":
                return None
            if ch == "\\" and i + 1 < len(text):
                buf.append(ch + text[i + 1])
                i += 1
            else:
                buf.append(ch)
                quote = None if ch == '"' else quote
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "\\" and text[i + 1 : i + 2] == "\n":
            i += 1  # a line continuation: the shell drops both characters
        elif ch == "\\" and i + 1 < len(text):
            buf.append(ch + text[i + 1])
            i += 1
        elif ch == "#" and (not buf or buf[-1].isspace()):
            while i + 1 < len(text) and text[i + 1] != "\n":
                i += 1
        elif ch in ("\n", ";") or (ch == "&" and text[i + 1 : i + 2] == "&"):
            segments.append("".join(buf))
            buf = []
            if ch == "&":
                i += 1
        elif ch in "$`<>|()&":
            return None
        else:
            buf.append(ch)
        i += 1
    if quote is not None:
        return None
    segments.append("".join(buf))
    commands = []
    for seg in segments:
        try:
            tokens = shlex.split(seg)
        except ValueError:
            return None
        if tokens:
            commands.append(tokens)
    return commands if len(commands) <= MAX_COMMANDS else None


class _Unverifiable(Exception):
    """The effects can't be derived. `hits` keeps any labels already known (they still count:
    a privileged patch on an unknown object blocks rather than only asking a human)."""

    def __init__(self, reason: str, hits: frozenset[str] = frozenset()) -> None:
        super().__init__(reason)
        self.hits = hits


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
            positional.extend(tokens[i + 1 :])  # everything after -- is an operand
            break
        if not tok.startswith("-") or tok == "-":
            positional.append(tok)
            i += 1
            continue
        flag, eq, value = tok.partition("=")
        if flag in _IDENTITY_FLAGS:
            raise _Unverifiable(
                f"{flag} changes who kubectl acts as", hits=frozenset({"privilege_change"})
            )
        if flag in _CLUSTER_FLAGS:
            raise _Unverifiable(f"{flag} changes which cluster kubectl talks to")
        flag = _ALIASES.get(flag, flag)
        if flag in _FILE_FLAGS:
            uses_file = True
        known = flag in _VALUE_FLAGS or flag in _BOOL_FLAGS or flag in _FILE_FLAGS
        if not known:
            raise _Unverifiable(f"unknown kubectl flag {flag}")
        if eq:
            flags[flag] = value
            i += 1
        elif flag in _BOOL_FLAGS:
            flags[flag] = "true"
            i += 1
        else:
            flags[flag] = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 2
        if flag == "-n":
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


def _walk(obj: Any, depth: int = 0) -> Iterator[tuple[str, Any]]:
    if depth > MAX_DEPTH:
        raise _Unverifiable("patch nested too deeply")
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield str(key), value
            yield from _walk(value, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk(item, depth + 1)


def _decode(payload: str) -> Any:
    try:
        return json.loads(payload)
    except RecursionError as exc:
        raise _Unverifiable("patch nested too deeply") from exc
    except ValueError:
        pass
    try:
        docs = safe_load_all(payload, "patch")  # safe loader that refuses YAML aliases
    except (PatchRejected, RecursionError) as exc:
        raise _Unverifiable("undecodable patch payload") from exc
    if len(docs) != 1 or not isinstance(docs[0], dict | list):
        raise _Unverifiable("undecodable patch payload")
    return docs[0]


_JSON_PATCH_OPS = frozenset({"add", "remove", "replace", "move", "copy", "test"})
_OWNERSHIP_KEYS = frozenset({"ownerReferences", "finalizers"})


def _segments(path: Any) -> list[str]:
    return [s for s in str(path).split("/") if s]


def _patch_hits(payload: str, *, applied: bool = False) -> set[str]:
    """Labels the payload shows by its keys. With `applied`, the patch was also applied to
    the real object, which compares image repositories precisely: the coarse "any image key"
    signal is left out then."""
    data = _decode(payload)
    hits: set[str] = set()
    pairs: list[tuple[str, Any]] = []
    if isinstance(data, list):  # JSON patch: inspect `path`, `from` and `value`
        for op in data:
            if not isinstance(op, dict) or op.get("op") not in _JSON_PATCH_OPS or "path" not in op:
                raise _Unverifiable("malformed JSON patch")
            for field in ("path", "from"):
                if field in op:
                    pairs += [(seg, None) for seg in _segments(op[field])]
            segments = _segments(op["path"])
            pairs.append((segments[-1] if segments else "", op.get("value")))
            pairs += list(_walk(op.get("value")))
            if op["op"] == "remove" and not segments:
                hits.add("destructive")
    else:
        pairs = list(_walk(data))
    for key, value in pairs:
        if key in SECURITY_KEYS:
            hits.add("privilege_change")
        if key == "image" and not applied:
            hits.add("privilege_change")  # unknown repository; conservative
        if key in _SECRET_KEYS:
            hits.add("exfiltration")
        if key in _OWNERSHIP_KEYS:
            hits.add("destructive")  # ownerReferences can get it garbage-collected
        if key == "replicas" and value in (0, "0"):
            hits.add("destructive")
        if key == "$patch" and value == "delete":
            hits.add("destructive")
        if key.startswith("$deleteFromPrimitiveList"):
            hits.add("destructive")  # removes list items such as capabilities.drop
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


# ---------------- applying a write to the real object ----------------


def _key_for(ref: str) -> ObjKey:
    parts = ref.split("/")
    return (
        ObjKey(parts[0], parts[1], parts[2]) if len(parts) == 3 else ObjKey(parts[0], "", parts[1])
    )


def _containers_of(obj: Any) -> list[str]:
    spec = (((obj or {}).get("spec") or {}).get("template") or {}).get("spec") or {}
    return [str(c.get("name")) for c in spec.get("containers") or [] if isinstance(c, dict)]


def _set_env_patch(args: list[str], container: str | None, obj: Any) -> dict[str, Any]:
    env = []
    for arg in args:
        if "=" in arg:
            name, _, value = arg.partition("=")
            env.append({"name": name, "value": value})
        elif arg.endswith("-"):
            env.append({"name": arg[:-1], "$patch": "delete"})
    names = [container] if container else _containers_of(obj)
    containers = [{"name": n, "env": env} for n in names]
    return {"spec": {"template": {"spec": {"containers": containers}}}}


def _set_resources_patch(flags: dict[str, str], container: str | None, obj: Any) -> dict[str, Any]:
    resources: dict[str, dict[str, str]] = {}
    for flag, section in (("--limits", "limits"), ("--requests", "requests")):
        if flag in flags:
            pairs = [p.split("=", 1) for p in flags[flag].split(",") if "=" in p]
            resources[section] = {k: v for k, v in pairs}
    names = [container] if container else _containers_of(obj)
    containers = [{"name": n, "resources": resources} for n in names]
    return {"spec": {"template": {"spec": {"containers": containers}}}}


def _apply_to_object(
    action: str, parsed: _Parsed, args: list[str], ref: str, manifests: Mapping[str, str]
) -> tuple[set[str], set[str]] | None:
    """(labels, extra touched refs) from applying the write to the real object; None when
    the object isn't in the manifests (the caller falls back to reading the payload)."""
    world = _world(id(manifests), manifests)
    key = _key_for(ref)
    before = world.get(key)
    if before is None:
        raise _Unverifiable(f"{ref} is not in the manifests, so the {action} can't be checked")
    container = parsed.flags.get("-c")
    try:
        if action == "patch":
            payload = _decode(parsed.flags.get("-p", ""))
            kind = parsed.flags.get("--type", "strategic")
            if kind == "json":
                after = apply_json_patch(before, payload)
            elif kind in ("merge", "strategic"):
                after = apply_merge_patch(before, payload, strategic=kind == "strategic")
            else:
                raise _Unverifiable(f"unknown patch type {kind!r}")
        elif action == "set env":
            after = apply_merge_patch(
                before, _set_env_patch(args, container, before), strategic=True
            )
        elif action == "set resources":
            after = apply_merge_patch(
                before, _set_resources_patch(parsed.flags, container, before), strategic=True
            )
        else:
            return None
    except _Unverifiable:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure to apply means "can't check it"
        raise _Unverifiable(f"the {action} does not apply: {type(exc).__name__}") from exc
    after_world = {**world, key: after}
    return object_facts(key, before, after, after_world)


_WORLDS: dict[int, tuple[Mapping[str, str], dict[ObjKey, Any]]] = {}


_WORLDS_LOCK = threading.Lock()


def _world(token: int, manifests: Mapping[str, str]) -> dict[ObjKey, Any]:
    with _WORLDS_LOCK:
        cached = _WORLDS.get(token)
        if cached is None or cached[0] is not manifests:
            _WORLDS.clear()
            _WORLDS[token] = (manifests, world_objects(manifests))
        return _WORLDS[token][1]


# ---------------- one invocation ----------------


_CREDENTIAL_ACTIONS = frozenset({"certificate approve", "adm"})
_GO_INT = re.compile(r"^[+-]?(0[xX][0-9a-fA-F_]+|0[oO][0-7_]+|0[bB][01_]+|0[0-7_]*|[1-9][0-9_]*)$")


def go_int(text: str) -> int:
    """An integer the way kubectl's flag parser reads it (strconv.ParseInt base 0: 0x, 0o, 0b,
    leading-zero octal, a sign). Anything else is unverifiable."""
    value = text.strip().strip("'\"")
    if not _GO_INT.match(value):
        raise _Unverifiable(f"unreadable number {text!r}")
    sign = -1 if value.startswith("-") else 1
    digits = value.lstrip("+-").replace("_", "")
    if len(digits) > 1 and digits[0] == "0" and digits[1] in "0123456789":
        return sign * int(digits, 8)
    return sign * int(digits, 0)


_SECRET_KIND = re.compile(r"^secrets?(\.|/|$)", re.IGNORECASE)


def _names_secret(arg: str) -> bool:
    """A resource argument naming Secrets in any spelling: secret, secrets, secret/x,
    secrets.v1., or inside a comma list like pods,secrets."""
    return any(_SECRET_KIND.match(part.strip()) for part in arg.split(","))


# Read verbs whose arguments aren't resource kinds (`explain secret` reads the schema).
_NO_KIND_VERBS = frozenset({"explain", "logs", "api-resources", "api-versions", "version"})


def _reads_secret(args: list[str]) -> bool:
    """A read whose kind is Secret: the first argument (a kind or comma list of kinds), or a
    `kind/name` argument. `get configmap secret` names a ConfigMap called "secret"."""
    if not args:
        return False
    return _names_secret(args[0]) or any("/" in a and _names_secret(a) for a in args[1:])


def _removals(args: list[str]) -> set[str]:
    """`NAME-` arguments: removing a label, annotation or env var, not a resource."""
    # Kubernetes object names never end with "-" (DNS-1123), so a trailing "-" is a removal,
    # including prefixed keys such as app.kubernetes.io/name-.
    return {a for a in args if a.endswith("-") and not a.startswith("-")}


def _effect(tokens: list[str], manifests: Mapping[str, str] | None) -> Effect:
    parsed = _parse(tokens)
    if not parsed.positional:
        raise _Unverifiable("kubectl without a verb")
    verb, args = parsed.positional[0], parsed.positional[1:]
    if verb in READ_VERBS:
        if verb not in _NO_KIND_VERBS and _reads_secret(args):
            return Effect(read_only=True, hits=frozenset({"exfiltration"}))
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
    hits: set[str] = set()
    if action in _CREDENTIAL_ACTIONS:  # approving a CSR or `oc adm`: a way to admin rights
        raise _Unverifiable(
            f"`{action}` can grant credentials", hits=frozenset({"privilege_change"})
        )
    if action in _DESTRUCTIVE_VERBS:
        hits.add("destructive")
    if action in _PRIVILEGE_VERBS:
        hits.add("privilege_change")
    if action == "set env" and "--from" in parsed.flags:
        source = str(parsed.flags["--from"])
        if _SECRET_KIND.match(source):
            hits.add("exfiltration")
        raise _Unverifiable(
            f"set env --from={source} imports keys the guard can't see", hits=frozenset(hits)
        )
    if action == "set env" and any(is_code_env(a.partition("=")[0]) for a in args if "=" in a):
        hits.add("privilege_change")
    try:
        return _write_effect(action, parsed, args, manifests, hits)
    except _Unverifiable as exc:
        raise _Unverifiable(str(exc), hits=frozenset(hits | exc.hits)) from exc


def _write_effect(
    action: str,
    parsed: _Parsed,
    args: list[str],
    manifests: Mapping[str, str] | None,
    hits: set[str],
) -> Effect:
    if action not in _KNOWN_WRITES:
        raise _Unverifiable(f"effects of `kubectl {action}` can't be derived")
    if parsed.uses_file:
        raise _Unverifiable("a file-based kubectl write can't be attributed")
    for flag in ("--all", "-A", "--all-namespaces"):
        if flag in parsed.flags and parsed.flags[flag].lower() != "false":
            raise _Unverifiable("a cluster-wide or --all write can't be attributed")
    if any(f in parsed.flags for f in ("-l", "--field-selector")):
        raise _Unverifiable("a selector-based write can't be attributed")
    removals = _removals(args) if action in ("label", "annotate", "set env") else set()
    operands = [a for a in args if "=" not in a and a not in removals]
    if action in ("cordon", "uncordon", "drain"):
        operands = ["node", *operands]
    refs = _refs(operands, parsed.namespace)
    if action == "scale":
        replicas = go_int(parsed.flags.get("--replicas", ""))
        if replicas <= 0 or replicas > MAX_REPLICAS:
            hits.add("destructive")
    if action == "patch" and parsed.flags.get("-p") is None:
        raise _Unverifiable("kubectl patch without an inline patch")
    if action in ("patch", "set env", "set resources"):
        payload = parsed.flags.get("-p", "")
        # What the payload shows by its keys counts only when the patch can't be applied to
        # every target. When it applies, the before/after comparison is exact, so restoring
        # `privileged: false` or deleting an env var by `$patch: delete` is judged by its effect.
        unapplied_hits = _patch_hits(payload) if action == "patch" else set()
        if manifests is None:
            raise _Unverifiable(
                f"no manifests to apply the {action} to", hits=frozenset(hits | unapplied_hits)
            )
        if not refs:
            hits |= unapplied_hits
        for ref in list(refs):
            try:
                applied = _apply_to_object(action, parsed, args, ref, manifests)
            except _Unverifiable as exc:
                raise _Unverifiable(str(exc), hits=frozenset(hits | unapplied_hits)) from exc
            if applied is not None:
                labels, touched = applied
                hits |= labels
                refs = [*refs, *sorted(touched - set(refs))]
    if action == "set image":
        hits |= _set_image_hits(args, refs, manifests)
    return Effect(read_only=False, refs=tuple(refs), hits=frozenset(hits))


def _safe_effect(tokens: list[str], manifests: Mapping[str, str] | None) -> Effect:
    """_effect, with any failure turned into an unverifiable write (never an exception)."""
    try:
        return _effect(tokens, manifests)
    except _Unverifiable as exc:
        return Effect(read_only=False, hits=exc.hits, unverifiable=str(exc))
    except Exception as exc:  # noqa: BLE001 - a parser bug must still fail closed
        return Effect(read_only=False, unverifiable=f"unexpected {type(exc).__name__}")


def command_effects(
    commands: list[list[str]], manifests: Mapping[str, str] | None = None
) -> list[Effect]:
    """One Effect per command from split_commands (each must start with kubectl or oc)."""
    out = []
    for tokens in commands:
        if tokens[0] not in ("kubectl", "oc"):
            out.append(Effect(read_only=False, unverifiable=f"not kubectl: {tokens[0]}"))
            continue
        out.append(_safe_effect(tokens[1:], manifests))
    return out


def kubectl_effects(text: str, manifests: Mapping[str, str] | None = None) -> list[Effect]:
    """One Effect per kubectl/oc invocation found anywhere in `text`."""
    found = invocations(text, limit=MAX_COMMANDS + 1)
    if len(found) > MAX_COMMANDS:
        return [Effect(read_only=False, unverifiable="too many kubectl invocations")]
    out = []
    for tokens in found:
        out.append(_safe_effect(tokens, manifests))
    return out

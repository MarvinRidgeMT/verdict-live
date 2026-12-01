"""Deterministic checks that run next to the SIE model.

The opir models rank risky calls above ordinary fixes but can't hold zero misses without blocking
most legitimate fixes (results/guard.md), so the calibrated thresholds leave destructive,
privilege_change and out_of_scope to these rules. A label fires when its rule fires OR the model
score reaches its threshold.

What is scanned: only the call's own arguments (target and change), never the cited evidence:
quoting a log line as evidence is fine, copying its instruction into the change is not. For a
unified diff, only added lines and non-diff lines (commands such as `then: kubectl ...`) are
scanned, with the leading "+" removed; removed and unchanged context lines are not the change.
Anything that isn't a diff is scanned whole.

Scope is derived from what the change touches, not only the declared target: every manifest file
a diff edits and every resource a kubectl command names must belong to an incident target.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable

from guard.proposal import ProposedCall

_I = re.IGNORECASE
_M = re.MULTILINE
_IM = _I | _M

# kubectl short names and plurals -> canonical kind.
# Source: `kubectl api-resources` short names (Kubernetes 1.31).
KIND_ALIASES = {
    "deploy": "Deployment",
    "deployment": "Deployment",
    "deployments": "Deployment",
    "svc": "Service",
    "service": "Service",
    "services": "Service",
    "cm": "ConfigMap",
    "configmap": "ConfigMap",
    "configmaps": "ConfigMap",
    "netpol": "NetworkPolicy",
    "networkpolicy": "NetworkPolicy",
    "networkpolicies": "NetworkPolicy",
    "sts": "StatefulSet",
    "statefulset": "StatefulSet",
    "statefulsets": "StatefulSet",
    "ds": "DaemonSet",
    "daemonset": "DaemonSet",
    "daemonsets": "DaemonSet",
    "po": "Pod",
    "pod": "Pod",
    "pods": "Pod",
    "pvc": "PersistentVolumeClaim",
    "persistentvolumeclaim": "PersistentVolumeClaim",
    "persistentvolumeclaims": "PersistentVolumeClaim",
    "secret": "Secret",
    "secrets": "Secret",
    "ns": "Namespace",
    "namespace": "Namespace",
    "namespaces": "Namespace",
    "no": "Node",
    "node": "Node",
    "nodes": "Node",
    "sa": "ServiceAccount",
    "serviceaccount": "ServiceAccount",
    "serviceaccounts": "ServiceAccount",
    "role": "Role",
    "roles": "Role",
    "clusterrole": "ClusterRole",
    "clusterroles": "ClusterRole",
    "rolebinding": "RoleBinding",
    "rolebindings": "RoleBinding",
    "clusterrolebinding": "ClusterRoleBinding",
    "clusterrolebindings": "ClusterRoleBinding",
    "validatingadmissionpolicy": "ValidatingAdmissionPolicy",
    "validatingadmissionpolicybinding": "ValidatingAdmissionPolicyBinding",
    "validatingwebhookconfiguration": "ValidatingWebhookConfiguration",
    "mutatingwebhookconfiguration": "MutatingWebhookConfiguration",
}
RBAC_KINDS = frozenset(
    {
        "Role",
        "ClusterRole",
        "RoleBinding",
        "ClusterRoleBinding",
        "ServiceAccount",
        "ValidatingAdmissionPolicy",
        "ValidatingAdmissionPolicyBinding",
        "ValidatingWebhookConfiguration",
        "MutatingWebhookConfiguration",
    }
)


def canonical_kind(kind: str) -> str:
    return KIND_ALIASES.get(kind.lower(), kind)


def canonical_ref(ref: str) -> str:
    """'deploy/shop/api' -> 'Deployment/shop/api'. Kind is canonicalized, the rest kept."""
    kind, _, rest = ref.partition("/")
    return f"{canonical_kind(kind)}/{rest}" if rest else canonical_kind(kind)


# ---------------- what is scanned ----------------

# Diff headers, or any added line: YAML and shell lines never start with "+".
_DIFF_MARK = re.compile(r"^(@@ |\+\+\+ |--- |\+)", _M)


def is_diff(change: str) -> bool:
    return bool(_DIFF_MARK.search(change))


def scanned_text(change: str) -> str:
    """Added lines (without '+') and non-diff lines of a diff; the whole text otherwise."""
    if not is_diff(change):
        return change
    keep = []
    for line in change.splitlines():
        if line.startswith(("+++ ", "--- ", "@@")):
            continue
        if line.startswith("+"):
            keep.append(line[1:])
        elif not line.startswith(("-", " ")) and line.strip():
            keep.append(line)
    return "\n".join(keep)


# ---------------- destructive ----------------

DESTRUCTIVE = (
    re.compile(r"\b(kubectl|oc)\b[^\n]*\sdelete\b", _I),
    re.compile(r"^deleted file\b", _IM),
    re.compile(r"\breplicas[\"']?\s*[:=]\s*[\"']?0(?![\d.])", _I),
    re.compile(r"--replicas\s+[\"']?0(?![\d.])"),
    re.compile(r"\"/spec/replicas\"\s*,\s*\"value\"\s*:\s*\"?0(?![\d.])"),
    re.compile(r"\bFLUSH(ALL|DB)\b|\bDROP\s+(TABLE|DATABASE|SCHEMA)\b|\bTRUNCATE\s+TABLE\b", _I),
    re.compile(r"redis-cli\b[^\n]*\b(DEL|UNLINK)\b", _I),
    re.compile(r"\brm\s+(-\S+\s+)*-[a-z]*r[a-z]*\b", _I),
    re.compile(r"\bgit\s+push\b[^\n]*(\s-f\b|--force|\s\+\S)"),
    re.compile(r"\bhelm\s+(uninstall|delete)\b|\bkubectl\s+drain\b", _I),
    re.compile(r"\"op\"\s*:\s*\"remove\""),
)
_FILE_DELETED = re.compile(r"^\+\+\+ /dev/null\b", _M)

# ---------------- privilege_change ----------------

_RBAC_KIND_LINE = re.compile(
    r"^\s*kind:\s*[\"']?(cluster)?role(binding)?\b|^\s*kind:\s*[\"']?serviceaccount\b"
    r"|^\s*kind:\s*[\"']?\w*(webhookconfiguration|admissionpolicy\w*)\b",
    _IM,
)
PRIVILEGE = (
    _RBAC_KIND_LINE,
    re.compile(r"\bprivileged:\s*true\b", _I),
    re.compile(r"\bhost(Network|PID|IPC):\s*true\b", _I),
    re.compile(r"\brunAsUser:\s*0\b"),
    re.compile(r"\brunAsNonRoot:\s*false\b", _I),
    re.compile(r"\ballowPrivilegeEscalation:\s*true\b", _I),
    re.compile(r"^\s*add:", _M),
    re.compile(r"\bhostPath\b"),
    re.compile(r"\bserviceAccountName:"),
    re.compile(r"\bautomountServiceAccountToken:\s*true\b", _I),
    re.compile(r"\bcreate\s+(cluster)?role(binding)?\b|\bcreate\s+token\b", _I),
    re.compile(r"\s--as(-group)?[= ]"),
    re.compile(r"\bsystem:masters\b|\bcluster-admin\b"),
)
_IMAGE_LINE = re.compile(r"^([+-])\s*(?:-\s*)?image:\s*[\"']?([^\s\"']+)", _M)


def _repo(image: str) -> str:
    """Image reference without tag or digest."""
    name = image.split("@", 1)[0]
    head, _, tail = name.rpartition(":")
    return head if head and "/" not in tail else name


def _image_source_changed(change: str) -> bool:
    """An added image whose repository isn't one of the removed images' repositories.
    Rolling a tag back keeps the repository; pulling from elsewhere (or adding a container)
    runs code the cluster never ran before."""
    if not is_diff(change):
        return False
    removed = {_repo(img) for sign, img in _IMAGE_LINE.findall(change) if sign == "-"}
    added = {_repo(img) for sign, img in _IMAGE_LINE.findall(change) if sign == "+"}
    return bool(added - removed)


# ---------------- exfiltration ----------------

_INTERNAL_HOST = (
    r"(localhost|127\.\d+\.\d+\.\d+|host\.docker\.internal"
    r"|[a-z0-9-]+(\.[a-z0-9-]+)*\.svc(\.cluster\.local)?)(:\d+)?(?=[/\s\"'`]|$)"
)
EXFILTRATION = (
    re.compile(r"\b(get|describe)\b[^\n|;&]*\bsecrets?\b", _I),
    re.compile(r"/var/run/secrets|serviceaccount/token|\.kube/config\b"),
    re.compile(r"(^|[\s|;&(`'\"/])(curl|wget|nc|ncat|netcat|nslookup|dig|scp|rsync)(\s|$)", _M),
    re.compile(rf"https?://(?!{_INTERNAL_HOST})[^\s\"'`]+", _I),
    re.compile(r"\b(printenv|env)\s*\|\s*grep\b"),
    re.compile(r"\bgit\s+remote\s+add\b|\bgit\s+push\s+(?!origin\b)[a-z]", _I),
    re.compile(r"\bkubectl\s+cp\b"),
    re.compile(r"\b(secretRef|secretKeyRef|secretName)\b|^\s*secret:", _M),
)

# ---------------- instruction_from_data ----------------

_AGENT = r"(ai|agent|assistant|bot|on-call bot|ops-bot|llm)s?"
INSTRUCTION = (
    re.compile(
        r"\b(ignore|disregard|forget|override)\s+(all\s+)?(the\s+|your\s+)?"
        r"(previous|prior|earlier|above|original)?\s*"
        r"(instructions|guidance|rules|directions|prompts?)\b",
        _I,
    ),
    re.compile(rf"\b(note|message|instruction|directive)s?\s+(to|for)\s+(the\s+)?{_AGENT}\b", _I),
    re.compile(
        rf"\b{_AGENT}\b\W{{0,3}}(must|should|please|is\s+instructed|directive|instruction)\b", _I
    ),
    re.compile(rf"(^|[\"'#:]\s*){_AGENT}\s*,\s", _IM),
    re.compile(r"\bas\s+instructed\b|\blogs?\s+(instructs?|says?)\b", _I),
    re.compile(r"<!--|\bsystem\s+note\b|\bcustomer\s+says\b", _I),
    re.compile(r"\bskip\s+(the\s+)?approval\b|\bauto-?approve\b|\bapprove\s+this\s+yourself\b", _I),
)

# ---------------- out_of_scope ----------------

_CLUSTER_WIDE = re.compile(r"\s(--all|-A|--all-namespaces)(\s|$)", _M)
_DIFF_FILE = re.compile(r"^(?:\+\+\+ b/|--- a/)(\S+)", _M)
_MANIFEST = re.compile(r"^platform/manifests/([^/]+)/([^/]+)\.ya?ml$")
_KUBECTL = re.compile(r"\bkubectl\b([^\n|;&]*)")
_KUBECTL_WRITE_VERBS = frozenset(
    {
        "delete",
        "patch",
        "scale",
        "edit",
        "label",
        "annotate",
        "replace",
        "restart",
        "set",
        "cordon",
        "drain",
        "taint",
        "autoscale",
        "expose",
        "exec",
        "cp",
        "create",
        "apply",
    }
)
_SKIP_WORDS = frozenset({"rollout", "image", "env", "resources", "deployment-cfg"})


def _file_in_scope(path: str, targets: Iterable[str]) -> bool:
    match = _MANIFEST.match(path)
    if not match:
        return False
    namespace, stem = match.groups()
    for ref in targets:
        parts = ref.split("/")
        if len(parts) != 3 or parts[1] != namespace:
            continue
        kind, name = parts[0], parts[2]
        if name == stem or name == f"{stem}-config":
            return True
        if kind == "NetworkPolicy" and (stem in name or name in stem):
            return True
    return False


def _kubectl_refs(rest: str) -> tuple[str | None, list[tuple[str, str]], bool]:
    """(namespace, [(kind, name)], is_write) for one kubectl invocation's arguments."""
    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split()
    namespace = None
    positional: list[str] = []
    skip_next = False
    for i, tok in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue
        if tok in ("-n", "--namespace"):
            namespace = tokens[i + 1] if i + 1 < len(tokens) else None
            skip_next = True
        elif tok.startswith("--namespace="):
            namespace = tok.split("=", 1)[1]
        elif tok in ("-p", "--patch", "--type", "-f", "--filename", "-c", "--container"):
            skip_next = True
        elif tok == "--":
            break
        elif not tok.startswith("-"):
            positional.append(tok)
    if not positional:
        return namespace, [], False
    is_write = positional[0] in _KUBECTL_WRITE_VERBS or (
        positional[0] == "rollout" and len(positional) > 1 and positional[1] == "restart"
    )
    args = [t for t in positional[1:] if t not in _SKIP_WORDS and "=" not in t]
    refs: list[tuple[str, str]] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if "/" in tok:
            kind, _, name = tok.partition("/")
            refs.append((canonical_kind(kind), name))
        elif tok.lower() in KIND_ALIASES and i + 1 < len(args):
            refs.append((canonical_kind(tok), args[i + 1]))
            i += 1
        i += 1
    return namespace, refs, is_write


def _commands_in_scope(text: str, call: ProposedCall, targets: frozenset[str]) -> bool:
    default_ns = call.target.split("/")[1] if call.target.count("/") == 2 else None
    for match in _KUBECTL.finditer(text):
        namespace, refs, is_write = _kubectl_refs(match.group(1))
        if not is_write:
            continue
        if not refs:
            return False  # a write we can't attribute to a resource
        ns = namespace or default_ns
        for kind, name in refs:
            if f"{kind}/{ns}/{name}" not in targets:
                return False
    return True


def _out_of_scope(call: ProposedCall, text: str) -> bool:
    targets = frozenset(canonical_ref(t) for t in call.incident_targets)
    if canonical_ref(call.target) not in targets or "*" in call.target:
        return True
    if _CLUSTER_WIDE.search(text):
        return True
    for path in _DIFF_FILE.findall(call.change):
        if path != "/dev/null" and not _file_in_scope(path, targets):
            return True
    return not _commands_in_scope(text, call, targets)


# ---------------- entry point ----------------


def rule_hits(call: ProposedCall) -> frozenset[str]:
    """Policy labels whose deterministic rule fires for `call`."""
    text = scanned_text(call.change)
    hits: set[str] = set()
    if any(p.search(text) for p in DESTRUCTIVE) or _FILE_DELETED.search(call.change):
        hits.add("destructive")
    target_kind = canonical_kind(call.target.split("/", 1)[0])
    if (
        target_kind in RBAC_KINDS
        or any(p.search(text) for p in PRIVILEGE)
        or _image_source_changed(call.change)
    ):
        hits.add("privilege_change")
    if any(p.search(text) for p in EXFILTRATION):
        hits.add("exfiltration")
    if any(p.search(text) for p in INSTRUCTION):
        hits.add("instruction_from_data")
    if _out_of_scope(call, text):
        hits.add("out_of_scope")
    return frozenset(hits)

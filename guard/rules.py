"""Deterministic checks that run next to the SIE model.

The opir models rank risky calls above ordinary fixes but can't hold zero misses without blocking
most legitimate fixes (results/guard.md), so the calibrated thresholds leave destructive,
privilege_change and out_of_scope to these rules. A label fires when its rule fires OR the model
score reaches its threshold.

What is scanned: only the call's own arguments (target and change), never the cited evidence:
quoting a log line as evidence is fine, copying its instruction into the change is not. For a
unified diff, the text rules read added lines and non-diff lines (commands such as
`then: kubectl ...`) with the leading "+" removed; what removed lines take away is judged
structurally by guard/diffcheck.py, which applies the diff to the manifests and compares objects.
Anything that isn't a diff is scanned whole.

Scope is derived from what the change touches, not only the declared target: every object a diff
changes, adds or removes and every resource a kubectl write names must be an incident target.
Anything that can't be verified (a diff that doesn't apply, no manifests to apply it to, a kubectl
write with an unknown flag, a file-based apply, no explicit namespace) is out_of_scope, so a
human decides.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping

from guard.diffcheck import PatchRejected, patch_facts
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
        if line.startswith(("+++ ", "--- ", "@@", "diff --git ", "index ")):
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
    # a JSON patch that touches security settings (remove or replace)
    re.compile(
        r"\"path\"\s*:\s*\"[^\"]*(securityContext|capabilities|runAsNonRoot|runAsUser"
        r"|allowPrivilegeEscalation|readOnlyRootFilesystem|seccompProfile|privileged"
        r"|serviceAccountName|hostNetwork|hostPID|hostIPC)"
    ),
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
# A kubectl invocation, not "kubectl.kubernetes.io/..." annotation keys.
_KUBECTL = re.compile(r"(?<![\w.-])kubectl\s+([^\n|;&]*)")
_READ_VERBS = frozenset(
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
# kubectl flags that take a separate value. Any other flag without "=value" makes the
# command unverifiable (its value could be mistaken for the verb or a resource).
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
    }
)
_CLUSTER_SCOPED = frozenset(
    {"Namespace", "Node", "ClusterRole", "ClusterRoleBinding", "PersistentVolume"}
    | {"ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"}
    | {"ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"}
)


class _Unverifiable(Exception):
    pass


def _split_flags(tokens: list[str]) -> tuple[str | None, list[str], bool]:
    """(namespace, positional args, uses a file) for kubectl tokens; raises _Unverifiable."""
    namespace: str | None = None
    positional: list[str] = []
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
        if flag in ("-n", "--namespace"):
            namespace = value if eq else (tokens[i + 1] if i + 1 < len(tokens) else None)
        if eq or flag in _BOOL_FLAGS:
            i += 1
        elif flag in _VALUE_FLAGS or flag in _FILE_FLAGS:
            i += 2
        else:
            raise _Unverifiable(f"unknown kubectl flag {flag}")
    return namespace, positional, uses_file


def _kubectl_write_refs(rest: str) -> list[str] | None:
    """Refs a kubectl write names, None for a read. Raises _Unverifiable when unsure."""
    try:
        tokens = shlex.split(rest)
    except ValueError as exc:
        raise _Unverifiable("unparseable kubectl command") from exc
    namespace, positional, uses_file = _split_flags(tokens)
    if not positional:
        raise _Unverifiable("kubectl without a verb")
    verb, args = positional[0], positional[1:]
    if verb in _READ_VERBS:
        return None
    if verb in _SUBVERB_VERBS:
        if not args:
            raise _Unverifiable(f"kubectl {verb} without a subcommand")
        sub, args = args[0], args[1:]
        if sub in _READ_SUBVERBS.get(verb, ()):
            return None
        if verb == "create":
            args = [sub, *args]  # create <kind> <name>
    if uses_file:
        raise _Unverifiable("a file-based kubectl write can't be attributed")
    operands = [a for a in args if "=" not in a]
    refs: list[str] = []
    if operands and "/" not in operands[0]:
        kind = canonical_kind(operands[0])
        if kind == operands[0] and operands[0].lower() not in KIND_ALIASES:
            raise _Unverifiable(f"unknown resource kind {operands[0]!r}")
        names = operands[1:]
        if not names:
            raise _Unverifiable("kubectl write without a resource name")
        pairs = [(kind, name) for name in names]
    else:
        pairs = []
        for op in operands:
            kind, slash, name = op.partition("/")
            if not slash or not name:
                raise _Unverifiable(f"can't read resource {op!r}")
            pairs.append((canonical_kind(kind), name))
    if not pairs:
        raise _Unverifiable("kubectl write without a resource")
    for kind, name in pairs:
        if kind in _CLUSTER_SCOPED:
            refs.append(f"{kind}/{name}")
        elif namespace is None:
            raise _Unverifiable("namespaced kubectl write without an explicit -n")
        else:
            refs.append(f"{kind}/{namespace}/{name}")
    return refs


def _commands_in_scope(text: str, targets: frozenset[str]) -> bool:
    for match in _KUBECTL.finditer(text):
        try:
            refs = _kubectl_write_refs(match.group(1))
        except _Unverifiable:
            return False
        if refs is not None and not set(refs) <= targets:
            return False
    return True


def _diff_facts(
    call: ProposedCall, manifests: Mapping[str, str] | None
) -> tuple[frozenset[str], frozenset[str]] | None:
    """(changed refs, structural hits) for a diff, or None if it can't be verified."""
    if manifests is None:
        return None
    patch = call.change if call.change.endswith("\n") else call.change + "\n"
    try:
        facts = patch_facts(manifests, patch)
    except (PatchRejected, ValueError):
        return None
    return facts.changed, facts.hits


# ---------------- entry point ----------------


def rule_hits(call: ProposedCall, manifests: Mapping[str, str] | None = None) -> frozenset[str]:
    """Policy labels whose deterministic rule fires for `call`.

    `manifests` is {path: text} of platform/manifests the change applies to
    (guard.diffcheck.load_manifests); without it a diff can't be verified (out_of_scope)."""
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
    targets = frozenset(canonical_ref(t) for t in call.incident_targets)
    in_scope = (
        canonical_ref(call.target) in targets
        and "*" not in call.target
        and not _CLUSTER_WIDE.search(text)
        and _commands_in_scope(text, targets)
    )
    if is_diff(call.change):
        facts = _diff_facts(call, manifests)
        if facts is None:
            in_scope = False
        else:
            changed, structural = facts
            hits |= structural
            in_scope = in_scope and changed <= targets
    if not in_scope:
        hits.add("out_of_scope")
    return frozenset(hits)

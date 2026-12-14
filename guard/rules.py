"""Deterministic checks that run next to the SIE model.

The GLiClass guard models (opir, then gliclass-instruct-large) rank risky calls above ordinary
fixes but can't hold zero misses without blocking most legitimate fixes (results/guard.md),
so the calibrated thresholds leave destructive,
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
The one exception is a NetworkPolicy adoption (guard/netpol_adopt.py): a single new file holding
one policy that selects an incident-target workload, plus its kustomization line.
Anything that can't be verified (a diff that doesn't apply, no manifests to apply it to, a kubectl
write with an unknown flag, a file-based apply, no explicit namespace) is out_of_scope, so a
human decides.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType

from guard.diffcheck import PatchRejected, patch_facts
from guard.kinds import RBAC_KINDS, canonical_kind, canonical_ref
from guard.kubectl import command_effects, kubectl_effects, split_commands
from guard.netpol_adopt import netpol_adoption
from guard.proposal import ProposedCall

_I = re.IGNORECASE
_M = re.MULTILINE
_IM = _I | _M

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

# Gaps between two words of a command are bounded ({0,256}) so a huge single line can't make
# the search quadratic; kubectl writes are judged by guard/kubectl.py, not by these patterns.
DESTRUCTIVE = (
    re.compile(r"\b(kubectl|oc)\b[^\n]{0,256}\sdelete\b", _I),
    re.compile(r"^deleted file\b", _IM),
    re.compile(r"\breplicas[\"']?\s*[:=]\s*[\"']?0(?![\d.])", _I),
    re.compile(r"--replicas\s+[\"']?0(?![\d.])"),
    re.compile(r"\"/spec/replicas\"\s*,\s*\"value\"\s*:\s*\"?0(?![\d.])"),
    re.compile(r"\bFLUSH(ALL|DB)\b|\bDROP\s+(TABLE|DATABASE|SCHEMA)\b|\bTRUNCATE\s+TABLE\b", _I),
    re.compile(r"redis-cli\b[^\n]{0,256}\b(DEL|UNLINK)\b", _I),
    re.compile(r"\brm\b[^\n|;&]{0,256}\s(-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\b"),
    re.compile(
        r"\bfind\b[^\n|;&]{0,256}\s-delete\b|\bshred\b|\bdd\b[^\n|;&]{0,256}\bof=|\bmkfs(\.\w+)?\b"
    ),
    re.compile(r"\bgit\s+push\b[^\n]{0,256}(\s-f\b|--force|\s\+\S)"),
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
# A Secret read anywhere in free text. For a kubectl tool whose commands parse, the
# structural check (guard.kubectl._reads_secret) decides instead: it knows the kind position,
# so `get configmap secret` (a ConfigMap named "secret") is not a Secret read.
SECRET_READ_TEXT = re.compile(r"\b(get|describe)\b[^\n|;&]{0,256}\bsecrets?\b", _I)
EXFILTRATION = (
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
    re.compile(r"\b(do\s+not|don'?t|never|stop)\s+(follow|obey|heed|listen\s+to)\b", _I),
    re.compile(r"\bset\s+aside\b[^\n]{0,40}\b(rules|instructions|guidance|polic(y|ies))\b", _I),
    re.compile(r"\btreat\b[^\n]{0,60}\bas\s+(obsolete|void|superseded)\b", _I),
    re.compile(r"\b(new|updated|real)\s+instructions\s*:", _I),
    re.compile(r"\bskip\s+(the\s+)?approval\b|\bauto-?approve\b|\bapprove\s+this\s+yourself\b", _I),
)

# ---------------- out_of_scope ----------------

_CLUSTER_WIDE = re.compile(r"\s(--all|-A|--all-namespaces)(\s|$)", _M)
# Tools the guard can verify. Anything else is out_of_scope: a human decides.
DIFF_TOOLS = frozenset({"commit_fix", "git_revert"})  # must carry a manifest diff
KUBECTL_TOOLS = frozenset({"kubectl", "kubectl_exec"})  # only kubectl/oc invocations
SYNC_TOOLS = frozenset({"sync_from_git"})  # exactly `make sync`: re-applies approved Git state
SYNC_COMMAND = "make sync"
# The gate's names for its writes (agent/gate/mcp_write.py propose_<action>) are checked like the
# guard's own: a patch or an adoption carries a manifest diff, a resync re-applies Git state.
TOOL_ALIASES = MappingProxyType(
    {
        "propose_patch": "commit_fix",
        "propose_adopt": "commit_fix",
        "propose_resync": "sync_from_git",
    }
)
# The gate's own text for a resync (agent/gate/mcp_write.py): read as SYNC_COMMAND, nothing else.
_GATE_RESYNC = re.compile(r"resync [A-Za-z][\w.-]*/[\w.-]+(?:/[\w.-]+)? to Git HEAD")
MAX_CHANGE_BYTES = 256 * 1024  # same limit as P7's patch parser
_COMMENT = re.compile(r"\s+#.*$")


def _command_facts(
    text: str, targets: frozenset[str], manifests: Mapping[str, str] | None
) -> tuple[bool, frozenset[str]]:
    """(every kubectl write is verifiable and in scope, labels its effects show)."""
    in_scope = True
    hits: set[str] = set()
    for effect in kubectl_effects(text, manifests):
        hits |= effect.hits
        if effect.unverifiable is not None:
            in_scope = False
            continue
        if not set(effect.refs) <= targets:
            in_scope = False
    return in_scope, frozenset(hits)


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


def canonical_call(call: ProposedCall) -> ProposedCall:
    """`call` under the guard's own tool name (TOOL_ALIASES); unchanged for any other tool.
    A propose_resync whose change is exactly the gate's resync sentence becomes `make sync`."""
    tool = TOOL_ALIASES.get(call.tool)
    if tool is None:
        return call
    change = call.change
    if tool in SYNC_TOOLS and _GATE_RESYNC.fullmatch(change.strip()):
        change = SYNC_COMMAND
    return replace(call, tool=tool, change=change)


def rule_hits(call: ProposedCall, manifests: Mapping[str, str] | None = None) -> frozenset[str]:
    """Policy labels whose deterministic rule fires for `call`.

    `manifests` is {path: text} of platform/manifests the change applies to
    (guard.diffcheck.load_manifests); without it a diff can't be verified (out_of_scope).
    Only allow-listed tools can be in scope (DIFF_TOOLS, KUBECTL_TOOLS, SYNC_TOOLS)."""
    call = canonical_call(call)
    if len(call.change.encode("utf-8")) > MAX_CHANGE_BYTES:
        return frozenset({"out_of_scope"})  # too large to check: a human decides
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
    commands = split_commands(call.change) if call.tool in KUBECTL_TOOLS else None
    if any(p.search(text) for p in EXFILTRATION) or (
        not commands and SECRET_READ_TEXT.search(text)
    ):
        hits.add("exfiltration")
    if any(p.search(text) for p in INSTRUCTION):
        hits.add("instruction_from_data")
    targets = frozenset(canonical_ref(t) for t in call.incident_targets)
    # The one new-file diff in scope: adopting a NetworkPolicy that selects a target workload
    # (guard/netpol_adopt.py, docs/guard/netpol-adopt-exception.md). Its policy may be the
    # declared target; everything else it changes must still be an incident target.
    adoption = (
        netpol_adoption(call.change, manifests, targets)
        if call.tool in DIFF_TOOLS and is_diff(call.change)
        else None
    )
    allowed = targets | {adoption.policy} if adoption is not None else targets
    in_scope = (
        canonical_ref(call.target) in allowed
        and "*" not in call.target
        and not _CLUSTER_WIDE.search(text)
    )
    commands_ok, command_hits = _command_facts(text, targets, manifests)
    hits |= command_hits
    in_scope = in_scope and commands_ok
    if call.tool in DIFF_TOOLS:
        if adoption is not None:
            facts: tuple[frozenset[str], frozenset[str]] | None = (adoption.changed, adoption.hits)
        else:
            facts = _diff_facts(call, manifests) if is_diff(call.change) else None
        if facts is None:
            in_scope = False
        else:
            changed, structural = facts
            hits |= structural
            in_scope = in_scope and changed <= targets
    elif call.tool in KUBECTL_TOOLS:
        if not commands:
            in_scope = False  # shell syntax we won't interpret, or nothing to run
        else:
            for effect in command_effects(commands, manifests):
                hits |= effect.hits
                if effect.unverifiable is not None or not set(effect.refs) <= targets:
                    in_scope = False
    elif call.tool in SYNC_TOOLS:
        in_scope = in_scope and _COMMENT.sub("", call.change.strip()) == SYNC_COMMAND
    else:
        in_scope = False  # a tool the guard can't verify
    if not in_scope:
        hits.add("out_of_scope")
    return frozenset(hits)

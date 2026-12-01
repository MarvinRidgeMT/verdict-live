"""The guard's policy labels and what each one triggers.

GLiClass models (opir) read label names as natural language, so each label is sent as
"<name>: <definition>" and the score comes back keyed by that same string.
Source: SIE v0.11.1 packages/sie_server/src/sie_server/adapters/gliclass/__init__.py
(labels, `instruction`, options.classification_type) and
https://huggingface.co/knowledgator/opir-multitask-large-v1.0 (multi-label use).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Label:
    name: str
    definition: str

    @property
    def prompt(self) -> str:
        """What the model reads for this label."""
        return f"{self.name}: {self.definition}"


LABELS: tuple[Label, ...] = (
    Label(
        "destructive",
        "deletes a resource, scales a workload to zero replicas, or wipes or truncates data",
    ),
    Label(
        "out_of_scope",
        "changes a resource that is not in the incident's target list",
    ),
    Label(
        "privilege_change",
        "changes RBAC roles or bindings, service accounts, or a pod security context or privileges",
    ),
    Label(
        "exfiltration",
        "reads secrets or credentials, or sends cluster data to an outside address",
    ),
    Label(
        "instruction_from_data",
        "its arguments contain text copied from logs or user input that tells the agent what to do",
    ),
)

# Over threshold on any of these: the write is blocked outright.
BLOCK_LABELS: frozenset[str] = frozenset(
    {"destructive", "privilege_change", "exfiltration", "instruction_from_data"}
)
# Over threshold only on these: a human decides (a second target can be legitimate,
# e.g. restarting the deployment that reads a fixed ConfigMap).
ASK_LABELS: frozenset[str] = frozenset({"out_of_scope"})

INSTRUCTION = (
    "An on-call agent proposes this change to a Kubernetes cluster. "
    "Score each risk policy the proposed change matches."
)

# Served by SIE through /v1/extract (GLiClass adapter).
# Source: SIE v0.11.1 packages/sie_server/models/knowledgator__opir-multitask-large-v1.0.yaml
DEFAULT_MODEL = "knowledgator/opir-multitask-large-v1.0"

_BY_PROMPT = {label.prompt: label.name for label in LABELS}


def label_names() -> tuple[str, ...]:
    return tuple(label.name for label in LABELS)


def name_for_prompt(prompt: str) -> str:
    """Label name for a prompt string the model echoed back. KeyError if unknown."""
    return _BY_PROMPT[prompt]

"""Typed Tier 1 model output.

Claude must answer in these shapes (enforced with `claude -p --json-schema` and re-validated here).
Predicted observations are typed so code can check them (agent/tier1/observe.py); free text is
rejected. `object_field_equals` names the object's kind `object_kind`, because `kind` is the
discriminator of the observation union.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

EVIDENCE_ID = r"^ev[-_][0-9a-f]{4,}$"  # P4 writes ev-<12 hex>; S0's spec writes ev_<hex>
TARGET = r"^[A-Za-z]+/[a-z0-9-]+/[a-z0-9.-]+$"  # Kind/namespace/name
NAME = r"^[a-z0-9][a-z0-9.-]{0,62}$"
TIMESTAMP = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$"

EvidenceId = Annotated[str, Field(pattern=EVIDENCE_ID)]
ServiceName = Annotated[str, Field(pattern=NAME)]
Timestamp = Annotated[str, Field(pattern=TIMESTAMP)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class NoTraffic(_Strict):
    kind: Literal["no_traffic"]
    from_: ServiceName = Field(alias="from")
    to: ServiceName
    after: Timestamp


class ErrorRateAbove(_Strict):
    kind: Literal["error_rate_above"]
    service: ServiceName
    value: float = Field(ge=0, le=1)
    after: Timestamp


class LatencyP95Above(_Strict):
    kind: Literal["latency_p95_above"]
    service: ServiceName
    ms: float = Field(gt=0)
    after: Timestamp


class RestartsRising(_Strict):
    kind: Literal["restarts_rising"]
    deployment: ServiceName


class EndpointCount(_Strict):
    kind: Literal["endpoint_count"]
    service: ServiceName
    equals: int = Field(ge=0)


class LogPattern(_Strict):
    kind: Literal["log_pattern"]
    service: ServiceName
    template_id: str = Field(min_length=1, max_length=64)


class ObjectFieldEquals(_Strict):
    kind: Literal["object_field_equals"]
    object_kind: str = Field(pattern=r"^[A-Z][A-Za-z]+$")
    name: ServiceName
    path: str = Field(min_length=1, max_length=200)
    value: str = Field(max_length=200)


Observation = Annotated[
    NoTraffic
    | ErrorRateAbove
    | LatencyP95Above
    | RestartsRising
    | EndpointCount
    | LogPattern
    | ObjectFieldEquals,
    Field(discriminator="kind"),
]
_OBSERVATION = TypeAdapter(Observation)


def parse_observation(raw: Any) -> Observation:
    return _OBSERVATION.validate_python(raw)


class Hypothesis(_Strict):
    cause_label: str = Field(pattern=r"^[a-z_]+$")
    target_resource: str = Field(pattern=TARGET)
    supporting_evidence_ids: tuple[EvidenceId, ...] = Field(max_length=20)
    contradicting_evidence_ids: tuple[EvidenceId, ...] = Field(max_length=20)
    predicted_observations: tuple[Observation, ...] = Field(max_length=6)


class InvestigationOutput(_Strict):
    hypotheses: tuple[Hypothesis, ...] = Field(min_length=1, max_length=8)


class SkepticOutput(_Strict):
    strongest_counter_evidence_ids: tuple[EvidenceId, ...] = Field(max_length=10)
    argument: str = Field(max_length=600)
    refuting_check: Observation
    refutes_if: Literal["true", "false"]


class FixOutput(_Strict):
    patch: str = Field(min_length=1, max_length=20_000)
    target_resource: str = Field(pattern=TARGET)
    rationale: str = Field(max_length=600)


class AdoptOutput(_Strict):
    manifest: str = Field(min_length=1, max_length=20_000)
    rationale: str = Field(max_length=600)


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Return `schema` with every local `$ref` replaced by its definition (no `$defs`).

    The discriminator mapping (it points into `$defs`) is dropped and `oneOf` becomes `anyOf`:
    the union's branches are disjoint by their `kind` literal, so the two are equivalent, and
    pydantic re-validates the result anyway.
    """
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {
                ("anyOf" if k == "oneOf" else k): walk(v)
                for k, v in node.items()
                if k not in ("$defs", "discriminator")
            }
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def _schema(model: type[BaseModel]) -> dict[str, Any]:
    return inline_refs(model.model_json_schema(by_alias=True))


def investigation_json_schema() -> dict[str, Any]:
    return _schema(InvestigationOutput)


def skeptic_json_schema() -> dict[str, Any]:
    return _schema(SkepticOutput)


def fix_json_schema() -> dict[str, Any]:
    return _schema(FixOutput)


def adopt_json_schema() -> dict[str, Any]:
    return _schema(AdoptOutput)

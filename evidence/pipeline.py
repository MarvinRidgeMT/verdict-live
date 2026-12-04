"""incident.json -> evidence.json (contracts/evidence.schema.json v1.0).

Order: rule facts (always) -> logs (templates, rule entities, SIE entities) -> target signals ->
cause scores (class.fault_cause per target) -> decide (class.decide) -> runbooks, memory and
alert groups (extra). Every fact gets an ev-id and a run-log line; every uncached SIE call
writes its own line too. With VERDICT_SIE=off or no key the same file is produced from rules
only (`sie: off`), which is the ablation baseline.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from evidence import (
    cause_scores,
    config,
    decide,
    errors,
    facts,
    features,
    graph,
    grouping,
    memory,
    search,
    sie,
    templates,
)
from evidence import logs as logread
from evidence.text import clip, looks_like_error, strip_log_prefix
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest, utc_now_iso

SCHEMA_VERSION = "1.0"
PRODUCER_ON = "sie.evidence"
PRODUCER_OFF = "evidence.rules"
# Fact lines are not model calls: component `evidence`, model null, in both modes. Only
# `sie.<job>` lines (evidence.sie) are SIE calls and `fallback.<stage>` lines (sie.log_fallback)
# rules-only steps; the eval counts and prices by those prefixes (docs/eval/sut-contract.md).
FACT_COMPONENT = "evidence"
MAX_SIE_LINES = 24
TOP_TEMPLATES = 8
# GLiNER2 reads natural-language labels better than snake_case ones (live check: with
# "grpc_code" it found nothing on a gRPC error line, with "gRPC status code" it found
# "Unavailable"). SIE answers with the label it was sent; we map it back to errors.LABELS.
SIE_ENTITY_LABELS = {
    "error message": "error_message",
    "exception type": "exception_type",
    "remote host": "remote_host",
    "remote port": "remote_port",
    "configuration key": "config_key",
    "HTTP status code": "http_status",
    "gRPC status code": "grpc_code",
    "timeout duration": "timeout_ms",
    "memory size": "memory_value",
}
assert set(SIE_ENTITY_LABELS.values()) == set(errors.LABELS)


def merge_entities(
    rules: list[dict[str, Any]], model: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Rule entities first, then SIE entities they don't already have (same label and text,
    case ignored). SIE can add entities but never removes one a rule found."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for source, ents in (("rules", rules), ("sie", model)):
        for e in ents:
            key = (str(e.get("label")), str(e.get("text") or "").strip().lower())
            if not key[1] or key in seen:
                continue
            seen.add(key)
            out.append({**e, "source": source})
    return out


class Recorder:
    """Assigns evidence ids and writes one run-log line per fact (component `evidence`)."""

    def __init__(self, runlog: Path | None, run_id: str, incident_id: str):
        self.runlog, self.run_id, self.incident_id = runlog, run_id, incident_id
        self.facts: list[dict[str, Any]] = []

    def add(self, fact: dict[str, Any], tool: str) -> dict[str, Any]:
        evidence_id = new_id("ev")
        fact = {"evidence_id": evidence_id, **fact}
        fact["text"] = clip(fact["text"], 500)
        if "score" in fact:
            fact["score"] = max(0.0, min(1.0, float(fact["score"])))
        if self.runlog is not None:
            append_runlog(
                self.runlog,
                run_id=self.run_id,
                incident_id=self.incident_id,
                component=FACT_COMPONENT,
                tier="0",
                model=None,
                tokens_in=0,
                tokens_out=0,
                cost_usd=0,
                latency_ms=0.0,
                tool=tool,
                args_digest=args_digest({"kind": fact["kind"], "subject": fact["subject"]}),
                ok=True,
                result_summary=fact["text"][:300],
                evidence_id=evidence_id,
            )
        self.facts.append(fact)
        return fact


def _service_logs(incident: dict[str, Any], logs_dir: Path, mode: str):
    """Yield (pointer, service, LogText) for each readable log pointer."""
    for ptr in incident.get("log_pointers") or []:
        lt = logread.read(ptr, logs_dir, mode)
        if lt is not None:
            yield ptr, graph.service_of_pod(ptr["pod"]) or ptr["pod"], lt


def _subject(ptr: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "Pod",
        "name": ptr["pod"],
        "namespace": ptr["namespace"],
        "container": ptr["container"],
    }


def build(
    incident_path: Path,
    run_dir: Path,
    *,
    run_id: str,
    logs_mode: str = "auto",
    write_runlog: bool = True,
    memory_k: int = 3,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    config.load_dotenv()
    incident = json.loads(incident_path.read_text(encoding="utf-8"))
    iid = incident["incident_id"]
    st = config.settings()
    use_sie = st.sie_on and sie.available()
    runlog = run_dir / "runlog.jsonl" if write_runlog else None

    def stage_on(job: str) -> bool:
        return use_sie and st.job_enabled(job)

    def why_off(job: str) -> str:
        return (
            f"job {job} off (VERDICT_SIE_OFF)" if use_sie else "SIE off (VERDICT_SIE=off or no key)"
        )

    rec = Recorder(runlog, run_id, iid)
    sie.set_run_context(str(runlog) if runlog else None, run_id, iid)
    notes: list[str] = []
    spent_before = sie.ledger_total() if use_sie else 0.0

    # 1. rule facts
    for f in facts.all_rule_facts(incident):
        rec.add(f, tool=f"rule.{f['kind']}")

    # 2. logs
    logs_by_service: dict[str, list[str]] = defaultdict(list)
    tpl_rows: list[dict[str, Any]] = []
    error_lines: list[tuple[dict[str, Any], str]] = []
    for ptr, svc, lt in _service_logs(incident, incident_path.parent / "logs", logs_mode):
        logs_by_service[svc].extend(lt.lines)
        if lt.truncated:
            notes.append(f"{ptr['pod']}/{ptr['container']}: kept last {len(lt.lines)} lines")
        where = f"{ptr['pod']}/{ptr['container']}" + (" (previous)" if ptr.get("previous") else "")
        first = next((ln for ln in lt.lines if looks_like_error(ln)), None)
        if first:
            body = strip_log_prefix(first)
            rec.add(
                {
                    "kind": "log.first_error_line",
                    "subject": _subject(ptr),
                    "text": f"First error line in {where}: {body}",
                    "value": {"line": body[:300], "entities": errors.extract(body)},
                },
                tool="rule.log.first_error_line",
            )
        for tpl in templates.mine(lt.lines)[:TOP_TEMPLATES]:
            if not tpl.error:
                continue
            row = {
                "service": svc,
                "pod": ptr["pod"],
                "container": ptr["container"],
                "template_id": tpl.template_id,
                "template": tpl.text[:300],
                "count": tpl.count,
                "novelty": templates.novelty(tpl, len(lt.lines), None),
                "example": tpl.example,
            }
            tpl_rows.append(row)
            error_lines.append((ptr, tpl.example))
    tpl_rows.sort(key=lambda r: (-r["novelty"], -r["count"]))
    for row in tpl_rows[:TOP_TEMPLATES]:
        ptr = {"pod": row["pod"], "namespace": graph.NAMESPACE, "container": row["container"]}
        rec.add(
            {
                "kind": "log.error_template",
                "subject": _subject(ptr),
                "text": f"{row['service']} logged x{row['count']}: {row['template']}",
                "value": {k: row[k] for k in ("template_id", "template", "count", "novelty")},
            },
            tool="rule.log.template",
        )

    # 3. entities on the top error lines: rules always, SIE entities merged in when on
    sie_errors: dict[str, int] = defaultdict(int)
    picked = error_lines[:MAX_SIE_LINES]
    rule_lists: list[list[dict[str, Any]]] = [errors.extract(t) for _, t in picked]
    sie_lists: list[list[dict[str, Any]]] = [[] for _ in picked]
    entity_source = "rules"
    if picked and not stage_on("extract"):
        sie.log_fallback("extract", f"rule entities only: {why_off('extract')}")
    if picked and stage_on("extract"):
        try:
            res = sie.extract("extract", [t for _, t in picked], labels=list(SIE_ENTITY_LABELS))
            sie_lists = [
                [
                    {
                        "label": SIE_ENTITY_LABELS.get(e.get("label"), e.get("label")),
                        "text": e.get("text"),
                        "score": float(e.get("score") or 0),
                    }
                    for e in (r.get("entities") or [])
                ]
                for r in res
            ]
            entity_source = "rules+sie"
        except sie.SieError as exc:
            notes.append(f"extract fell back to rules: {exc}"[:200])
            sie.log_fallback("extract", f"rule entities only: {exc}")
    for (ptr, line), rule_ents, sie_ents in zip(picked, rule_lists, sie_lists, strict=True):
        ents = merge_entities(rule_ents, sie_ents)
        if not ents:
            continue
        svc = graph.service_of_pod(ptr["pod"]) or ptr["pod"]
        sie_errors[svc] += sum(e["label"] in ("error_message", "exception_type") for e in sie_ents)
        rec.add(
            {
                "kind": "log.entities",
                "subject": _subject(ptr),
                "text": f"{svc}: " + "; ".join(f"{e['label']}={e['text']}" for e in ents[:6]),
                "value": {
                    "line": strip_log_prefix(line)[:300],
                    "entities": ents[:12],
                    "source": entity_source,
                },
            },
            tool=f"{entity_source}.extract",
        )

    # 4. target signals -> cause scores
    sig = features.collect(
        incident, rec.facts, logs_by_service, sie_errors if entity_source != "rules" else None
    )
    model = cause_scores.CauseModel.load()
    scores = cause_scores.score_targets(sig, model)
    best: dict[str, tuple[str, float]] = {}
    for key, p in scores.items():
        label, target = cause_scores.target_of(key)
        svc = target.rsplit("/", 1)[-1]
        if svc not in best or p > best[svc][1]:
            best[svc] = (label, p)
    for svc, (label, p) in sorted(best.items(), key=lambda kv: -kv[1][1]):
        per = {cause_scores.target_of(k)[0]: v for k, v in scores.items() if k.endswith(f"/{svc}")}
        rec.add(
            {
                "kind": "class.fault_cause",
                "subject": {"kind": "Deployment", "name": svc, "namespace": graph.NAMESPACE},
                "text": f"Most likely cause for {svc}: {label} (p={p:.2f}, {model.source} model).",
                "value": {
                    "label": label,
                    "scores": per,
                    "signals": {k: v for k, v in sig[svc].values.items() if v},
                    "evidence_ids": sig[svc].evidence_ids[:10],
                },
                "score": p,
            },
            tool=f"model.cause_scores.{model.source}",
        )

    # 5. decide
    state = decide.state_text(rec.facts, tpl_rows)
    dec = decide.decide(scores, state, stage_on("decide"))
    if dec["fallback"]:
        notes.append(f"decide fell back to rules: {dec['fallback']}"[:200])
        sie.log_fallback("decide", f"rules-only route: {dec['fallback']}")
    elif not stage_on("decide"):
        sie.log_fallback("decide", f"rules-only route: {why_off('decide')}")
    # Tier 0 routing reads class.decide by its target Deployment and `score`
    # (agent/tier0/facts.py decide_score; contracts/examples/evidence.example.json).
    parts = (dec["target"] or "").split("/")
    subject = (
        {"kind": parts[0], "namespace": parts[1], "name": parts[2]}
        if len(parts) == 3 and all(parts)
        else {"kind": "Incident", "name": iid, "namespace": None}
    )
    rec.add(
        {
            "kind": "class.decide",
            "subject": subject,
            "text": f"Route: {dec['label']} ({dec['source']}, p={dec['score']:.2f}): "
            + "; ".join(dec["why"]),
            "value": {"label": dec["label"], "answers": dec["answers"]},
            "score": dec["score"],
        },
        tool="model.decide",
    )

    # 6. classify (SIE zero-shot over cause descriptions; extra only, never used by the scores)
    sie_classify: list[dict[str, Any]] = []
    if not stage_on("classify"):
        sie.log_fallback("classify", f"no zero-shot classification: {why_off('classify')}")
    else:
        try:
            labels = [d for c, d in config.cause_descriptions().items() if c != "unknown"]
            res = sie.extract("classify", [state], labels=labels)
            sie_classify = (res[0].get("classifications") or [])[:5] if res else []
        except sie.SieError as exc:
            notes.append(f"classify skipped: {exc}"[:200])
            sie.log_fallback("classify", f"no zero-shot classification: {exc}")

    # 7. runbooks, memory, groups
    query = " ".join(
        [f["text"] for f in rec.facts if not f["kind"].startswith(("class.", "change."))][:10]
        + [r["template"] for r in tpl_rows[:5]]
    )
    hits = search.search(query, k=3, use_sie=stage_on("rerank"))
    if hits and not stage_on("rerank"):
        sie.log_fallback("rerank", f"runbook search BM25 only: {why_off('rerank')}")
    similar = memory.lookup(query, k=memory_k, use_sie=stage_on("embed"))
    if similar and not stage_on("embed"):
        sie.log_fallback("memory", f"similar incidents BM25 only: {why_off('embed')}")
    firing = [a for a in incident.get("alerts") or [] if a.get("status") == "firing"]
    groups = grouping.summary(firing, stage_on("embed"))
    if firing and not stage_on("embed"):
        sie.log_fallback("group", f"dependency-path rule only: {why_off('embed')}")

    # 8. spanmetrics peaks, for the report's impact section. Added last, after every step that
    # reads rec.facts, so they change no score, route, search or decide input, and a reader that
    # keeps only the first N facts (agent/tier1/evidence_facts.py MAX_FACTS) drops them first.
    for f in facts.metric_facts(incident):
        rec.add(f, tool=f"rule.{f['kind']}")

    spent = round(sie.ledger_total() - spent_before, 6) if use_sie else 0.0
    return {
        "schema_version": SCHEMA_VERSION,
        "incident_id": iid,
        "run_id": run_id,
        "producer": PRODUCER_ON if use_sie else PRODUCER_OFF,
        "created_at": utc_now_iso(),
        "sie": "on" if use_sie else "off",
        "facts": rec.facts,
        "extra": {
            "cause_scores": scores,
            "cause_model": model.source,
            "decide": dec,
            "templates": tpl_rows[:20],
            "runbook_hits": hits,
            "similar_incidents": similar,
            "groups": groups,
            "sie_classify": sie_classify,
            "entity_source": entity_source,
            "sie_cost_usd_est": spent,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "notes": notes,
        },
    }

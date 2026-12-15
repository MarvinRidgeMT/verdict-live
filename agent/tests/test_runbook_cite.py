"""Runbook citations on the verdict, approval summary/page and postmortem (offline)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from agent import runbook_cite as rc
from agent.config import REPO_ROOT
from agent.pipeline import contract_errors
from agent.types import Proposal
from evidence import search, sie

OOM_QUERY = "cartservice OOMKilled exit 137 memory limit working set restarts"
TARGET = {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}
MEM_DIFF = (
    "--- a/platform/manifests/boutique/cartservice.yaml\n"
    "+++ b/platform/manifests/boutique/cartservice.yaml\n"
    "@@ -10,3 +10,3 @@\n"
    "         limits:\n"
    "-          memory: 24Mi\n"
    "+          memory: 256Mi\n"
)
CPU_DIFF = MEM_DIFF.replace("memory: 24Mi", "cpu: 10m").replace("memory: 256Mi", "cpu: 500m")


def _proposal(cause: str = "memory_limit_too_low", diff: str = MEM_DIFF, **kw) -> Proposal:
    return Proposal(
        diff=diff,
        rationale="raise the limit",
        evidence_ids=("ev-000000000001",),
        cause_label=cause,
        target=kw.pop("target", TARGET),
        verify_contract="oom",
        **kw,
    )


@pytest.fixture
def fake_sie(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """SIE on, mocked: bag-of-words dense vectors, a reranker that favours OOM text."""
    calls: list[str] = []
    vocab = ["oomkilled", "memory", "cpu", "image", "probe", "selector", "env", "throttl"]

    def encode(job, texts, output_types=None, is_query=False):
        calls.append(f"encode:{job}")
        return [
            {
                "dense": [float(t.lower().count(w)) + 0.01 for w in vocab],
                "sparse": {"indices": [0], "values": [1.0]},
            }
            for t in texts
        ]

    def score(job, query, texts):
        calls.append(f"score:{job}")
        return [
            {"index": i, "score": 0.9 if "OOMKilled" in t else 0.1 / (i + 1)}
            for i, t in enumerate(texts)
        ]

    monkeypatch.setattr(sie, "encode", encode)
    monkeypatch.setattr(sie, "score", score)
    return calls


def test_sie_on_cites_reranked_runbook(fake_sie: list[str]) -> None:
    hits = search.search(OOM_QUERY, k=3, use_sie=True)
    assert "score:rerank" in fake_sie
    rb = rc.cite(_proposal(), hits)
    assert rb is not None
    assert rb["id"] == "memory_limit_too_low"
    assert rb["path"] == "runbooks/memory_limit_too_low.md"
    assert rb["title"].startswith("Container OOMKilled")
    assert rb["section"] == "Fix" and "resources.limits.memory" in rb["fix_text"]
    assert rb["method"] == "hybrid+rerank"
    assert rb["model"] == "Qwen/Qwen3-Reranker-0.6B"
    assert rb["rank"] == 1 and rb["score"] == pytest.approx(0.9)
    assert rb["follows_top_runbook"] is True and rb["fix_matches_runbook"] is True
    assert rb["flags"] == []


def test_sie_off_falls_back_to_bm25(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a, **k):
        raise AssertionError("SIE must not be called when it is off")

    monkeypatch.setattr(sie, "encode", boom)
    monkeypatch.setattr(sie, "score", boom)
    hits = search.search(OOM_QUERY, k=3, use_sie=False)
    rb = rc.cite(_proposal(), hits)
    assert rb is not None
    assert rb["method"] == "bm25" and rb["model"] == "bm25"
    assert rb["id"] == "memory_limit_too_low" and rb["rank"] == 1
    assert isinstance(rb["score"], float) and rb["score"] > 0
    assert rb["flags"] == []


def test_disagreement_is_flagged_not_enforced() -> None:
    hits = search.search(OOM_QUERY, k=3, use_sie=False)
    assert hits[0]["cause"] == "memory_limit_too_low"
    p = _proposal(cause="cpu_limit_too_low", diff=CPU_DIFF)
    rb = rc.cite(p, hits)
    assert rb is not None
    assert rb["id"] == "cpu_limit_too_low"  # cites the fix's own runbook
    assert rb["follows_top_runbook"] is False
    assert rb["top_runbook"]["id"] == "memory_limit_too_low"
    assert rc.FLAG_NOT_TOP in rb["flags"]
    assert rb["fix_matches_runbook"] is True  # it does follow the cpu runbook's documented fix
    text = "\n".join(rc.summary_lines(rb))
    assert "FLAG: fix does not follow the top runbook" in text
    # the citation is advisory: the proposal is untouched
    assert p.cause_label == "cpu_limit_too_low" and p.diff == CPU_DIFF


def test_fix_differs_from_documented_fix() -> None:
    hits = search.search(OOM_QUERY, k=3, use_sie=False)
    rb = rc.cite(_proposal(diff=CPU_DIFF), hits)  # memory cause, but the diff changes cpu
    assert rb is not None and rb["fix_matches_runbook"] is False
    assert rc.FLAG_NOT_DOCUMENTED in rb["flags"]


def test_restore_runbooks_accept_revert_and_no_hits() -> None:
    p = _proposal(cause="bad_image_tag", diff="", action="revert", revert_sha="abc1234")
    rb = rc.cite(p, [])
    assert rb is not None
    assert rb["method"] == "none" and rb["rank"] is None and rb["follows_top_runbook"] is None
    assert rb["fix_matches_runbook"] is True and rb["flags"] == []


def test_no_citation_without_proposal_or_runbook() -> None:
    assert rc.cite(None, []) is None
    assert rc.cite(_proposal(cause="drift"), []) is None
    hits = search.search(OOM_QUERY, k=3, use_sie=False)
    rb = rc.cite(_proposal(cause="drift"), hits)
    assert rb is not None and rb["id"] == "memory_limit_too_low"
    assert rc.FLAG_NO_RUNBOOK in rb["flags"] and rc.FLAG_NOT_TOP in rb["flags"]


def _example_verdict() -> dict:
    return json.loads((REPO_ROOT / "contracts/examples/verdict.example.json").read_text())


def test_schema_accepts_runbook_field() -> None:
    hits = search.search(OOM_QUERY, k=3, use_sie=False)
    v = _example_verdict()
    assert contract_errors("verdict", v) == []
    for p in (_proposal(), _proposal(cause="cpu_limit_too_low", diff=CPU_DIFF)):
        v["runbook"] = rc.cite(p, hits)
        assert contract_errors("verdict", v) == []
    v["runbook"] = rc.cite(_proposal(cause="bad_image_tag", diff="", action="revert"), [])
    assert contract_errors("verdict", v) == []


def test_schema_rejects_bad_runbook_field() -> None:
    hits = search.search(OOM_QUERY, k=3, use_sie=False)
    good = rc.cite(_proposal(), hits)
    for mutate in (
        lambda r: r.pop("flags"),
        lambda r: r.update(path="/etc/passwd"),
        lambda r: r.update(rank=0),
        lambda r: r.update(extra=1),
    ):
        v, rb = _example_verdict(), copy.deepcopy(good)
        mutate(rb)
        v["runbook"] = rb
        assert contract_errors("verdict", v), mutate


def test_approval_summary_and_page_show_runbook(tmp_path: Path) -> None:
    from agent.gate import approval, approve_server, write_approval_context

    hits = search.search(OOM_QUERY, k=3, use_sie=False)
    rb = rc.cite(_proposal(cause="cpu_limit_too_low", diff=CPU_DIFF), hits)
    write_approval_context(tmp_path, tmp_path / "incident.json", "1", (), 0.9, runbook=rb)
    ctx = json.loads((tmp_path / "approval_context.json").read_text())
    assert approval.runbook_context(tmp_path) == ctx["runbook"] == rb
    page = approve_server._runbook(ctx)
    assert "runbooks/cpu_limit_too_low.md" in page and 'role="alert"' in page
    assert "Fix does not follow the top runbook" in page
    assert "No team runbook" in approve_server._runbook({})
    lines = rc.summary_lines(rb)
    assert lines[0].startswith("Runbook: runbooks/cpu_limit_too_low.md")
    assert rc.summary_lines(None) == ["Runbook: none cited"]


def test_postmortem_runbook_fact() -> None:
    from types import SimpleNamespace

    from postmortem.sections import runbook_fact

    hits = search.search(OOM_QUERY, k=3, use_sie=False)
    v = {"runbook": rc.cite(_proposal(cause="cpu_limit_too_low", diff=CPU_DIFF), hits)}
    ctx = SimpleNamespace(verdict=v, doc_ev=lambda name: "ev-00000000000a")
    facts = runbook_fact(ctx)  # type: ignore[arg-type]
    assert facts[0].text.startswith("Runbook: `runbooks/cpu_limit_too_low.md`")
    assert facts[0].evidence_ids == ("ev-00000000000a",)
    assert any("does not follow the top runbook" in f.text for f in facts[1:])
    assert runbook_fact(SimpleNamespace(verdict={}, doc_ev=lambda n: None)) == []  # type: ignore[arg-type]

"""End-to-end over fakes: manifest -> units -> claims -> checks -> human_evidence.json."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from evidence.human.attach import attach
from evidence.human.pipeline import PipelineError, run
from evidence.human.sie import FLORENCE_CAPTION, FLORENCE_VQA, GLINER, OCR, WHISPER, SieGateway

INC = "inc-0123456789ab"
SCHEMA = Path(__file__).resolve().parents[3] / "contracts" / "human_evidence.schema.json"
NOW = datetime(2026, 12, 1, 19, 30, tzinfo=UTC)


class _Prom:
    def __init__(self):
        self.queries = []

    def range(self, promql, start, end, step_s):
        self.queries.append(promql)
        ts = start.timestamp()
        if 'service_name="paymentservice"' in promql:
            erroring = "STATUS_CODE_ERROR" in promql
            return [{"metric": {}, "values": [[ts, "0" if erroring else "2"]]}]
        return []


class _Kube:
    def get(self, kind, namespace):
        return []


def _thread(tmp_path: Path) -> Path:
    path = tmp_path / "src" / "thread.jsonl"
    path.parent.mkdir(parents=True)
    lines = [
        {
            "ts": "2026-12-01T19:10:00Z",
            "author": "sid",
            "channel": "#oncall",
            "text": "payment is down??",
        },
        {"ts": "2026-12-01T19:12:00Z", "author": "anish", "channel": "#oncall", "text": "looking"},
        {
            "ts": "2026-12-01T19:14:00Z",
            "author": "abhinav",
            "channel": "#oncall",
            "text": "checkout 2 baje se fail ho raha hai",
        },
    ]
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
    return path


def _incident(runs: Path) -> None:
    folder = runs / INC
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "incident.json").write_text(
        json.dumps(
            {
                "incident_id": INC,
                "window": {"start": "2026-12-01T19:00:00Z", "end": "2026-12-01T19:25:00Z"},
                "alerts": [
                    {
                        "name": "PodCrashLooping",
                        "starts_at": "2026-12-01T19:08:00Z",
                        "labels": {"service": "checkoutservice", "severity": "critical"},
                    }
                ],
                "recent_commits": [],
            }
        )
    )


def _respond(model, item, kw):
    if model == GLINER:
        text = item["text"]
        if "payment is down" in text:
            return {
                "entities": [
                    {
                        "text": "payment is down",
                        "label": "symptom",
                        "score": 0.8,
                        "start": 0,
                        "end": 15,
                    }
                ]
            }
        return {"entities": []}
    if model == WHISPER:
        return {
            "data": {
                "text": "payment is down",
                "duration_ms": 3000,
                "segments": [{"start": 0.0, "end": 3.0, "text": "payment is down"}],
            }
        }
    if model in (FLORENCE_VQA, FLORENCE_CAPTION, OCR):
        return {"entities": [{"text": "", "label": "answer"}]}
    raise AssertionError(model)


def _gw(tmp_path, sie):
    return SieGateway(
        serverless=sie,
        local=sie,
        cache_dir=tmp_path / "cache",
        runlog=tmp_path / "runs" / INC / "runlog.jsonl",
        run_id="run-0123456789ab",
        incident_id=INC,
    )


def _setup(tmp_path):
    runs = tmp_path / "runs"
    attach(INC, _thread(tmp_path), runs_dir=runs, tz="Asia/Kolkata")
    audio = tmp_path / "src" / "note.m4a"
    audio.write_bytes(b"audio")
    attach(INC, audio, runs_dir=runs, recorded_at="2026-12-01T19:16:00Z", author="sid")
    shot = tmp_path / "src" / "graph.png"
    shot.write_bytes(b"png")
    attach(INC, shot, runs_dir=runs, recorded_at="2026-12-01T19:17:00Z")
    _incident(runs)
    return runs


def _validate(doc):
    schema = json.loads(SCHEMA.read_text())
    errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(doc))
    assert not errors, [e.message for e in errors]


def test_sie_off_text_only_zero_sie_calls(tmp_path, fake_sie, monkeypatch) -> None:
    monkeypatch.setenv("VERDICT_SIE", "off")
    runs = _setup(tmp_path)
    sie = fake_sie(_respond)
    out = run(INC, runs_dir=runs, gateway=_gw(tmp_path, sie), prom=_Prom(), kube=_Kube(), now=NOW)
    assert sie.calls == []
    assert out["sie"] == "off"
    assert {c["extractor"] for c in out["claims"]} == {"rules"}
    assert {c["source"]["file"] for c in out["claims"]} == {"thread.jsonl"}
    used = {i["name"]: i["used"] for i in out["inputs"]}
    assert used == {"thread.jsonl": True, "note.m4a": False, "graph.png": False}
    assert any("VERDICT_SIE=off" in w for w in out["warnings"])
    _validate(out)


def test_sie_on_reads_all_inputs(tmp_path, fake_sie, monkeypatch) -> None:
    monkeypatch.delenv("VERDICT_SIE", raising=False)
    runs = _setup(tmp_path)
    sie = fake_sie(_respond)
    out = run(INC, runs_dir=runs, gateway=_gw(tmp_path, sie), prom=_Prom(), kube=_Kube(), now=NOW)
    assert out["sie"] == "on"
    files = {c["source"]["file"] for c in out["claims"]}
    assert {"thread.jsonl", "note.m4a"} <= files
    assert (runs / INC / "human_derived" / "transcript_note.json").exists()
    assert (runs / INC / "human_derived" / "screenshot_1.json").exists()
    assert {"sie.transcribe", "sie.extract", "human.check"} <= set(out["costs"])
    _validate(out)


def test_output_validates_against_schema(tmp_path, fake_sie, monkeypatch) -> None:
    monkeypatch.setenv("VERDICT_SIE", "off")
    runs = _setup(tmp_path)
    run(
        INC,
        runs_dir=runs,
        gateway=_gw(tmp_path, fake_sie(_respond)),
        prom=_Prom(),
        kube=_Kube(),
        now=NOW,
    )
    _validate(json.loads((runs / INC / "human_evidence.json").read_text()))


def test_timeline_merges_alerts_in_time_order(tmp_path, fake_sie, monkeypatch) -> None:
    monkeypatch.setenv("VERDICT_SIE", "off")
    runs = _setup(tmp_path)
    out = run(
        INC,
        runs_dir=runs,
        gateway=_gw(tmp_path, fake_sie(_respond)),
        prom=_Prom(),
        kube=_Kube(),
        now=NOW,
    )
    stamps = [e["ts"] for e in out["timeline"]]
    assert stamps == sorted(stamps)
    sources = [e["source"] for e in out["timeline"]]
    assert sources[0] == "alert"  # 19:08 alert before the 19:10 message
    assert "human" in sources
    human = next(e for e in out["timeline"] if e["source"] == "human")
    assert human["text"].startswith("sid: payment is down")
    assert human["result"] in ("confirmed", "contradicted", "unverifiable")


def test_every_claim_cites_source_file_and_position(tmp_path, fake_sie, monkeypatch) -> None:
    monkeypatch.delenv("VERDICT_SIE", raising=False)
    runs = _setup(tmp_path)
    out = run(
        INC,
        runs_dir=runs,
        gateway=_gw(tmp_path, fake_sie(_respond)),
        prom=_Prom(),
        kube=_Kube(),
        now=NOW,
    )
    assert out["claims"]
    check_ids = {c["claim_id"] for c in out["checks"]}
    for claim in out["claims"]:
        loc = claim["source"]["offset_or_segment"]
        assert claim["source"]["file"]
        assert loc["char_end"] > loc["char_start"]
        assert {"line", "segment", "field"} & set(loc)
        assert claim["claim_id"] in check_ids


def test_hinglish_line_resolves_with_speaker_tz(tmp_path, fake_sie, monkeypatch) -> None:
    monkeypatch.setenv("VERDICT_SIE", "off")
    runs = _setup(tmp_path)
    out = run(
        INC,
        runs_dir=runs,
        gateway=_gw(tmp_path, fake_sie(_respond)),
        prom=_Prom(),
        kube=_Kube(),
        now=NOW,
    )
    hinglish = next(c for c in out["claims"] if "baje" in c["quote"])
    # 2 baje (14:00 IST) said at 00:44 IST Dec 2 -> 08:30Z Dec 1
    assert hinglish["time_start"] == "2026-12-01T08:30:00Z"
    assert hinglish["service"] == "checkoutservice"


def test_bad_thread_line_is_a_warning_not_a_crash(tmp_path, fake_sie, monkeypatch) -> None:
    monkeypatch.setenv("VERDICT_SIE", "off")
    runs = _setup(tmp_path)
    out = run(
        INC,
        runs_dir=runs,
        gateway=_gw(tmp_path, fake_sie(_respond)),
        prom=_Prom(),
        kube=_Kube(),
        now=NOW,
    )
    assert any("line 4" in w for w in out["warnings"])


def test_missing_human_dir_raises_clear_error(tmp_path) -> None:
    with pytest.raises(PipelineError, match="attach"):
        run(INC, runs_dir=tmp_path / "runs", prom=_Prom(), kube=_Kube(), now=NOW)


def test_rerun_overwrites_atomically_and_new_run_id(tmp_path, fake_sie, monkeypatch) -> None:
    monkeypatch.setenv("VERDICT_SIE", "off")
    runs = _setup(tmp_path)
    a = run(
        INC,
        runs_dir=runs,
        gateway=_gw(tmp_path, fake_sie(_respond)),
        prom=_Prom(),
        kube=_Kube(),
        now=NOW,
    )
    b = run(
        INC,
        runs_dir=runs,
        gateway=_gw(tmp_path, fake_sie(_respond)),
        prom=_Prom(),
        kube=_Kube(),
        now=NOW,
    )
    assert a["run_id"] != b["run_id"]
    assert [c["claim_id"] for c in a["claims"]] == [c["claim_id"] for c in b["claims"]]
    assert not list((runs / INC).glob("*.tmp"))

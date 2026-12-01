"""python -m evidence.human attach|run."""

from evidence.human.__main__ import main

INC = "inc-0123456789ab"


def test_attach_then_run_sie_off(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("VERDICT_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("VERDICT_SIE", "off")
    thread = tmp_path / "thread.jsonl"
    thread.write_text(
        '{"ts": "2026-12-01T19:10:00Z", "author": "sid", "text": "the CDN is slow"}\n'
    )
    assert main(["attach", INC, str(thread), "--tz", "UTC"]) == 0
    assert main(["run", INC]) == 0
    out = capsys.readouterr().out
    assert "1 claims (0 confirmed, 0 contradicted, 1 unverifiable); sie=off" in out
    assert (tmp_path / "runs" / INC / "human_evidence.json").exists()


def test_bad_incident_id_exits_2(tmp_path, capsys) -> None:
    f = tmp_path / "a.png"
    f.write_bytes(b"x")
    assert main(["attach", "inc-bad", str(f)]) == 2
    assert "invalid incident id" in capsys.readouterr().err

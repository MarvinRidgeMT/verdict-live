import json
from pathlib import Path

import pytest

from verdict_common import audit
from verdict_common.audit import audit as run_audit
from verdict_common.audit import seal_runlog, verify_chain, verify_document
from verdict_common.audit_testkit import LINES_PER_RUN, make_run, verify_doc
from verdict_common.runlog import line_hash
from verdict_common.signing import write_signed_json


def _rows(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


def _write(path: Path, rows: list[str]) -> None:
    path.write_text("".join(rows), encoding="utf-8")


def test_clean_chain(runs: Path) -> None:
    assert verify_chain(make_run(runs, "run-a")) is None


def test_edit_detected_at_exact_line(runs: Path) -> None:
    log = make_run(runs, "run-a")
    rows = _rows(log)
    line = json.loads(rows[2])
    line["ok"] = False
    rows[2] = json.dumps(line) + "\n"
    _write(log, rows)
    finding = verify_chain(log)
    assert finding.line == 3
    assert "edited" in finding.reason


def test_edit_with_rehash_of_that_line_detected_on_next_line(runs: Path) -> None:
    log = make_run(runs, "run-a")
    rows = _rows(log)
    line = json.loads(rows[2])
    line["ok"] = False
    line["hash"] = line_hash(line)
    rows[2] = json.dumps(line) + "\n"
    _write(log, rows)
    assert verify_chain(log).line == 4


def test_delete_detected(runs: Path) -> None:
    log = make_run(runs, "run-a")
    rows = _rows(log)
    del rows[3]
    _write(log, rows)
    finding = verify_chain(log)
    assert finding.line == 4
    assert "deleted, inserted or reordered" in finding.reason


def test_delete_first_line_detected(runs: Path) -> None:
    log = make_run(runs, "run-a")
    _write(log, _rows(log)[1:])
    finding = verify_chain(log)
    assert finding.line == 1
    assert "GENESIS" in finding.reason


def test_reorder_detected(runs: Path) -> None:
    log = make_run(runs, "run-a")
    rows = _rows(log)
    rows[1], rows[2] = rows[2], rows[1]
    _write(log, rows)
    assert verify_chain(log).line == 2


def test_insert_detected(runs: Path) -> None:
    log = make_run(runs, "run-a")
    rows = _rows(log)
    rows.insert(4, rows[1])
    _write(log, rows)
    assert verify_chain(log).line == 5


@pytest.mark.parametrize(
    ("row", "reason"),
    [("not json\n", "not valid JSON"), ("[1]\n", "not a JSON object"), ("\n", "empty")],
)
def test_garbage_line_detected(runs: Path, row: str, reason: str) -> None:
    log = make_run(runs, "run-a")
    rows = _rows(log)
    rows[2] = row
    _write(log, rows)
    finding = verify_chain(log)
    assert (finding.line, reason in finding.reason) == (3, True)


def test_missing_hash_detected(runs: Path) -> None:
    log = make_run(runs, "run-a")
    rows = _rows(log)
    line = json.loads(rows[0])
    del line["hash"]
    rows[0] = json.dumps(line) + "\n"
    _write(log, rows)
    assert verify_chain(log).line == 1


def test_torn_last_line_detected(runs: Path) -> None:
    log = make_run(runs, "run-a")
    log.write_text(log.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    finding = verify_chain(log)
    assert finding.line == LINES_PER_RUN
    assert "newline" in finding.reason


def test_seal_and_truncated_tail_caught_by_seal(runs: Path) -> None:
    log = make_run(runs, "run-a")
    entry = seal_runlog(log)
    assert entry["run"] == "run-a/runlog.jsonl"
    assert entry["lines"] == LINES_PER_RUN
    assert run_audit().ok
    _write(log, _rows(log)[:-2])
    assert verify_chain(log) is None  # the chain alone can't see a cut tail
    report = run_audit()
    assert not report.ok
    assert "sealed with 6 lines" in str(report.findings[0])


def test_rehashed_rewrite_caught_by_seal(runs: Path) -> None:
    log = make_run(runs, "run-a")
    seal_runlog(log)
    rows = [json.loads(r) for r in _rows(log)]
    rows[1]["ok"] = False
    prev = "GENESIS"
    for row in rows:
        row["prev_hash"] = prev
        row["hash"] = prev = line_hash(row)
    _write(log, [json.dumps(r) + "\n" for r in rows])
    assert verify_chain(log) is None
    finding = run_audit().findings[0]
    assert finding.line == LINES_PER_RUN
    assert "sealed final hash" in finding.reason


def test_lines_after_seal_are_a_note(runs: Path) -> None:
    log = make_run(runs, "run-a")
    seal_runlog(log)
    make_run(runs, "run-a", lines=2)  # appends to the same log
    report = run_audit()
    assert report.ok
    assert any("2 lines after the last seal" in n for n in report.notes)


def test_reseal_latest_wins(runs: Path) -> None:
    log = make_run(runs, "run-a")
    seal_runlog(log)
    make_run(runs, "run-a", lines=1)
    seal_runlog(log)
    report = run_audit()
    assert report.ok and not report.notes


def test_unsealed_is_a_note(runs: Path) -> None:
    make_run(runs, "run-a")
    report = run_audit()
    assert report.ok
    assert any("not sealed" in n for n in report.notes)


def test_sealed_log_deleted_detected(runs: Path) -> None:
    log = make_run(runs, "run-a")
    seal_runlog(log)
    log.unlink()
    assert "missing" in run_audit().findings[0].reason


def test_index_entry_forgery_detected(runs: Path) -> None:
    log = make_run(runs, "run-a")
    seal_runlog(log)
    index = runs / "chain_index.jsonl"
    entry = json.loads(index.read_text(encoding="utf-8"))
    entry["lines"] = 3
    index.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    finding = run_audit().findings[0]
    assert finding.path.endswith("chain_index.jsonl")
    assert finding.line == 1


def test_seal_outside_runs_dir_refused(runs: Path, tmp_path: Path) -> None:
    log = make_run(tmp_path / "elsewhere", "run-x")
    with pytest.raises(ValueError, match="not under"):
        seal_runlog(log)


def test_document_checks(runs: Path) -> None:
    make_run(runs, "run-a")
    good = runs / "run-a" / "verify.json"
    assert verify_document(good) is None
    (runs / "run-a" / "undo.json").write_text(json.dumps(verify_doc()), encoding="utf-8")
    assert "unsigned" in verify_document(runs / "run-a" / "undo.json").reason
    doc = json.loads(good.read_text(encoding="utf-8"))
    doc["pass"] = False
    good.write_text(json.dumps(doc), encoding="utf-8")
    assert "bad signature" in verify_document(good).reason
    good.write_text("{", encoding="utf-8")
    assert "not valid JSON" in verify_document(good).reason


def test_all_document_names_checked(runs: Path) -> None:
    make_run(runs, "run-a")
    for name in ("undo.json", "apply.json", "resync.json", "fixtest.json"):
        write_signed_json(runs / "run-a" / name, verify_doc(), doc_type=name.split(".")[0])
    (runs / "run-a" / "snapshot.json").write_text("{}", encoding="utf-8")  # not signed by design
    report = run_audit()
    assert report.ok
    assert report.checked_docs == 5


def test_run_filter(runs: Path) -> None:
    make_run(runs, "run-a")
    bad = make_run(runs, "run-b")
    _write(bad, _rows(bad)[1:])
    assert run_audit(run="run-a").ok
    assert not run_audit(run="run-b").ok
    with pytest.raises(ValueError, match="no run"):
        run_audit(run="run-missing")
    with pytest.raises(ValueError, match="run name"):
        run_audit(run="../etc")


def test_findings_cover_every_bad_file(runs: Path) -> None:
    for name in ("run-a", "run-b"):
        log = make_run(runs, name)
        _write(log, _rows(log)[1:])
    assert len(run_audit().findings) == 2


def test_empty_runs_dir(runs: Path) -> None:
    report = run_audit()
    assert report.ok and report.checked_logs == 0


def test_cli_ok_and_fail(runs: Path, capsys: pytest.CaptureFixture[str]) -> None:
    log = make_run(runs, "run-a")
    assert audit.main(["seal", str(log)]) == 0
    assert audit.main(["verify"]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("OK: 1 run logs")
    rows = _rows(log)
    del rows[2]
    _write(log, rows)
    assert audit.main(["verify", "--run", "run-a"]) == 1
    out = capsys.readouterr().out
    assert "FAIL runs/run-a/runlog.jsonl:3:" in out


def test_cli_missing_key_is_an_error(
    runs: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    make_run(runs, "run-a")
    monkeypatch.setenv("VERDICT_VERIFY_KEY", str(tmp_path / "absent.key"))
    assert audit.main(["verify"]) == 2
    assert "make keys" in capsys.readouterr().err


def _index_head(runs: Path) -> str:
    rows = (runs / "chain_index.jsonl").read_text(encoding="utf-8").splitlines()
    return json.loads(rows[-1])["hash"]


def test_report_gives_the_index_head(runs: Path) -> None:
    seal_runlog(make_run(runs, "run-a"))
    assert run_audit().index_head == _index_head(runs)


def test_published_head_catches_deleted_index(runs: Path) -> None:
    log = make_run(runs, "run-a")
    seal_runlog(log)
    head = _index_head(runs)
    (runs / "chain_index.jsonl").unlink()
    _write(log, _rows(log)[:-2])
    assert run_audit().ok  # without the anchor this is undetectable (documented)
    report = run_audit(expect_index_head=head)
    assert not report.ok
    assert "published index head" in report.findings[0].reason


def test_published_head_catches_rolled_back_index(runs: Path) -> None:
    log = make_run(runs, "run-a")
    seal_runlog(log)
    old = (runs / "chain_index.jsonl").read_text(encoding="utf-8")
    make_run(runs, "run-a", lines=2)
    seal_runlog(log)
    head = _index_head(runs)
    (runs / "chain_index.jsonl").write_text(old, encoding="utf-8")  # drop the newest seal
    _write(log, _rows(log)[:LINES_PER_RUN])
    assert not run_audit(expect_index_head=head).ok


def test_published_head_still_ok_after_more_seals(runs: Path) -> None:
    seal_runlog(make_run(runs, "run-a"))
    head = _index_head(runs)
    seal_runlog(make_run(runs, "run-b"))
    assert run_audit(expect_index_head=head).ok


def test_seal_entry_without_kind_rejected(runs: Path) -> None:
    from verdict_common.audit import _index_hash
    from verdict_common.signing import sign

    log = make_run(runs, "run-a")
    seal_runlog(log)
    index = runs / "chain_index.jsonl"
    entry = json.loads(index.read_text(encoding="utf-8"))
    entry.pop("kind")
    entry.pop("signature")
    entry["hash"] = _index_hash(entry)
    index.write_text(json.dumps(sign(entry)) + "\n", encoding="utf-8")  # validly signed
    assert "signature" in run_audit().findings[0].reason


def test_cli_prints_index_head_and_checks_it(runs: Path, capsys: pytest.CaptureFixture) -> None:
    seal_runlog(make_run(runs, "run-a"))
    head = _index_head(runs)
    assert audit.main(["verify"]) == 0
    assert f"index head: {head}" in capsys.readouterr().out
    assert audit.main(["verify", "--expect-index-head", "f" * 64]) == 1


# --- Codex review round 1 -------------------------------------------------------------


def test_require_sealed_fails_an_unsealed_log(runs: Path) -> None:
    make_run(runs, "run-a")
    assert run_audit().ok
    report = run_audit(require_sealed=True)
    assert not report.ok
    assert "not sealed" in report.findings[0].reason


def test_require_sealed_catches_a_deleted_index(runs: Path) -> None:
    log = make_run(runs, "run-a")
    seal_runlog(log)
    (runs / "chain_index.jsonl").unlink()
    _write(log, _rows(log)[:-2])
    assert not run_audit(require_sealed=True).ok


def test_require_sealed_ok_when_everything_is_sealed(runs: Path) -> None:
    seal_runlog(make_run(runs, "run-a"))
    assert run_audit(require_sealed=True).ok


@pytest.mark.parametrize("doc_type", ["apply", "undo", None])
def test_document_type_must_match_its_file_name(runs: Path, doc_type: str | None) -> None:
    """A validly signed apply.json copied over verify.json is not a verify result."""
    make_run(runs, "run-a")
    write_signed_json(runs / "run-a" / "verify.json", verify_doc(), doc_type=doc_type)
    finding = run_audit().findings[0]
    assert finding.path.endswith("verify.json")
    assert "doc_type" in finding.reason


def test_explicit_run_with_missing_runs_dir_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no run"):
        run_audit(runs=tmp_path / "absent", run="run-a")


def test_unreadable_log_is_a_finding_not_a_crash(runs: Path) -> None:
    log = make_run(runs, "run-a")
    log.chmod(0)
    try:
        finding = run_audit().findings[0]
    finally:
        log.chmod(0o644)
    assert "unreadable" in finding.reason


def test_cli_require_sealed(runs: Path) -> None:
    make_run(runs, "run-a")
    assert audit.main(["verify"]) == 0
    assert audit.main(["verify", "--require-sealed"]) == 1

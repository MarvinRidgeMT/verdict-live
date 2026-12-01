from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from verdict_eval.history import cli
from verdict_eval.history.config import TRACE_CAP
from verdict_eval.history.models import Evidence, LogRef
from verdict_eval.history.package import list_archive, package_history
from verdict_eval.history.report import build_summary, sha256_of, write_reports
from verdict_eval.history.store import HistoryStore, log_filename, read_jsonl


class TestLogFilename:
    def test_current_and_previous(self) -> None:
        assert log_filename(LogRef("cart-1", "server")) == "cart-1__server.log"
        assert log_filename(LogRef("cart-1", "server", True)) == "cart-1__server__previous.log"

    def test_unsafe_characters_replaced(self) -> None:
        assert log_filename(LogRef("../etc/passwd", "a b")) == ".._etc_passwd__a_b.log"

    @pytest.mark.parametrize("pod", ["", ".", ".."])
    def test_rejects_unusable_names(self, pod: str) -> None:
        with pytest.raises(ValueError):
            log_filename(LogRef(pod, "c"))


def _evidence(n_traces: int = 2) -> Evidence:
    return Evidence(
        logs={LogRef("p", "c"): "line\n", LogRef("p", "c", True): "old\n"},
        traces=tuple({"trace_id": str(i)} for i in range(n_traces)),
        metrics={"error_rate": []},
    )


def test_write_sample_layout_and_trace_cap(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path)
    path = store.write_sample(
        "s1", {"incident_id": "i"}, _evidence(TRACE_CAP + 5), {"window_start_s": 0}
    )
    assert sorted(p.name for p in (path / "logs").iterdir()) == ["p__c.log", "p__c__previous.log"]
    traces = json.loads((path / "traces.json").read_text())
    assert len(traces["traces"]) == TRACE_CAP and traces["truncated"] == 5
    assert not (tmp_path / "s1.tmp").exists()
    with pytest.raises(FileExistsError):
        store.write_sample("s1", {}, _evidence(), {})


def test_jsonl_survives_a_torn_line(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path)
    tmp_path.mkdir(exist_ok=True)
    store.append_progress({"sample_id": "a", "status": "ok"})
    with store.progress_path.open("a") as fh:
        fh.write('{"sample_id": "b", "sta')  # crash mid-write
    store.append_progress({"sample_id": "c", "status": "ok"})
    assert [r["sample_id"] for r in read_jsonl(store.progress_path)] == ["a", "c"]


def _run_sim(tmp_path: Path) -> HistoryStore:
    out = tmp_path / "h"
    assert (
        cli.main(
            ["run", "--simulate", "--yes", "--seed", "3", "--budget-h", "1", "--out", str(out)]
        )
        == 0
    )
    return HistoryStore(out)


def test_cli_end_to_end_writes_reports(tmp_path: Path) -> None:
    store = _run_sim(tmp_path)
    summary = json.loads((store.root / "summary.json").read_text())
    assert summary["ok"] == summary["planned"] and summary["failed"] == 0
    assert summary["validation"]["passed"] is True
    readme = (store.root / "README.md").read_text()
    assert sha256_of(store.labels_path) in readme
    assert "| oom |" in readme and "import json" in readme
    assert (store.root / "summary.md").read_text().startswith("# Training history summary")


def test_cli_refuses_to_overwrite_and_resume_finishes(tmp_path: Path) -> None:
    store = _run_sim(tmp_path)
    assert cli.main(["run", "--simulate", "--yes", "--out", str(store.root)]) == 2
    assert cli.main(["run", "--simulate", "--resume", "--out", str(store.root)]) == 0
    assert build_summary(store)["attempts"] == store.read_plan().total  # nothing rerun


def test_cli_resume_without_plan(tmp_path: Path) -> None:
    assert cli.main(["run", "--simulate", "--resume", "--out", str(tmp_path / "none")]) == 2


def test_simulate_refuses_real_history_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["run", "--simulate", "--yes", "--out", "data/history"]) == 2


def test_unwired_platform_gives_clear_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["plan"]) == 2
    assert "P2" in capsys.readouterr().err


def test_summary_reports_failures(tmp_path: Path) -> None:
    store = _run_sim(tmp_path)
    store.append_progress(
        {
            "sample_id": "hist-0123456789ab",
            "status": "failed",
            "reason": "reset failed 2 times",
            "started_at": 0,
            "duration_s": 1,
        }
    )
    s = write_reports(store, None, date(2026, 12, 3))
    assert {"sample_id": "hist-0123456789ab", "reason": "reset failed 2 times"} in s["failures"]
    assert s["disk_bytes"] > 0


@pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd not installed")
def test_package_archive(tmp_path: Path) -> None:
    store = _run_sim(tmp_path)
    (store.root / "partial.tmp").mkdir()
    out = package_history(store.root, tmp_path / "dist", date(2026, 12, 3))
    assert out.name == "history-2026-12-03.tar.zst"
    names = list_archive(out)
    assert "history/labels.jsonl" in names and "history/README.md" in names
    assert not any("partial.tmp" in n for n in names)
    with pytest.raises(FileExistsError):
        package_history(store.root, tmp_path / "dist", date(2026, 12, 3))

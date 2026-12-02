from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from verdict_eval.history import cli
from verdict_eval.history.config import TRACE_CAP
from verdict_eval.history.models import Evidence, LogRef, SampleSpec
from verdict_eval.history.package import list_archive, package_history
from verdict_eval.history.report import build_summary, sha256_of, write_reports
from verdict_eval.history.simulated import SimulatedPlatform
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
        "hist-0123456789ab", {"incident_id": "i"}, _evidence(TRACE_CAP + 5), {"sample_start_s": 0}
    )
    assert sorted(p.name for p in (path / "logs").iterdir()) == ["p__c.log", "p__c__previous.log"]
    traces = json.loads((path / "traces.json").read_text())
    assert len(traces["traces"]) == TRACE_CAP and traces["truncated"] == 5
    assert not (tmp_path / "hist-0123456789ab.tmp").exists()
    with pytest.raises(FileExistsError):
        store.write_sample("hist-0123456789ab", {}, _evidence(), {})


@pytest.mark.parametrize("bad", ["../escape", "/etc", "hist-0123456789ab/..", "s1", ""])
def test_store_refuses_non_opaque_ids(tmp_path: Path, bad: str) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    store = HistoryStore(tmp_path / "h")
    with pytest.raises(ValueError):
        store.discard([bad])
    with pytest.raises(ValueError):
        store.stage_sample(bad, {}, _evidence(), {})
    assert victim.exists()


def test_plan_with_a_path_as_sample_id_is_rejected() -> None:
    raw = {
        "sample_id": "../../victim",
        "kind": "healthy",
        "variant_id": None,
        "family": "healthy",
        "repeat": 0,
        "onset_delay_s": 0,
        "users_factor": 1,
    }
    with pytest.raises(ValueError, match="opaque"):
        SampleSpec.from_json(raw)


def test_staged_sample_is_not_a_finished_sample(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path)
    store.stage_sample("hist-0123456789ab", {}, _evidence(), {})
    assert store.sample_dirs() == []
    store.commit_sample("hist-0123456789ab")
    assert [p.name for p in store.sample_dirs()] == ["hist-0123456789ab"]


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


@pytest.mark.parametrize("out", ["data/history", "data/history/sub", "data"])
def test_simulate_refuses_real_history_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, out: str
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["run", "--simulate", "--yes", "--out", out]) == 2


@pytest.mark.parametrize("budget", ["0", "-1", "nan", "inf", "abc"])
def test_bad_budget_is_a_usage_error(budget: str) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["plan", "--simulate", "--budget-h", budget])
    assert exc.value.code == 2


class _InterruptAfter(SimulatedPlatform):
    """Raises KeyboardInterrupt on the n-th inject, like Ctrl-C in the middle of a sample."""

    def __init__(self, n: int) -> None:
        super().__init__()
        self.remaining = n

    def inject(self, variant, onset_delay_s):  # type: ignore[no-untyped-def]
        self.remaining -= 1
        if self.remaining == 0:
            raise KeyboardInterrupt
        super().inject(variant, onset_delay_s)


def test_ctrl_c_then_resume_finishes_without_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "h"
    first = _InterruptAfter(4)
    monkeypatch.setattr(cli, "get_platform", lambda simulate: first)
    args = ["run", "--simulate", "--yes", "--seed", "3", "--budget-h", "1", "--out", str(out)]
    assert cli.main(args) == cli.EXIT_INTERRUPTED
    assert ("verify", "baseline_health") in first.calls  # cleanup ran despite Ctrl-C
    assert any(c[0] == "clear" for c in first.calls)

    monkeypatch.setattr(cli, "get_platform", lambda simulate: SimulatedPlatform())
    assert cli.main(["run", "--simulate", "--resume", "--out", str(out)]) == 0
    store = HistoryStore(out)
    ids = [r["sample_id"] for r in store.labels()]
    assert len(ids) == len(set(ids)) == store.read_plan().total
    assert not list(out.glob("*.tmp"))


def test_plan_uses_the_real_train_catalog(capsys: pytest.CaptureFixture[str]) -> None:
    # `plan` needs no cluster: it reads P2's train catalog through ClusterPlatform.
    assert cli.main(["plan"]) == 0
    assert "train variants" in capsys.readouterr().out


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


def test_package_refuses_destination_inside_history(tmp_path: Path) -> None:
    store = _run_sim(tmp_path)
    with pytest.raises(ValueError, match="inside"):
        package_history(store.root, store.root / "dist", date(2026, 12, 3))


@pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd not installed")
def test_cli_package_needs_passing_validation(tmp_path: Path) -> None:
    store = _run_sim(tmp_path)
    (store.root / "validation.json").write_text('{"passed": false}')
    dest = str(tmp_path / "dist")
    assert cli.main(["package", "--out", str(store.root), "--dest", dest]) == 2
    assert cli.main(["package", "--out", str(store.root), "--dest", dest, "--force"]) == 0


@pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd not installed")
def test_cli_package_refuses_data_changed_after_validation(tmp_path: Path) -> None:
    store = _run_sim(tmp_path)
    (store.sample_dirs()[0] / "metrics.json").write_text("{}")
    dest = str(tmp_path / "dist")
    assert cli.main(["package", "--out", str(store.root), "--dest", dest]) == 2
    assert cli.main(["validate", "--simulate", "--out", str(store.root)]) == 0
    assert cli.main(["package", "--out", str(store.root), "--dest", dest]) == 0


def test_cli_lock_timeout_exit_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from verdict_common.cluster import EXIT_LOCK_TIMEOUT, ClusterLockTimeout

    class Busy(SimulatedPlatform):
        def cluster_lock(self):  # type: ignore[no-untyped-def]
            raise ClusterLockTimeout("held by someone else")

    monkeypatch.setattr(cli, "get_platform", lambda simulate: Busy())
    args = ["run", "--simulate", "--yes", "--budget-h", "1", "--out", str(tmp_path / "h")]
    assert cli.main(args) == EXIT_LOCK_TIMEOUT


def test_pending_counts_only_planned_unattempted(tmp_path: Path) -> None:
    store = _run_sim(tmp_path)
    store.append_progress({"sample_id": "hist-0000000000ff", "status": "ok", "started_at": 0})
    assert build_summary(store)["pending"] == 0

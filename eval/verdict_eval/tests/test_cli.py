from verdict_eval.__main__ import main


def test_dry_run_prints_budget(capsys):
    assert (
        main(
            [
                "run",
                "--dry-run",
                "--systems",
                "verdict,baseline",
                "--split",
                "heldout",
                "--n",
                "3",
                "--seed",
                "1",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "dry run:" in out and "N=3" in out and "Reduction options" in out


def test_fixture_run_then_report(tmp_path, capsys):
    res, runs = tmp_path / "results", tmp_path / "runs"
    assert (
        main(
            [
                "run",
                "--fixtures",
                "--systems",
                "stub_random",
                "--split",
                "train",
                "--n",
                "2",
                "--seed",
                "4",
                "--results-dir",
                str(res),
                "--runs-dir",
                str(runs),
            ]
        )
        == 0
    )
    assert main(["report", "--results-dir", str(res)]) == 0
    assert (res / "summary.md").exists() and (res / "figures" / "right_cause.svg").exists()
    assert (
        main(
            [
                "run",
                "--fixtures",
                "--systems",
                "stub_random",
                "--split",
                "train",
                "--n",
                "2",
                "--seed",
                "4",
                "--results-dir",
                str(res),
                "--runs-dir",
                str(runs),
                "--resume",
            ]
        )
        == 0
    )
    assert "finished 0 runs" in capsys.readouterr().out


def test_run_requires_a_seed(capsys, monkeypatch):
    import verdict_eval.__main__ as cli

    real_load = cli.load_config

    def load_without_seed(path=None):
        cfg = real_load(path)
        return {**cfg, "eval": {**cfg["eval"], "run_order_seed": None}}

    monkeypatch.setattr(cli, "load_config", load_without_seed)
    assert main(["run", "--fixtures", "--systems", "stub_random"]) == 2
    assert "run_order_seed" in capsys.readouterr().err


def test_approval_policy_override_is_recorded(tmp_path):
    from verdict_eval import _compat

    res, runs = tmp_path / "results", tmp_path / "runs"
    assert (
        main(
            [
                "run",
                "--fixtures",
                "--systems",
                "stub_random",
                "--split",
                "train",
                "--n",
                "1",
                "--variants",
                "oom-cart-f1",
                "--seed",
                "4",
                "--results-dir",
                str(res),
                "--runs-dir",
                str(runs),
                "--approval-policy",
                "human",
            ]
        )
        == 0
    )
    rows = _compat.read_jsonl(res / "raw" / "runs.jsonl")
    assert [r["approval_policy"] for r in rows] == ["human"]

"""CLI parsing, dispatch and exit codes (the API underneath is stubbed)."""

from __future__ import annotations

import pytest

import verify
from verify.__main__ import EXIT_FAILED, EXIT_OK, EXIT_REFUSED, build_parser, main
from verify.fakes import INCIDENT
from verify.runner import VerifyResult


@pytest.mark.parametrize("cmd", ["run", "snapshot", "undo", "resync", "apply-and-check"])
def test_every_subcommand_has_help(cmd, capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args([cmd, "--help"])
    assert exc.value.code == 0
    assert "usage" in capsys.readouterr().out


def test_run_defaults_match_the_spec():
    args = build_parser().parse_args(["run", "--contract", "oom", "--incident", INCIDENT])
    assert (args.window, args.timeout, args.poll) == (120, 600, 10)


def _result(passed: bool) -> VerifyResult:
    return VerifyResult(INCIDENT, "oom", passed, "s", "e", (), reason=None if passed else "t")


def test_run_exit_codes(monkeypatch):
    seen = {}

    def fake(contract, incident, targets, window, timeout, **kw):
        seen.update(contract=contract, targets=targets, window=window, timeout=timeout)
        return _result(True)

    monkeypatch.setattr(verify, "run", fake)
    argv = [
        "run",
        "--contract",
        "oom",
        "--incident",
        INCIDENT,
        "--targets",
        "cartservice",
        "--window",
        "30",
        "--timeout",
        "90",
    ]
    assert main(argv) == EXIT_OK
    assert seen == {"contract": "oom", "targets": ("cartservice",), "window": 30, "timeout": 90}
    monkeypatch.setattr(verify, "run", lambda *a, **k: _result(False))
    assert main(argv) == EXIT_FAILED


def test_bad_incident_id_is_refused():
    assert (
        main(
            [
                "run",
                "--contract",
                "oom",
                "--incident",
                "oom-cart-a",
                "--window",
                "0",
                "--timeout",
                "1",
            ]
        )
        == EXIT_REFUSED
    )


def test_unknown_contract_is_refused():
    assert main(["run", "--contract", "nope", "--incident", INCIDENT]) == EXIT_REFUSED


def test_contracts_lists_every_family(capsys):
    assert main(["contracts"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "baseline_health:" in out and "two_faults:" in out and "frontend_ok" in out

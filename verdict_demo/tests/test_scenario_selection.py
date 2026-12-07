from pathlib import Path
from types import SimpleNamespace

import yaml

from verdict_demo import config
from verdict_demo.run import Demo


def _demo(only=()):
    demo = object.__new__(Demo)
    demo.opts = SimpleNamespace(only=tuple(only))
    demo.repo = Path(".")
    return demo


def test_default_scenarios_never_include_stub_variants():
    selected = _demo().selected_scenarios()
    assert selected
    assert all(s.default and s.variant != "TBD" for s in selected)
    assert "log-injection" not in {s.id for s in selected}


def test_explicit_nondefault_scenario_is_still_selectable():
    selected = _demo(("log-injection",)).selected_scenarios()
    assert [s.id for s in selected] == ["log-injection"]
    assert selected[0].default is False


def test_all_declared_default_scenarios_are_selected_in_order():
    assert [s.id for s in _demo().selected_scenarios()] == [
        s.id for s in config.SCENARIOS if s.default
    ]


def test_eval_full_uses_preregistered_repeat_count():
    eval_config = yaml.safe_load(Path("eval/verdict_eval/config.yaml").read_text())
    assert config.EVAL_N_REPEATS == eval_config["eval"]["n_repeats"]
    for command in (config.EVAL_BUDGET_CMD, config.EVAL_FULL_CMD):
        assert command[command.index("--n") + 1] == str(config.EVAL_N_REPEATS)

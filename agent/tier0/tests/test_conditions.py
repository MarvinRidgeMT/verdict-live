import pytest

from agent.tier0.conditions import ConditionError, evaluate

FACTS = {
    "container.lastState.terminated.reason": "OOMKilled",
    "container.restart_count": 3,
    "log.missing_env_var": "",
    "workload.pods_not_ready": 0,
    "service.no_endpoints": True,
}


@pytest.mark.parametrize(
    "expr,expected",
    [
        ('container.lastState.terminated.reason == "OOMKilled"', True),
        ('container.lastState.terminated.reason != "OOMKilled"', False),
        ("container.restart_count >= 2", True),
        ("container.restart_count > 3", False),
        ("container.restart_count < 4", True),
        ("container.restart_count <= 2", False),
        ('log.missing_env_var != ""', False),
        ("service.no_endpoints == true", True),
        ("workload.pods_not_ready == 0", True),
        ('container.lastState.terminated.reason in ["OOMKilled", "Error"]', True),
        ('container.lastState.terminated.reason not_in ["OOMKilled", "Error"]', False),
        ('container.lastState.terminated.reason not_in ["Error"]', True),
    ],
)
def test_evaluate(expr, expected):
    assert evaluate(expr, FACTS) is expected


def test_unknown_fact_raises_rather_than_passing():
    with pytest.raises(ConditionError, match="unknown fact"):
        evaluate("container.nope == 1", FACTS)


@pytest.mark.parametrize(
    "expr",
    [
        '__import__("os").system("x") == 1',
        "container.restart_count >= 2 or True",
        "container.restart_count",
        "container.restart_count >= abc",
        "",
    ],
)
def test_rejects_anything_outside_the_grammar(expr):
    with pytest.raises(ConditionError):
        evaluate(expr, FACTS)


def test_ordering_on_non_numbers_raises():
    with pytest.raises(ConditionError, match="numeric"):
        evaluate("container.lastState.terminated.reason >= 2", FACTS)

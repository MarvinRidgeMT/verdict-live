from pathlib import Path

import pytest
from verdict_eval.itbench.gt import load_all, load_ground_truth

FLAT = """\
groups:
  - id: a-pod-1
    kind: Pod
    namespace: otel-demo
    filter: [a-.*]
    root_cause: true
  - id: a-service-1
    kind: Service
    namespace: otel-demo
    filter: ['a\\b']
  - id: c-service-1
    kind: Service
    namespace: otel-demo
    filter: ['c\\b']
aliases:
  - [a-pod-1, a-service-1]
"""

WRAPPED = """\
apiVersion: itbench.io/v1
kind: GroundTruth
metadata:
  name: scenario-9
spec:
""" + "".join("  " + line + "\n" for line in FLAT.splitlines())


def _write(tmp_path: Path, text: str, name: str = "gt.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def test_root_cause_unit_includes_aliases(tmp_path):
    gt = load_ground_truth(_write(tmp_path, FLAT), "Scenario-9")
    assert gt.root_cause_units == (frozenset({"a-pod-1", "a-service-1"}),)
    assert gt.groups["a-pod-1"].filters == ("a-.*",)
    assert gt.groups["a-pod-1"].root_cause is True
    assert gt.groups["c-service-1"].root_cause is False


def test_two_root_causes_in_one_alias_list_count_once(tmp_path):
    text = FLAT.replace("filter: ['a\\b']", "filter: ['a\\b']\n    root_cause: true")
    gt = load_ground_truth(_write(tmp_path, text), "Scenario-9")
    assert gt.groups["a-service-1"].root_cause is True
    assert gt.root_cause_units == (frozenset({"a-pod-1", "a-service-1"}),)


def test_unaliased_root_causes_are_separate_units(tmp_path):
    text = FLAT.replace("filter: ['c\\b']", "filter: ['c\\b']\n    root_cause: true")
    text = text.split("aliases:")[0]
    gt = load_ground_truth(_write(tmp_path, text), "Scenario-9")
    assert set(gt.root_cause_units) == {frozenset({"a-pod-1"}), frozenset({"c-service-1"})}


def test_loads_wrapped_spec_shape(tmp_path):
    flat = load_ground_truth(_write(tmp_path, FLAT, "a.yaml"), "Scenario-9")
    wrapped = load_ground_truth(_write(tmp_path, WRAPPED, "b.yaml"), "Scenario-9")
    assert wrapped == flat


def test_missing_groups_raises(tmp_path):
    with pytest.raises(ValueError, match="groups"):
        load_ground_truth(_write(tmp_path, "aliases: []\n"), "Scenario-9")


def test_alias_to_unknown_group_raises(tmp_path):
    with pytest.raises(ValueError, match="unknown group"):
        load_ground_truth(_write(tmp_path, FLAT + "  - [a-pod-1, nope]\n"), "Scenario-9")


def test_load_all_reads_hf_layout(tmp_path):
    for n in (1, 2):
        d = tmp_path / "sre" / f"Scenario-{n}"
        d.mkdir(parents=True)
        (d / "ground_truth.yaml").write_text(FLAT)
    gts = load_all(tmp_path)
    assert sorted(gts) == ["Scenario-1", "Scenario-2"]
    assert gts["Scenario-2"].scenario == "Scenario-2"


def test_exact_name_field_is_loaded(tmp_path):
    text = (
        "groups:\n  - id: flagd-config-1\n    kind: ConfigMap\n    name: flagd-config\n"
        "    namespace: otel-demo\n    root_cause: true\n"
    )
    gt = load_ground_truth(_write(tmp_path, text), "Scenario-9")
    assert gt.groups["flagd-config-1"].name == "flagd-config"
    assert gt.groups["flagd-config-1"].filters == ()

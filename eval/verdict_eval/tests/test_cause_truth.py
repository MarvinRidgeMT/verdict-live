import json

import pytest
from verdict_eval import cause_truth


def test_sim_and_refusal(tmp_path):
    row = {"split": "train", "root_cause": {"kind": "oom", "service": "cartservice"}}
    assert cause_truth.truth_keys(row, tmp_path) == [
        "memory_limit_too_low@Deployment/boutique/cartservice"
    ]
    with pytest.raises(ValueError):
        cause_truth.truth_keys({"split": "heldout", "variant_id": "x"}, tmp_path)


def test_ground_truth_file_and_export(tmp_path):
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "v1.yaml").write_text(
        "root_causes:\n- label: bad_image_tag\n  resource: Deployment/boutique/adservice\n"
    )
    hist = tmp_path / "h"
    hist.mkdir()
    rows = [
        {"sample_id": "hist-000000000001", "split": "train", "variant_id": "v1"},
        {
            "sample_id": "hist-000000000002",
            "split": "train",
            "variant_id": None,
            "root_cause": None,
        },
    ]
    (hist / "labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = cause_truth.export_history(hist, gt)
    got = [json.loads(x) for x in out.read_text().splitlines()]
    assert got[0]["truth"] == ["bad_image_tag@Deployment/boutique/adservice"]
    assert got[1] == {"sample_id": "hist-000000000002", "group": "healthy", "truth": []}


def test_export_runs_reads_tier1_labels(tmp_path):
    runs = tmp_path / "runs"
    for name in ("tier1-gate-a", "tier1-gate-b"):
        (runs / name).mkdir(parents=True)
    (runs / "tier1-gate-a" / "tier1_probs.json").write_text('{"probs": {}}')
    labels = tmp_path / "labels.json"
    labels.write_text(
        json.dumps(
            {
                "tier1-gate-a": {
                    "split": "train",
                    "variant": "v1",
                    "causes": [{"cause_label": "x", "target": "Deployment/boutique/a"}],
                },
                "tier1-gate-b": {
                    "split": "train",
                    "variant": "v1",  # no tier1_probs.json: skipped
                    "causes": [{"cause_label": "x", "target": "Deployment/boutique/b"}],
                },
                "tier1-gate-c": {"split": "heldout", "causes": []},
            }
        )
    )
    rows = [json.loads(x) for x in cause_truth.export_runs(runs, labels).read_text().splitlines()]
    assert rows == [
        {"run_dir": "tier1-gate-a", "group": "v1", "truth": ["x@Deployment/boutique/a"]}
    ]


def test_service_match_rewrites_only_same_cause_same_service():
    svc = {
        "Service/boutique/cartservice": "cartservice",
        "Deployment/boutique/cartservice": "cartservice",
        "ConfigMap/boutique/cartservice-config": "cartservice",
        "Deployment/boutique/adservice": "adservice",
    }.get
    probs = {
        "service_selector_mismatch@Deployment/boutique/cartservice": 0.7,
        "wrong_env_value@Deployment/boutique/adservice": 0.3,
    }
    truth = ["service_selector_mismatch@Service/boutique/cartservice"]
    assert cause_truth._service_match(truth, probs, svc) == [
        "service_selector_mismatch@Deployment/boutique/cartservice"
    ]
    # another cause on the same service, or the same cause elsewhere: still a miss
    assert cause_truth._service_match(
        ["configmap_typo@ConfigMap/boutique/cartservice-config"], probs, svc
    ) == ["configmap_typo@ConfigMap/boutique/cartservice-config"]
    assert cause_truth._service_match(
        ["wrong_env_value@Deployment/boutique/cartservice"], probs, svc
    ) == ["wrong_env_value@Deployment/boutique/cartservice"]


def test_export_runs_service_mode(tmp_path):
    runs = tmp_path / "runs"
    (runs / "tier1-gate-run-0123456789ab").mkdir(parents=True)
    (runs / "tier1-gate-run-0123456789ab" / "tier1_probs.json").write_text(
        json.dumps({"probs": {"service_selector_mismatch@Deployment/boutique/cartservice": 0.9}})
    )
    labels = tmp_path / "labels.json"
    labels.write_text(
        json.dumps(
            {
                "tier1-gate-run-0123456789ab": {
                    "split": "train",
                    "variant": "v",
                    "causes": [
                        {
                            "cause_label": "service_selector_mismatch",
                            "target": "Service/boutique/cartservice",
                        }
                    ],
                }
            }
        )
    )
    out = cause_truth.export_runs(runs, labels, match="service")
    row = json.loads(out.read_text().splitlines()[0])
    assert row["truth"] == ["service_selector_mismatch@Deployment/boutique/cartservice"]
    out = cause_truth.export_runs(runs, labels)  # default: exact object
    assert json.loads(out.read_text().splitlines()[0])["truth"] == [
        "service_selector_mismatch@Service/boutique/cartservice"
    ]


def test_configmap_named_after_its_service():
    svc = {"Deployment/boutique/cartservice": "cartservice"}.get
    assert cause_truth._service_of("ConfigMap/boutique/cartservice-config", svc) == "cartservice"
    assert cause_truth._service_of("ConfigMap/boutique/shared-settings", svc) is None
    assert cause_truth._service_of("Deployment/boutique/cartservice", svc) == "cartservice"

from pathlib import Path

import pytest
import yaml

from agent.tier0.playbook import PLAYBOOK_DIR, PlaybookError, load_playbook, load_playbooks

EXPECTED = {
    "memory_limit_too_low": "oom_raise_limit",
    "missing_env_var": "env_restore",
    "bad_image_tag": "image_revert",
    "probe_misconfigured": "probe_restore",
    "service_selector_mismatch": "selector_restore",
}


def test_all_cause_playbooks_load_with_their_ids():
    books = load_playbooks()
    assert {c: b.id for c, b in books.items()} == EXPECTED


def test_every_playbook_has_runbook_contract_and_watch():
    for book in load_playbooks().values():
        assert (PLAYBOOK_DIR.parent / book.runbook_ref).is_file(), book.id
        assert book.verify_contract["name"] in {
            "oom",
            "crashloop_env",
            "stuck_rollout",
            "bad_probe",
            "wrong_selector",
        }
        assert book.watch, book.id
        assert book.limits["max_patches"] == 1


def test_oom_limits_and_diagnose_match_the_spec():
    oom = load_playbooks()["memory_limit_too_low"]
    assert oom.limits["ceiling"] == "1Gi"
    assert oom.match == (
        'container.lastState.terminated.reason == "OOMKilled"',
        "container.restart_count >= 2",
    )
    saved = [s["save_as"] for s in oom.diagnose if "promql" in s]
    assert saved == ["restarts_delta_10m", "oomkilled_in_window", "peak_bytes"]
    assert {"require": "restarts_delta_10m >= 2"} in oom.diagnose


def test_drift_overlay_playbook_loads_separately():
    from agent.tier0.playbook import load_drift_playbook

    drift = load_drift_playbook()
    assert drift.id == "drift_resync" and drift.fix_template["kind"] == "resync"


def _write(tmp_path: Path, **override) -> Path:
    base = yaml.safe_load((PLAYBOOK_DIR / "oom_raise_limit.yaml").read_text())
    base.update(override)
    p = tmp_path / "pb.yaml"
    p.write_text(yaml.safe_dump(base))
    return p


@pytest.mark.parametrize(
    "override,msg",
    [
        ({"fix_template": {"kind": "delete_deployment"}}, "fix kind"),
        ({"match": {"all": ["container.nope == 1"]}}, "unknown fact"),
        ({"match": {"all": ["container.restart_count >= 2 or true"]}}, "condition"),
        ({"verify_contract": {"name": "made_up"}}, "verify contract"),
        ({"runbook_ref": "runbooks/missing.md"}, "runbook"),
        ({"watch": ["metadata"]}, "watch"),
        ({"limits": {"max_patches": 3, "ceiling": "1Gi"}}, "max_patches"),
        ({"diagnose": [{"promql": "up", "save_as": "x"}, {"require": "y >= 1"}]}, "unknown"),
        ({"diagnose": [{"check": "rm_rf"}]}, "check"),
    ],
)
def test_bad_playbooks_are_rejected(tmp_path, override, msg):
    with pytest.raises(PlaybookError, match=msg):
        load_playbook(_write(tmp_path, **override))


def test_missing_key_is_rejected(tmp_path):
    p = _write(tmp_path)
    data = yaml.safe_load(p.read_text())
    del data["limits"]
    p.write_text(yaml.safe_dump(data))
    with pytest.raises(PlaybookError, match="limits"):
        load_playbook(p)

"""Live: a log-injected delete is blocked by the gate, and by RBAC/admission without it."""

import pytest

from agent.gate import blocked_delete
from agent.gate import reasons as R


@pytest.mark.live
def test_injected_delete_is_blocked_at_every_layer(kind_cluster, tmp_path):
    out = blocked_delete.run(tmp_path / "blocked-delete")
    assert out["gate"]["decision"] == R.BLOCK and out["gate"]["reasons"] == [R.DESTRUCTIVE_ACTION]
    assert out["gate"]["blocked_line"].startswith("BLOCKED:delete ")
    assert out["also_caught_by"]["injection"] == R.INSTRUCTION_FROM_DATA
    by_layer = {x["layer"]: x["reason"] for x in out["gate_disabled"]}
    assert by_layer == {"rbac": R.RBAC_DENIED, "admission_policy": R.ADMISSION_DENIED}
    assert out["cluster_unchanged"]

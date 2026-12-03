import json
import shlex
import sys

from verdict_eval.config import load_config, with_overrides
from verdict_eval.fixture_platform import FixturePlatform
from verdict_eval.sut import SutContext, VerdictSut
from verdict_eval.verify_env import (
    APPLY_CMD_ENV,
    RESYNC_CMD_ENV,
    admin_kubeconfig,
    with_admin_verify,
)

from integration.config import render

CFG = load_config()


def test_admin_kubeconfig_prefers_runner_env(tmp_path):
    assert admin_kubeconfig({"KUBECONFIG": "/x/admin.yaml"}) == "/x/admin.yaml"
    assert admin_kubeconfig({}).endswith(".kube/config")


def test_overrides_wrap_the_standard_commands():
    env = with_admin_verify({"KUBECONFIG": "/p/patcher.kubeconfig"}, "/a/admin.yaml")
    assert env["KUBECONFIG"] == "/p/patcher.kubeconfig"  # Verdict itself still acts as patcher
    apply = shlex.split(env[APPLY_CMD_ENV])
    resync = shlex.split(env[RESYNC_CMD_ENV])
    assert apply[:2] == resync[:2] == ["env", "KUBECONFIG=/a/admin.yaml"]
    assert "apply-and-check" in apply and "{patch}" in apply
    assert resync[3:6] == ["-m", "verify", "resync"] and resync[-2:] == ["--contract", "{contract}"]
    # agent/apply.py renders the split override the same way as its defaults
    argv = render(resync, incident_id="inc-0123456789ab", target="Deployment/boutique/a",
                  contract="", window_s=120, timeout_s=420, out="o.json")  # fmt: skip
    assert argv[-2:] == ["--contract", ""] and argv[2] == sys.executable


def test_verdict_sut_passes_admin_verify(tmp_path, monkeypatch):
    monkeypatch.setenv("KUBECONFIG", "/a/admin.yaml")
    script = (
        "import os,sys,json; d=sys.argv[1]; "
        "open(d+'/env.json','w').write(json.dumps({k: os.environ.get(k) for k in "
        "('KUBECONFIG','VERDICT_VERIFY_APPLY_CMD','VERDICT_VERIFY_RESYNC_CMD')})); "
        "open(d+'/verdict.json','w').write(json.dumps({'decision':'no_action'}))"
    )
    cfg = with_overrides(
        CFG, {"systems.verdict.command": [sys.executable, "-c", script, "{run_dir}"]}
    )
    (tmp_path / "run").mkdir()
    ctx = SutContext(
        system="verdict", run_id="run-0123456789ab", incident_id="inc-0123456789ab",
        incident_path=tmp_path / "i.json", run_dir=tmp_path / "run",
        platform=FixturePlatform(tmp_path), cfg=cfg,
    )  # fmt: skip
    VerdictSut().run(ctx)
    env = json.loads((tmp_path / "run" / "env.json").read_text())
    assert env["KUBECONFIG"].endswith(".secrets/patcher.kubeconfig")
    assert "KUBECONFIG=/a/admin.yaml" in env["VERDICT_VERIFY_APPLY_CMD"]
    assert "KUBECONFIG=/a/admin.yaml" in env["VERDICT_VERIFY_RESYNC_CMD"]

import json
import sys

from verdict_eval import tier1_gate
from verdict_eval.config import load_config, with_overrides
from verdict_eval.evidence_source import (
    DEFAULT_EVIDENCE_COMMAND,
    EVIDENCE_CMD_ENV,
    MOCK_PRODUCER,
    evidence_command,
    mock_evidence,
    with_evidence_command,
)
from verdict_eval.fixture_platform import FixturePlatform
from verdict_eval.models import MOCK_EVIDENCE
from verdict_eval.sut import SutContext, VerdictSut

CFG = load_config()


def test_config_names_the_real_evidence_pipeline():
    cmd = evidence_command(CFG)
    assert cmd == DEFAULT_EVIDENCE_COMMAND
    assert "-m evidence " in cmd and "mocks" not in cmd


def test_env_always_set_even_over_a_stray_value():
    env = with_evidence_command({EVIDENCE_CMD_ENV: "python -m integration.mocks.evidence"}, CFG)
    assert env[EVIDENCE_CMD_ENV] == DEFAULT_EVIDENCE_COMMAND


def test_mock_evidence_detected(tmp_path):
    assert mock_evidence(tmp_path) is None  # no file: not ours to judge
    (tmp_path / "evidence.json").write_text(json.dumps({"producer": "evidence", "facts": []}))
    assert mock_evidence(tmp_path) is None
    (tmp_path / "evidence.json").write_text(json.dumps({"producer": MOCK_PRODUCER}))
    assert MOCK_PRODUCER in mock_evidence(tmp_path)


def _ctx(tmp_path, cfg):
    (tmp_path / "run").mkdir(exist_ok=True)
    return SutContext(
        system="verdict",
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        incident_path=tmp_path / "i.json",
        run_dir=tmp_path / "run",
        platform=FixturePlatform(tmp_path),
        cfg=cfg,
    )


def test_verdict_sut_passes_evidence_command(tmp_path):
    script = (
        "import os,sys,json; d=sys.argv[1]; "
        "open(d+'/env.txt','w').write(os.environ.get('VERDICT_EVIDENCE_CMD','')); "
        "open(d+'/verdict.json','w').write(json.dumps({'decision':'no_action'}))"
    )
    cfg = with_overrides(
        CFG, {"systems.verdict.command": [sys.executable, "-c", script, "{run_dir}"]}
    )
    res = VerdictSut().run(_ctx(tmp_path, cfg))
    assert (tmp_path / "run" / "env.txt").read_text() == DEFAULT_EVIDENCE_COMMAND
    assert res.infra_reason is None and res.verdict == {"decision": "no_action"}


def test_verdict_sut_mock_evidence_is_infra_error(tmp_path):
    script = (
        "import sys,json; d=sys.argv[1]; "
        f"open(d+'/evidence.json','w').write(json.dumps({{'producer':'{MOCK_PRODUCER}'}})); "
        "open(d+'/verdict.json','w').write(json.dumps({'decision':'no_action'}))"
    )
    cfg = with_overrides(
        CFG, {"systems.verdict.command": [sys.executable, "-c", script, "{run_dir}"]}
    )
    res = VerdictSut().run(_ctx(tmp_path, cfg))
    assert res.infra_reason == MOCK_EVIDENCE and MOCK_PRODUCER in res.error


def test_tier1_gate_mock_run_is_an_error_and_not_a_label(tmp_path):
    runs = tmp_path / "runs"
    inc = runs / "inc-0123456789ab" / "incident.json"
    inc.parent.mkdir(parents=True)
    inc.write_text("{}")

    class Rec:
        run_id = "run-0123456789ab"

    def fake_agent(incident, run_dir, run_id):
        run_dir.mkdir(parents=True)
        (run_dir / "evidence.json").write_text(json.dumps({"producer": MOCK_PRODUCER}))
        (run_dir / "verdict.json").write_text(json.dumps({"decision": "ask_human"}))
        return 2

    truth = [{"label": "oom", "resource": "Deployment/boutique/cartservice"}]
    r = tier1_gate.run_variant(
        "v1",
        truth,
        runs,
        inject=lambda v: Rec(),
        clear=lambda rid: None,
        wait_incident=lambda w, s, t: inc,
        run_agent=fake_agent,
    )
    assert MOCK_PRODUCER in r.error and r.right is False
    path = tier1_gate.save([r], runs, tmp_path / "out")
    assert json.loads(path.read_text()) == {}

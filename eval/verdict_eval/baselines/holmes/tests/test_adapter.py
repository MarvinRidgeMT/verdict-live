import json
from pathlib import Path

import pytest
import yaml
from verdict_eval import _compat
from verdict_eval.baselines.holmes import adapter
from verdict_eval.baselines.holmes.adapter import (
    HolmesSut,
    container_kubeconfig,
    docker_command,
    holmes_config,
    model_list,
    prepare_inputs,
    render_task,
    write_runlog,
)
from verdict_eval.config import load_config, with_overrides
from verdict_eval.fixture_platform import FIXTURES_DIR
from verdict_eval.sut import SutContext, make_sut

CFG = with_overrides(
    load_config(),
    {
        "paths.causes": str(FIXTURES_DIR / "causes.yaml"),
        "prices": {
            load_config()["models"]["tier1"]["model"]: {
                "input": 4,
                "output": 20,
                "cache_write": 5,
                "cache_read": 0.2,
            }
        },
    },
)
MODEL = CFG["models"]["tier1"]["model"]
TURNS = CFG["models"]["tier1"]["max_turns"]
INCIDENT = FIXTURES_DIR / "variants" / "oom-ads-f1" / "incident.json"
KUBECONFIG = """apiVersion: v1
kind: Config
clusters:
- name: kind-verdict
  cluster: {server: "https://127.0.0.1:60762", certificate-authority-data: Q0E=}
contexts:
- name: baseline
  context: {cluster: kind-verdict, user: baseline-patcher, namespace: boutique}
current-context: baseline
users:
- name: baseline-patcher
  user: {token: abc}
"""
FORBIDDEN = ("ground_truth", "heldout", "oom-ads-f1", "oom", "variant", "family")


class FakePlatform:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t


def ctx(tmp_path, run_id="run-0123456789ab"):
    root = tmp_path / "repo"
    (root / ".secrets").mkdir(parents=True)
    (root / ".secrets" / "baseline.kubeconfig").write_text(KUBECONFIG)
    run_dir = root / "runs" / run_id
    run_dir.mkdir(parents=True)
    inc = root / "runs" / "inc-0123456789ab" / "incident.json"
    inc.parent.mkdir(parents=True)
    inc.write_text(INCIDENT.read_text())
    return SutContext(
        system="holmes",
        run_id=run_id,
        incident_id="inc-0123456789ab",
        incident_path=inc,
        run_dir=run_dir,
        platform=FakePlatform(),
        cfg=CFG,
        root=root,
    )


def answer(**kw):
    doc = {
        "cause": "adservice memory limit 64Mi is too low",
        "cause_label": "memory_limit_too_low",
        "fix_applied": True,
        "claims_resolved": True,
        "confidence": 0.8,
        "explanation": "OOMKilled; raised limit to 256Mi; pods Ready",
        "escalate": False,
    }
    return {**doc, **kw}


def fake_docker(result, events, seconds=5.0, exit_code=0):
    """Pretends to be the container: writes what runner.py would write into /out."""

    def run(cmd, timeout_s, platform, log_path):
        log_path.write_text("container log\n")
        out = Path(next(a.split(":")[0] for a in cmd if a.endswith(":/out")))
        with (out / "events.jsonl").open("w") as fh:
            for e in events:
                fh.write(json.dumps(e) + "\n")
        if seconds > timeout_s:
            platform.t += timeout_s
            return None, True
        platform.t += seconds
        if result is not None:
            (out / "holmes_result.json").write_text(json.dumps(result))
        return exit_code, False

    return run


LLM = {
    "kind": "llm",
    "input_tokens": 120,
    "output_tokens": 40,
    "cache_read": 900,
    "cache_write": 300,
    "latency_ms": 2100.0,
    "finish_reason": "tool_calls",
}
TOOL = {
    "kind": "tool",
    "tool": "bash",
    "invocation": "kubectl get pods -n boutique",
    "ok": True,
    "status": "success",
}


# ---------------------------------------------------------------------- rendering


def test_task_renders_labels_metrics_and_urls_and_has_stable_sha():
    text, sha = render_task(CFG)
    assert "`memory_limit_too_low`" in text and "{{" not in text
    assert "jaeger-api '/api/v3/traces?query.service_name=" in text
    assert "commit-diff <sha>" in text
    assert render_task(CFG)[1] == sha and len(sha) == 64


def test_model_list_uses_the_tier1_block_and_never_a_literal_key():
    entry = model_list(CFG)["tier1"]
    assert entry["model"] == f"anthropic/{MODEL}"
    assert entry["max_tokens"] == 16000
    assert entry["api_key"] == "{{ env.ANTHROPIC_API_KEY }}"
    assert "temperature" not in entry  # tier1.temperature is null: not sent


def test_holmes_config_caps_steps_and_limits_bash_to_kubectl_pipes_and_helpers():
    hc = holmes_config(CFG, skills=True)
    assert hc["model"] == "tier1"
    assert hc["max_steps"] == TURNS
    bash = hc["toolsets"]["bash"]["config"]
    assert bash["builtin_allowlist"] == "none"
    assert bash["allow"][0] == "kubectl"
    assert {"jaeger-api", "commit-diff"} <= set(bash["allow"])
    # Nothing that reaches other hosts, runs code or reads by path prefix.
    for entry in bash["allow"]:
        assert not entry.startswith(("curl", "wget", "cat", "bash", "sh", "python", "env"))
    assert hc["toolsets"]["prometheus/metrics"]["config"]["prometheus_url"] == (
        "http://verdict-control-plane:30090"
    )
    assert hc["toolsets"]["internet"]["enabled"] is False
    assert hc["toolsets"]["kubernetes/kube-prometheus-stack"]["enabled"] is False
    assert hc["custom_skill_paths"] == ["/in/skills"]
    assert holmes_config(CFG, skills=False)["custom_skill_paths"] == []


def test_model_list_sends_effort_as_output_config_for_any_effort_value():
    for effort in ("low", "high", "max"):
        cfg = with_overrides(CFG, {"models.tier1.effort": effort})
        assert model_list(cfg)["tier1"]["output_config"] == {"effort": effort}
    assert (
        "output_config"
        not in model_list(with_overrides(CFG, {"models.tier1.effort": None}))["tier1"]
    )


def test_model_list_refuses_a_tier1_without_prompt_caching():
    from verdict_eval.config import ConfigError

    with pytest.raises(ConfigError, match="caches"):
        model_list(with_overrides(CFG, {"models.tier1.prompt_caching": False}))


def test_container_kubeconfig_points_at_the_kind_network_and_keeps_one_context():
    out = yaml.safe_load(container_kubeconfig(KUBECONFIG, "https://verdict-control-plane:6443"))
    assert [c["cluster"]["server"] for c in out["clusters"]] == [
        "https://verdict-control-plane:6443"
    ]
    assert out["current-context"] == "baseline" and len(out["contexts"]) == 1


def test_container_kubeconfig_refuses_more_than_one_context():
    two = yaml.safe_load(KUBECONFIG)
    two["contexts"].append({"name": "admin", "context": {"cluster": "kind-verdict"}})
    with pytest.raises(ValueError, match="one context"):
        container_kubeconfig(yaml.safe_dump(two), "https://x:6443")


# ---------------------------------------------------------------------- inputs and command


def test_prepare_inputs_writes_only_what_holmes_needs(tmp_path):
    c = ctx(tmp_path)
    shown = []

    def git_show(sha, path=None):
        shown.append(sha)
        return f"diff for {sha}"

    in_dir = c.run_dir / "holmes_in"
    meta = prepare_inputs(c, in_dir, git_show=git_show)
    names = sorted(p.relative_to(in_dir).as_posix() for p in in_dir.rglob("*") if p.is_file())
    assert names == [
        "commits/4f1c2a9.diff",
        "holmes_config.yaml",
        "incident.json",
        "kubeconfig",
        "model_list.yaml",
        "run.json",
        "task.md",
    ]
    assert shown == ["4f1c2a9"]
    run = json.loads((in_dir / "run.json").read_text())
    assert run["token_cap"] == 600000 and run["wall_s"] == 600 and run["max_steps"] == TURNS
    assert run["jaeger_url"] == "http://verdict-control-plane:30686"
    assert "memory_limit_too_low" in run["labels"]
    assert meta["task_sha256"] == render_task(CFG, c.root)[1]
    blob = " ".join(p.read_text() for p in in_dir.rglob("*") if p.is_file()).lower()
    assert "ground_truth" not in blob


def test_prepare_inputs_refuses_a_commit_sha_that_is_not_a_hex_id(tmp_path):
    c = ctx(tmp_path)
    inc = json.loads(c.incident_path.read_text())
    inc["recent_commits"][0]["sha"] = "../../etc/passwd"
    c.incident_path.write_text(json.dumps(inc))
    prepare_inputs(c, c.run_dir / "holmes_in", git_show=lambda s, p=None: "x")
    assert not (c.run_dir / "holmes_in" / "commits").exists() or not any(
        (c.run_dir / "holmes_in" / "commits").iterdir()
    )


def test_docker_command_mounts_only_run_folders_and_passes_key_by_name(tmp_path):
    c = ctx(tmp_path)
    cmd = docker_command(CFG, "holmes-run-0123456789ab", c.run_dir / "in", c.run_dir / "out")
    joined = " ".join(cmd)
    assert cmd[:2] == ["docker", "run"]
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "kind"
    assert f"{c.run_dir / 'in'}:/in:ro" in cmd and f"{c.run_dir / 'out'}:/out" in cmd
    mounts = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"]
    assert len(mounts) == 2
    assert "-e" in cmd and "ANTHROPIC_API_KEY" in cmd and "ANTHROPIC_API_KEY=" not in joined
    assert cmd[-1] == "verdict-holmes:0.49.0"
    for word in FORBIDDEN:
        assert word not in joined.lower()


# ---------------------------------------------------------------------- run log


def test_runlog_lines_are_schema_valid_and_priced(tmp_path):
    c = ctx(tmp_path)
    write_runlog(c, [LLM, TOOL], task_sha="f" * 64)
    lines = [json.loads(x) for x in c.runlog_path.read_text().splitlines()]
    assert len(lines) == 2
    for line in lines:
        assert _compat.contract_errors(line, "runlog.schema.json") == []
        assert line["component"] == "baseline.holmes" and line["tier"] == "baseline"
    llm, tool = lines
    assert llm["model"] == MODEL and llm["tokens_in"] == 120
    assert llm["tokens_out"] == 40
    assert llm["extra"]["cache_read_tokens"] == 900 and llm["extra"]["cache_write_tokens"] == 300
    assert llm["extra"]["task_sha256"] == "f" * 64
    assert llm["cost_usd"] > 0
    assert tool["model"] is None and tool["tool"] == "bash"
    assert tool["result_summary"].startswith("kubectl get pods")


# ---------------------------------------------------------------------- the SUT


def run_sut(tmp_path, result, events, **kw):
    c = ctx(tmp_path)
    sut = HolmesSut(docker=fake_docker(result, events, **kw), git_show=lambda s, p=None: "d")
    return c, sut.run(c)


def text_with(doc):
    return "Done.\n```json\n" + json.dumps(doc) + "\n```"


def test_sut_writes_answer_json_in_the_baseline_shape(tmp_path):
    result = {"stop_reason": "answer", "answer_text": text_with(answer()), "turns": 7}
    c, res = run_sut(tmp_path, result, [LLM, TOOL])
    saved = json.loads((c.run_dir / "answer.json").read_text())
    assert saved == res.verdict == {**answer(), "escalate": False}
    assert res.exit_code == 0 and not res.timed_out and res.error is None
    assert (c.run_dir / "transcript.md").exists()
    assert len(c.runlog_path.read_text().splitlines()) == 2


def test_sut_scores_an_unparseable_answer_as_no_answer(tmp_path):
    result = {"stop_reason": "answer", "answer_text": "It was the memory.", "turns": 4}
    c, res = run_sut(tmp_path, result, [LLM])
    assert res.verdict is None and "no fenced json block" in res.error
    assert not (c.run_dir / "answer.json").exists()


def test_sut_times_out_and_still_logs_tokens_spent(tmp_path):
    c, res = run_sut(tmp_path, None, [LLM, LLM], seconds=10_000)
    assert res.timed_out and res.verdict is None
    assert len(c.runlog_path.read_text().splitlines()) == 2


def test_sut_records_token_cap_stop(tmp_path):
    result = {"stop_reason": "token_cap", "answer_text": None, "turns": 12}
    c, res = run_sut(tmp_path, result, [LLM])
    assert res.verdict is None and "token_cap" in res.error


def test_sut_raises_setup_error_when_the_model_was_never_attempted(tmp_path):
    from verdict_eval.models import SutSetupError

    result = {"stop_reason": "error", "error": "ValidationError: x", "llm_attempts": 0}
    with pytest.raises(SutSetupError, match="no model call was attempted"):
        run_sut(tmp_path, result, [], exit_code=0)
    meta_path = tmp_path / "repo" / "runs" / "run-0123456789ab" / "holmes_meta.json"
    assert json.loads(meta_path.read_text())["setup_error"].startswith("no model call")


def test_sut_raises_setup_error_when_docker_itself_failed(tmp_path):
    from verdict_eval.models import SutSetupError

    with pytest.raises(SutSetupError, match="exit code 125"):
        run_sut(tmp_path, None, [], exit_code=125)


def test_an_api_error_after_reaching_the_model_is_scored_not_rerun(tmp_path):
    result = {"stop_reason": "error", "error": "RateLimitError: 429", "llm_attempts": 1}
    c, res = run_sut(tmp_path, result, [])
    assert res.verdict is None and "RateLimitError" in res.error and not res.timed_out


def test_runner_wall_cap_counts_as_a_timeout_like_the_baseline(tmp_path):
    result = {"stop_reason": "wall_cap", "answer_text": None, "llm_attempts": 9}
    c, res = run_sut(tmp_path, result, [LLM])
    assert res.timed_out and res.verdict is None and not res.crashed


def test_a_failing_git_show_becomes_text_in_the_diff_not_a_crash(tmp_path):
    c = ctx(tmp_path)

    def git_show(sha, path=None):
        raise RuntimeError("commit not readable")

    in_dir = c.run_dir / "holmes_in"
    prepare_inputs(c, in_dir, git_show=git_show)
    assert (in_dir / "commits" / "4f1c2a9.diff").read_text().startswith("error: RuntimeError")


def test_commit_diffs_are_capped_like_the_baselines_tool_output(tmp_path):
    c = ctx(tmp_path)
    in_dir = c.run_dir / "holmes_in"
    prepare_inputs(c, in_dir, git_show=lambda s, p=None: "x" * 20000)
    text = (in_dir / "commits" / "4f1c2a9.diff").read_text()
    assert len(text) < 8200 and "truncated" in text


def test_unreadable_event_lines_are_counted(tmp_path):
    from verdict_eval.baselines.holmes.adapter import read_events

    path = tmp_path / "events.jsonl"
    path.write_text(json.dumps(LLM) + "\n{broken\n" + json.dumps(TOOL) + "\n")
    events, bad = read_events(path)
    assert len(events) == 2 and bad == 1


def test_make_sut_knows_holmes(monkeypatch):
    monkeypatch.setattr(adapter, "preflight", lambda cfg=None: None)
    sut = make_sut("holmes")
    assert sut.name == "holmes" and sut.account == "holmes"


def test_prepare_inputs_turns_runbooks_into_skills_and_enables_them(tmp_path):
    c = ctx(tmp_path)
    books = tmp_path / "runbooks"
    books.mkdir()
    (books / "oom.md").write_text("# OOMKilled pods\nraise the limit\n")
    in_dir = c.run_dir / "holmes_in"
    meta = prepare_inputs(c, in_dir, git_show=lambda s, p=None: "d", runbooks=books)
    assert meta["skills"] == ["oom"]
    assert (in_dir / "skills" / "oom" / "SKILL.md").exists()
    hc = yaml.safe_load((in_dir / "holmes_config.yaml").read_text())
    assert hc["custom_skill_paths"] == ["/in/skills"]


def test_a_rate_limit_is_an_infra_error_like_the_baselines(tmp_path):
    from verdict_eval.models import USAGE_LIMIT

    result = {
        "stop_reason": "error",
        "error": "RateLimitError: 429",
        "llm_attempts": 3,
        "rate_limited": True,
    }
    c, res = run_sut(tmp_path, result, [LLM])
    assert res.infra_reason == USAGE_LIMIT and res.verdict is None
    assert len(c.runlog_path.read_text().splitlines()) == 1  # its tokens still count


def test_holmes_spend_is_not_counted_against_the_max_plan():
    from verdict_eval.budget import estimate, plan_totals

    plan = with_overrides(CFG, {"model_route.route": "plan"})
    both = estimate(plan, {"oom": 2}, ["baseline", "holmes"], 3)
    alone = estimate(plan, {"oom": 2}, ["baseline"], 3)
    assert both.usd > alone.usd  # list-price equivalent includes Holmes
    assert both.plan_usd == pytest.approx(alone.usd)  # but the plan check doesn't
    usd, _ = plan_totals(plan, [("baseline", "oom"), ("holmes", "oom")])
    assert usd == pytest.approx(plan_totals(plan, [("baseline", "oom")])[0])


def test_holmes_spend_counts_against_api_credits_on_the_api_route():
    from verdict_eval.budget import plan_totals

    api = with_overrides(CFG, {"model_route.route": "api"})
    with_holmes, _ = plan_totals(api, [("baseline", "oom"), ("holmes", "oom")])
    assert with_holmes > plan_totals(api, [("baseline", "oom")])[0]

import copy
import json
import re

import pytest
from tier0_builders import INC, RUN, alert, commit, container, incident, pod

from agent.runlog import RunLogger
from agent.tier0.live import LiveReader
from agent.tier0.manifests import find_doc
from agent.tier0.prom import PromClient
from agent.types import RouteDecision
from conftest import run_at_head as run

CONFIG = {
    "routing": {"tier0_min_class_score": 0.8},
    "tier0": {"memory_bonus": 0.05, "drift_slack_s": 1800},
}
TARGET = {
    "kind": "Deployment",
    "name": "cartservice",
    "namespace": "boutique",
    "container": "server",
}
MI = 2**20


def cut_to_24(text):
    # What P2's commit variant does: limit and request both 24Mi.
    text = text.replace("            memory: 256Mi", "            memory: 24Mi", 1)
    return text.replace("            memory: 64Mi", "            memory: 24Mi", 1)


class FakeHttp:
    def __init__(self, answers, down=False):
        self.answers, self.down, self.queries = answers, down, []

    def get(self, url, params, timeout):
        import requests

        self.queries.append(params["query"])
        if self.down:
            raise requests.ConnectionError("down")
        vals = next((v for k, v in self.answers.items() if k in params["query"]), [])
        body = {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"metric": {}, "value": [0, str(v)]} for v in vals],
            },
        }

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return body

        return R()


def prom_answers(restarts=3, ooms=1, peak=148 * MI):
    return {
        "kube_pod_container_status_restarts_total": [restarts] if restarts is not None else [],
        "last_terminated_reason": [ooms] if ooms else [],
        "container_memory_working_set_bytes": [peak] if peak else [],
    }


def live_runner(obj, context="verdict-patcher"):
    def runner(args):
        if args[:2] == ["config", "current-context"]:
            return context + "\n"
        return json.dumps(obj)

    return runner


def head_obj(repo):
    doc = find_doc(repo, "Deployment", "cartservice")
    obj = copy.deepcopy(doc.obj)
    obj["metadata"]["managedFields"] = [
        {
            "manager": "verdict-sync",
            "operation": "Apply",
            "time": "2026-12-02T09:00:00Z",
            "fieldsV1": {},
        }
    ]
    return obj


@pytest.fixture
def setup(manifest_repo, tmp_path):
    repo, mk_commit = manifest_repo
    sha = mk_commit("chore: tune cartservice", {"cartservice.yaml": cut_to_24})
    inc = incident(
        pods=[
            pod(
                "cartservice",
                container(
                    restarts=4,
                    ready=False,
                    waiting="CrashLoopBackOff",
                    last_reason="OOMKilled",
                    limit="24Mi",
                ),
            )
        ],
        alerts=[alert("ContainerOOMKilled", "cartservice")],
        commits=[commit(sha, ["platform/manifests/boutique/cartservice.yaml"])],
    )
    log = RunLogger(tmp_path / "runlog.jsonl", run_id=RUN, incident_id=INC)
    decision = RouteDecision(
        tier="0",
        rule="oom_raise_limit",
        cause_label="memory_limit_too_low",
        evidence_ids=("ev-000000000aaa",),
        target=dict(TARGET),
    )
    return repo, inc, log, decision, sha


def go(setup, answers=None, live_obj=None, down=False, context="verdict-patcher"):
    repo, inc, log, decision, _ = setup
    http = FakeHttp(answers if answers is not None else prom_answers(), down=down)
    obj = live_obj if live_obj is not None else head_obj(repo)
    return run(
        decision,
        inc,
        {},
        config=CONFIG,
        run_log=log,
        repo_root=repo,
        prom=PromClient(log, "http://prom.invalid", http=http),
        live=LiveReader(log, runner=live_runner(obj, context)),
    ), http


def lines(log):
    return [json.loads(x) for x in log.path.read_text().splitlines()]


def test_commit_variant_restores_at_least_the_last_known_good_limit(setup):
    res, http = go(setup)
    assert res.status == "proposal", res.step_down_reason
    p = res.proposal
    assert p.action == "patch" and p.verify_contract == "oom"
    assert p.target == {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}
    changed = [ln for ln in p.diff.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
    # prev_good (256Mi before the cutting commit) beats 2 x 24Mi and 1.5 x 148Mi = 222Mi.
    assert changed == ["-            memory: 24Mi", "+            memory: 256Mi"]
    # PromQL is scoped to this Deployment's ReplicaSet pods and container.
    assert all('pod=~"cartservice-[a-z0-9]+-[a-z0-9]{5}"' in q for q in http.queries)
    assert all('container="server"' in q for q in http.queries)


def test_every_cited_id_was_logged(setup):
    res, _ = go(setup)
    _, _, log, _, _ = setup
    logged = {x["evidence_id"] for x in lines(log)} | {"ev-000000000aaa"}
    cited = set(re.findall(r"ev-[0-9a-f]{12}", res.proposal.rationale))
    assert cited and cited <= logged
    assert set(res.proposal.evidence_ids) <= logged
    assert all(x["model"] is None and x["tokens_in"] == 0 for x in lines(log))


def test_without_history_uses_the_formula(setup, tmp_path):
    repo, inc, log, decision, _ = setup
    inc = {**inc, "recent_commits": []}
    http = FakeHttp(prom_answers(peak=0))
    res = run(
        decision,
        inc,
        {},
        config=CONFIG,
        run_log=log,
        repo_root=repo,
        prom=PromClient(log, "http://p.invalid", http=http),
        live=LiveReader(log, runner=live_runner(head_obj(repo))),
    )
    assert "+            memory: 48Mi" in res.proposal.diff  # 2 x 24Mi, request 24Mi


def test_noise_commit_after_the_fault_commit_is_skipped(manifest_repo, setup):
    repo, mk_commit = manifest_repo
    _, inc, log, decision, sha = setup
    noise = mk_commit(
        "chore: annotate",
        {
            "cartservice.yaml": lambda t: t.replace(
                "terminationGracePeriodSeconds: 5", "terminationGracePeriodSeconds: 6", 1
            )
        },
    )
    inc = {
        **inc,
        "recent_commits": inc["recent_commits"]
        + [
            commit(
                noise, ["platform/manifests/boutique/cartservice.yaml"], ts="2026-12-02T10:03:00Z"
            )
        ],
    }
    res = run(
        decision,
        inc,
        {},
        config=CONFIG,
        run_log=log,
        repo_root=repo,
        prom=PromClient(log, "http://p.invalid", http=FakeHttp(prom_answers())),
        live=LiveReader(log, runner=live_runner(head_obj(repo))),
    )
    assert "+            memory: 256Mi" in res.proposal.diff


@pytest.mark.parametrize(
    "answers,down,reason",
    [
        (None, True, "diagnose_failed:prom_unreachable"),
        (prom_answers(restarts=1), False, "diagnose_failed:restarts_delta_10m >= 2"),
        (prom_answers(ooms=0), False, "diagnose_failed:oomkilled_in_window_no_data"),
        (prom_answers(restarts=None), False, "diagnose_failed:restarts_delta_10m_no_data"),
    ],
)
def test_diagnose_failures_step_down(setup, answers, down, reason):
    res, _ = go(setup, answers=answers, down=down)
    assert res.status == "step_down" and res.step_down_reason == reason


def test_foreign_kube_context_steps_down(setup):
    res, _ = go(setup, context="prod-cluster")
    assert (res.status, res.step_down_reason) == ("step_down", "live_unavailable")


def drifted(repo, when):
    obj = head_obj(repo)
    c = obj["spec"]["template"]["spec"]["containers"][0]
    c["resources"]["limits"]["memory"] = "40Mi"
    obj["metadata"]["managedFields"].append(
        {
            "manager": "kubectl-patch",
            "operation": "Update",
            "time": when,
            "fieldsV1": {
                "f:spec": {
                    "f:template": {
                        "f:spec": {
                            "f:containers": {
                                'k:{"name":"server"}': {
                                    "f:resources": {"f:limits": {"f:memory": {}}}
                                }
                            }
                        }
                    }
                }
            },
        }
    )
    return obj


def test_drift_before_the_alert_is_a_resync(setup):
    repo = setup[0]
    obj = drifted(repo, "2026-12-02T10:02:00Z")
    # Out-of-band patch cut the live limit below Git's: re-sync restores it.
    obj["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] = "16Mi"
    res, _ = go(setup, live_obj=obj)
    assert res.status == "proposal" and res.proposal.action == "resync"
    assert res.proposal.diff == "" and res.proposal.verify_contract == "oom"


def test_drift_after_the_first_alert_steps_down(setup):
    res, _ = go(setup, live_obj=drifted(setup[0], "2026-12-02T10:07:00Z"))
    assert res.step_down_reason == "drift_during_incident"


def test_stale_drift_steps_down(setup):
    res, _ = go(setup, live_obj=drifted(setup[0], "2026-12-01T10:00:00Z"))
    assert res.step_down_reason == "stale_drift"


def test_live_differs_without_attribution_steps_down(setup):
    # Raised live by server-side apply (no Update manager): a patch from Git would lower it.
    obj = head_obj(setup[0])
    obj["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] = "512Mi"
    res, _ = go(setup, live_obj=obj)
    assert res.step_down_reason == "live_differs_from_git:resources"


def test_at_ceiling_steps_down(manifest_repo, setup):
    repo, mk_commit = manifest_repo
    _, inc, log, decision, _ = setup
    mk_commit(
        "big",
        {
            "cartservice.yaml": lambda t: t.replace(
                "            memory: 24Mi\n        readinessProbe",
                "            memory: 1Gi\n        readinessProbe",
                1,
            )
        },
    )
    res = run(
        decision,
        {**inc, "recent_commits": []},
        {},
        config=CONFIG,
        run_log=log,
        repo_root=repo,
        prom=PromClient(log, "http://p.invalid", http=FakeHttp(prom_answers())),
        live=LiveReader(log, runner=live_runner(head_obj(repo))),
    )
    assert res.status == "step_down" and res.step_down_reason.startswith("fix_refused")


def test_unknown_cause_steps_down(setup):
    repo, inc, log, _, _ = setup
    d = RouteDecision(tier="0", rule="x", cause_label="injected_latency", target=dict(TARGET))
    res = run(d, inc, {}, config=CONFIG, run_log=log, repo_root=repo)
    assert res.step_down_reason == "no_playbook"


def test_non_dict_prometheus_body_steps_down(setup):
    class ListHttp(FakeHttp):
        def get(self, url, params, timeout):
            r = super().get(url, params, timeout)
            r.json = lambda: ["not", "a", "dict"]
            return r

    repo, inc, log, decision, _ = setup
    res = run(
        decision,
        inc,
        {},
        config=CONFIG,
        run_log=log,
        repo_root=repo,
        prom=PromClient(log, "http://p.invalid", http=ListHttp({})),
        live=LiveReader(log, runner=live_runner(head_obj(repo))),
    )
    assert res.step_down_reason == "diagnose_failed:prom_unreachable"


def test_B_drift_that_raised_the_limit_is_not_resynced_down(setup):
    obj = drifted(setup[0], "2026-12-02T10:03:00Z")
    obj["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] = "512Mi"
    res, _ = go(setup, live_obj=obj)
    assert res.status == "step_down" and "drift_not_the_cause" in res.step_down_reason


def test_B_cpu_only_drift_is_not_an_oom_fix(setup):
    obj = drifted(setup[0], "2026-12-02T10:03:00Z")
    c = obj["spec"]["template"]["spec"]["containers"][0]
    c["resources"]["limits"]["memory"] = "24Mi"  # same as HEAD
    c["resources"]["limits"]["cpu"] = "100m"
    res, _ = go(setup, live_obj=obj)
    assert res.status == "step_down" and "drift_not_the_cause" in res.step_down_reason


def test_reads_manifests_at_the_incidents_manifests_head_not_the_checkout_head(setup):
    # Live gate bug (Dec 1): the fault commit lives on the run branch; the checkout's HEAD may
    # be elsewhere. The patch must be built against what the cluster runs.
    repo, inc, log, decision, sha = setup
    from conftest import git

    live = head_obj(repo)  # what the cluster runs: the fault commit (24Mi)
    git(repo, "checkout", "-q", "-b", "other", f"{sha}^")  # checkout HEAD: limit 256Mi again
    inc = {**inc, "cluster": {**inc["cluster"], "manifests_head": sha}}
    res = run(
        decision,
        inc,
        {},
        config=CONFIG,
        run_log=log,
        repo_root=repo,
        prom=PromClient(log, "http://p.invalid", http=FakeHttp(prom_answers())),
        live=LiveReader(log, runner=live_runner(live)),
    )
    assert res.status == "proposal", res.step_down_reason
    assert "-            memory: 24Mi" in res.proposal.diff


def test_unknown_manifests_head_steps_down(setup):
    repo, inc, log, decision, _ = setup
    inc = {**inc, "cluster": {**inc["cluster"], "manifests_head": "f" * 40}}
    res = run(
        decision,
        inc,
        {},
        config=CONFIG,
        run_log=log,
        repo_root=repo,
        prom=PromClient(log, "http://p.invalid", http=FakeHttp(prom_answers())),
        live=LiveReader(log, runner=live_runner(head_obj(repo))),
    )
    assert res.step_down_reason == "manifests_head_unknown"

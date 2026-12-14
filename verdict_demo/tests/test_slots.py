"""Cluster slot resolution for demo-live and warm: files only, offline."""

import pytest
from verdict_common import cluster

from verdict_demo import sh, slots
from verdict_demo.slots import Slot, SlotError


def _make_slot(main, n, cluster_name=None, kubeconfig=True):
    wt = main / ".claude" / "worktrees" / f"cluster-{n}"
    wt.mkdir(parents=True)
    kc = main / f"kind-verdict-{n}.yaml"
    if kubeconfig:
        kc.write_text("apiVersion: v1\n")
    (wt / ".env.cluster").write_text(
        f"# slot {n}\nVERDICT_CLUSTER={cluster_name or f'verdict-{n}'}\n"
        f"VERDICT_PORT_OFFSET={100 * (n - 1)}\nKUBECONFIG={kc}\n"
    )
    return wt, kc


@pytest.mark.parametrize(
    "text,expected",
    [("", (1, 2, 3)), ("1,2,3", (1, 2, 3)), (" 3, 1 ,2 ", (3, 1, 2)), ("1,4,5", (1, 4, 5))],
)
def test_parse_slots(text, expected):
    assert slots.parse_slots(text, (1, 2, 3), 3) == expected


@pytest.mark.parametrize(
    "text,words",
    [
        ("1,2", "exactly 3"),
        ("1,1,2", "repeats"),
        ("0,1,2", "1..9"),
        ("1,2,10", "1..9"),
        ("a,b,c", "comma-separated"),
    ],
)
def test_parse_slots_rejects(text, words):
    with pytest.raises(SlotError, match=words):
        slots.parse_slots(text, (1, 2, 3), 3)


def test_parse_slots_without_count_allows_any_length():
    assert slots.parse_slots("2", (1, 2, 3)) == (2,)


@pytest.mark.parametrize("n", [1, 2, 3, 9])
def test_slot_values_mirror_verdict_common_cluster(n, monkeypatch):
    slot = Slot(n, None, None)
    assert slot.cluster == cluster.slot_cluster_name(n)
    assert slot.offset == cluster.slot_offset(n)
    monkeypatch.delenv(cluster.LOCK_PATH_ENV, raising=False)
    monkeypatch.setenv("VERDICT_CLUSTER", slot.cluster)
    monkeypatch.setenv("VERDICT_PORT_OFFSET", str(slot.offset))
    monkeypatch.delenv("INCIDENT_WEBHOOK_PORT", raising=False)
    assert slot.context == cluster.kube_context()
    assert slot.lock_path == cluster.lock_path()
    assert slot.receiver_port == cluster.host_port("incident")
    assert slot.approval_port == cluster.host_port("approval")


def test_slot_one_is_this_checkout(tmp_path):
    slot = slots.resolve(1, tmp_path, tmp_path)
    assert slot.checkout == tmp_path and slot.kubeconfig is None
    assert slot.setup_cmd == "make cluster-up"


def test_slot_one_refuses_a_slot_worktree(tmp_path):
    (tmp_path / ".env.cluster").write_text("VERDICT_CLUSTER=verdict-2\n")
    with pytest.raises(SlotError, match="main checkout"):
        slots.resolve(1, tmp_path, tmp_path / "main")


def test_extra_slot_resolves_from_env_cluster(tmp_path):
    wt, kc = _make_slot(tmp_path, 2)
    slot = slots.resolve(2, tmp_path / "elsewhere", tmp_path)
    assert slot == Slot(2, wt, kc)


def test_missing_slot_names_the_exact_make_command(tmp_path):
    with pytest.raises(SlotError) as err:
        slots.resolve(3, tmp_path, tmp_path)
    assert "slot 3 is not set up" in str(err.value)
    assert str(err.value).endswith("Run: make cluster-slot N=3")


def test_wrong_cluster_in_env_cluster(tmp_path):
    _make_slot(tmp_path, 2, cluster_name="verdict-5")
    with pytest.raises(SlotError, match="make cluster-slot-down N=2 && make cluster-slot N=2"):
        slots.resolve(2, tmp_path, tmp_path)


def test_resolve_all_collects_problems_without_raising(tmp_path):
    _make_slot(tmp_path, 2)
    found, problems = slots.resolve_all([1, 2, 3], tmp_path, tmp_path)
    assert sorted(found) == [1, 2]
    assert list(problems) == [3] and "make cluster-slot N=3" in problems[3]


def test_slot_env_keeps_only_this_slots_settings(tmp_path):
    base = {
        "PATH": "/bin",
        "SIE_API_KEY": "x",
        "VERDICT_CLUSTER": "verdict",
        "VERDICT_CLUSTER_LOCK": "/tmp/verdict-cluster.lock",
        "VERDICT_CLUSTER_LOCK_HELD": "1",
        "KUBECONFIG": "/home/me/.kube/config",
        "MAKEFLAGS": "-j",
        "VIRTUAL_ENV": "/main/.venv",
        "INCIDENT_WEBHOOK_PORT": "9095",
    }
    env = slots.slot_env(Slot(3, tmp_path, tmp_path / "kc.yaml"), base)
    assert env["VERDICT_CLUSTER"] == "verdict-3"
    assert env["VERDICT_PORT_OFFSET"] == "200"
    assert env["KUBECONFIG"] == str(tmp_path / "kc.yaml")
    for gone in ("VERDICT_CLUSTER_LOCK", "VERDICT_CLUSTER_LOCK_HELD", "MAKEFLAGS", "VIRTUAL_ENV"):
        assert gone not in env
    assert "INCIDENT_WEBHOOK_PORT" not in env
    assert env["PATH"] == "/bin" and env["SIE_API_KEY"] == "x"
    one = slots.slot_env(Slot(1, tmp_path, None), base)
    assert one["KUBECONFIG"] == "/home/me/.kube/config"  # slot 1 keeps the caller's
    assert one["VERDICT_CLUSTER"] == "verdict" and one["VERDICT_PORT_OFFSET"] == "0"


def _runner(results):
    calls = []

    def run(cmd, timeout=30, env=None, cwd=None):
        calls.append(tuple(cmd))
        for prefix, result in results.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                return result
        return sh.Result(1, "", "unexpected")

    run.calls = calls
    return run


def test_readiness_cluster_down_names_cluster_slot(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, "PROBE_RETRY_AFTER_S", 0.0)
    wt, kc = _make_slot(tmp_path, 2)
    slot = slots.resolve(2, tmp_path, tmp_path)
    run = _runner({("docker", "inspect"): sh.Result(1, "", "No such object")})
    problems = slots.readiness_problems(slot, True, runner=run, probe=lambda url: True)
    assert problems == [
        "slot 2: cluster verdict-2 is not running. Run: make cluster-slot N=2",
    ]
    assert len(run.calls) == 2  # probed twice before giving up
    assert run.calls[0][-1] == "verdict-2-control-plane"


def test_readiness_receiver_down_names_its_command(tmp_path):
    wt, _ = _make_slot(tmp_path, 3)
    slot = slots.resolve(3, tmp_path, tmp_path)
    run = _runner({("docker", "inspect"): sh.Result(0, "true\n", "")})
    seen = []
    problems = slots.readiness_problems(
        slot, True, runner=run, probe=lambda url: seen.append(url) or False
    )
    assert seen == ["http://127.0.0.1:9295/healthz"]
    assert problems == [
        f"slot 3: incident receiver on :9295 is down. Run: (cd {wt} && make incident-receiver-bg)"
    ]
    assert slots.readiness_problems(slot, False, runner=run, probe=lambda url: False) == []


def test_readiness_missing_kubeconfig(tmp_path):
    _make_slot(tmp_path, 2, kubeconfig=False)
    slot = slots.resolve(2, tmp_path, tmp_path)
    run = _runner({("docker", "inspect"): sh.Result(0, "true", "")})
    problems = slots.readiness_problems(slot, False, runner=run, probe=lambda url: True)
    assert len(problems) == 1 and "kubeconfig" in problems[0]
    assert problems[0].endswith("Run: make cluster-slot N=2")


def test_slot_one_receiver_fix_is_plain_make():
    assert slots.receiver_fix(Slot(1, None, None)) == "make incident-receiver-bg"


def test_code_behind_warns_with_the_merge_command(tmp_path):
    wt, _ = _make_slot(tmp_path, 2)
    slot = slots.resolve(2, tmp_path, tmp_path)
    sha = "abcdef1234567890"
    behind = _runner(
        {
            ("git", "-C", str(tmp_path), "rev-parse"): sh.Result(0, sha + "\n", ""),
            ("git", "-C", str(wt), "merge-base"): sh.Result(1, "", ""),
        }
    )
    warning = slots.code_behind(slot, tmp_path, runner=behind)
    assert warning and f"git -C {wt} merge abcdef1" in warning
    current = _runner(
        {
            ("git", "-C", str(tmp_path), "rev-parse"): sh.Result(0, sha, ""),
            ("git", "-C", str(wt), "merge-base"): sh.Result(0, "", ""),
        }
    )
    assert slots.code_behind(slot, tmp_path, runner=current) is None
    assert slots.code_behind(Slot(1, tmp_path, None), tmp_path, runner=behind) is None


def test_main_checkout_falls_back_to_repo_outside_git(tmp_path):
    run = _runner({})
    assert slots.main_checkout(tmp_path, runner=run) == tmp_path
    run = _runner({("git",): sh.Result(0, f"{tmp_path}/main/.git\n", "")})
    assert slots.main_checkout(tmp_path / "wt", runner=run) == tmp_path / "main"


def test_audit_dir_is_kept_for_slot_one_only(tmp_path):
    base = {"VERDICT_AUDIT_DIR": "/custom/audit"}
    assert slots.slot_env(Slot(1, tmp_path, None), base)["VERDICT_AUDIT_DIR"] == "/custom/audit"
    for n in (2, 3):
        assert "VERDICT_AUDIT_DIR" not in slots.slot_env(Slot(n, tmp_path, tmp_path / "k"), base)
    assert "VERDICT_AUDIT_DIR" not in slots.slot_env(Slot(1, tmp_path, None), {})


def test_dirty_tracked_files_make_a_slot_not_ready(tmp_path):
    slot = Slot(2, tmp_path, None)
    dirty = _runner({("git",): sh.Result(0, " M platform/manifests/a.yaml\nM  faults/x.py\n", "")})
    problem = slots.dirty_problem(slot, runner=dirty)
    assert "platform/manifests/a.yaml" in problem and "faults/x.py" in problem
    assert problem.endswith(f"git -C {tmp_path} stash")
    assert dirty.calls[0][-3:] == ("status", "--porcelain", "--untracked-files=no")
    clean = _runner({("git",): sh.Result(0, "", "")})
    assert slots.dirty_problem(slot, runner=clean) is None
    assert slots.dirty_problem(slot, runner=_runner({})) is None  # not a git checkout


def test_dirty_problem_on_a_real_repo(tmp_path):
    import subprocess

    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "tracked.txt").write_text("a\n")
    git("add", "tracked.txt")
    git("commit", "-qm", "init")
    (tmp_path / "untracked.txt").write_text("u\n")
    slot = Slot(1, tmp_path, None)
    assert slots.dirty_problem(slot) is None  # untracked files do not count
    (tmp_path / "tracked.txt").write_text("b\n")
    assert "tracked.txt" in slots.dirty_problem(slot)


def test_cluster_probe_retries_once_when_docker_is_busy(tmp_path):
    slot = Slot(2, tmp_path, None)
    answers = iter(
        [sh.Result(1, "", "Cannot connect to the Docker daemon"), sh.Result(0, "true\n", "")]
    )
    calls = []

    def run(cmd, timeout=30, env=None, cwd=None):
        calls.append(cmd)
        return next(answers)

    slept = []
    assert slots.cluster_running(slot, runner=run, sleep=slept.append)
    assert len(calls) == 2 and slept == [slots.PROBE_RETRY_AFTER_S]
    # a clear "not running" answer is not retried
    assert not slots.cluster_running(
        slot, runner=lambda *a, **k: sh.Result(0, "false\n", ""), sleep=slept.append
    )
    assert len(slept) == 1

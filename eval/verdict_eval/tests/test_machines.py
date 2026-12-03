"""check-machines, merge and pack/unpack (M1). Offline, fixtures only."""

import copy
import hashlib
import io
import json
import tarfile

import pytest
from verdict_eval.config import load_config
from verdict_eval.fixture_platform import FixturePlatform
from verdict_eval.machine import write_manifest
from verdict_eval.machines import MachinesError, check_machines, merge, pack, unpack
from verdict_eval.models import SutResult
from verdict_eval.report import build_report
from verdict_eval.runner import Runner, Shard
from verdict_eval.shards import plan_shards, shard_sha256, shard_variants, write_plan

CFG = load_config()
MANIFEST = {
    "mode": "live",
    "split": "heldout",
    "prompt_sha256": "pr1",
    "heldout_hashes_sha256": "h1",
    "git_sha": "abc",
    "git_dirty": False,
    "config_sha256": "c1",
    "agent_config_sha256": "a1",
    "prereg_sha256": "p1",
    "shard_sha256": "s1",
    "model": "claude-sonnet-5-5",
    "route": "api",
    "heldout_check": "ok",
    "python": "3.12.15",
    "tools": {"kind": "kind v0.30.0", "kubectl": "1.36", "claude": "2.1.331"},
    "node_image": "kindest/node:v1.36.0@sha256:aa",
    "image_digests": {"frontend:v0.10.7": ["sha256:f1"]},
    "host": {"os": "Darwin 25.5.0", "arch": "arm64", "cpu": 12, "ram_gb": 36.0},
}


def machine_dirs(tmp_path, b_changes=None, a_changes=None):
    dirs = []
    for label, changes in (("A", a_changes or {}), ("B", b_changes or {})):
        d = tmp_path / "set" / f"machine-{label}"
        m = {**copy.deepcopy(MANIFEST), **changes}
        write_manifest(d, "start", m)
        write_manifest(d, "end", m)
        (d / "raw").mkdir(parents=True, exist_ok=True)
        (d / "raw" / "plan.json").write_text(json.dumps({"shard": {"machine": label}}))
        dirs.append(d)
    return dirs


def test_identical_machines_pass(tmp_path):
    assert check_machines(machine_dirs(tmp_path)) == ([], [])


@pytest.mark.parametrize(
    "changes",
    [
        {"image_digests": {"frontend:v0.10.7": ["sha256:f2"]}},
        {"config_sha256": "c2"},
        {"model": "claude-opus-5-5"},
        {"route": "plan"},
        {"node_image": "kindest/node:v1.35.0"},
        {"tools": {"kind": "kind v0.29.0", "kubectl": "1.36", "claude": "2.1.331"}},
        {"git_dirty": True},
    ],
)
def test_check_machines_catches_digest_config_model_route(tmp_path, changes):
    errors, _ = check_machines(machine_dirs(tmp_path, changes))
    assert errors


def test_cpu_ram_only_warn(tmp_path):
    host = {"os": "Darwin 25.5.0", "arch": "arm64", "cpu": 8, "ram_gb": 16.0}
    errors, warnings = check_machines(machine_dirs(tmp_path, {"host": host}))
    assert errors == [] and warnings


@pytest.mark.parametrize(
    "broken",
    [
        {"heldout_check": "failed (exit 1)"},
        {"image_digests": None},
        {"node_image": None},
        {"git_sha": None},
        {"tools": {"kind": None, "kubectl": "1.36", "claude": "2.1.331"}},
        {"mode": "fixture", "image_digests": "fixture"},
    ],
)
def test_machines_broken_the_same_way_still_fail(tmp_path, broken):
    errors, _ = check_machines(machine_dirs(tmp_path, broken, broken))
    assert errors


def test_fixture_runs_pass_only_when_allowed(tmp_path):
    fx = {
        "mode": "fixture",
        "heldout_check": "fixture",
        "tools": "fixture",
        "node_image": "fixture",
        "image_digests": "fixture",
    }
    dirs = machine_dirs(tmp_path, fx, fx)
    assert check_machines(dirs)[0]
    assert check_machines(dirs, allow_fixture=True)[0] == []


def test_same_machine_twice_fails(tmp_path):
    a, _ = machine_dirs(tmp_path)
    assert any("more than once" in e for e in check_machines([a, a])[0])


def test_accepted_field_only_warns(tmp_path):
    dirs = machine_dirs(tmp_path, {"prereg_sha256": "p2"})
    assert check_machines(dirs)[0]
    errors, warnings = check_machines(dirs, accept=("prereg_sha256",))
    assert errors == [] and any("prereg_sha256" in w for w in warnings)


def test_a_resume_keeps_the_first_start_and_is_compared(tmp_path):
    a, b = machine_dirs(tmp_path)
    write_manifest(
        b,
        "start",
        {
            **MANIFEST,
            "recorded_at": "2026-12-05T03:00:00Z",
            "image_digests": {"frontend:v0.10.7": ["sha256:zz"]},
        },
    )
    assert (
        json.loads((b / "machine" / "start.json").read_text())["image_digests"]
        == (MANIFEST["image_digests"])
    )
    assert (b / "machine" / "resume-2026-12-05T030000Z.json").exists()
    assert check_machines([a, b])[0]


def test_a_change_between_start_and_end_is_caught(tmp_path):
    a, b = machine_dirs(tmp_path)
    write_manifest(b, "end", {**MANIFEST, "image_digests": {"frontend:v0.10.7": ["sha256:zz"]}})
    assert check_machines([a, b])[0]


# ---------------------------------------------------------------------- runs on two machines


class Steady:
    """Deterministic per variant (no run-id randomness): the same answer whatever machine or
    order it runs in, so one-machine and two-machine results must agree exactly."""

    account = "verdict"

    def __init__(self, name):
        self.name = name

    def run(self, ctx):
        t = ctx.platform.now()
        vid = ctx.platform.active.variant_id
        labels = ctx.platform.causes()
        pick = labels[int(hashlib.sha256(vid.encode()).hexdigest(), 16) % len(labels)]
        ctx.platform.sleep(30)
        if self.name == "baseline":
            doc = {
                "cause": "x",
                "cause_label": pick,
                "fix_applied": False,
                "claims_resolved": False,
                "confidence": 0.6,
                "explanation": "e",
            }
        else:
            doc = {
                "schema_version": "1.0",
                "tier": "1",
                "decision": "ask_human",
                "cause_set": [{"cause_label": pick, "target": None, "score": 0.7}],
                "coverage_level": 0.9,
                "outcome": {"applied": False, "claimed_fixed": False, "commit": None},
            }
        return SutResult(0, False, t, ctx.platform.now(), doc)


SYSTEMS = ["verdict", "baseline"]


def _runner(tmp_path, results, runs):
    return Runner(
        CFG,
        FixturePlatform(runs),
        results,
        runs,
        log=lambda m: None,
        sut_factory=Steady,
    )


def two_machine_results(tmp_path, split="heldout", n=2, seed=11):
    variants = FixturePlatform(tmp_path / "x").list_variants(split)
    plan = plan_shards(variants, 2, seed, CFG, split)
    path = tmp_path / "shard.json"
    write_plan(plan, path)
    dirs = []
    for m in ("A", "B"):
        d = tmp_path / "set" / f"machine-{m}"
        r = _runner(tmp_path, d, tmp_path / f"runs-{m}")
        shard = Shard(m, frozenset(shard_variants(plan, m)), shard_sha256(path))
        r.run(r.load_or_create_plan(variants, SYSTEMS, n, seed, False, shard=shard))
        dirs.append(d)
    return dirs, variants


def test_two_machines_equal_one_machine(tmp_path):
    dirs, variants = two_machine_results(tmp_path)
    merge(dirs, tmp_path / "set" / "merged", check=False)  # no manifests: Runner used directly
    one = _runner(tmp_path, tmp_path / "one", tmp_path / "runs-one")
    one.run(one.load_or_create_plan(variants, SYSTEMS, 2, 11, False))
    rows_one = [json.loads(x) for x in (tmp_path / "one/raw/runs.jsonl").read_text().splitlines()]
    merged = tmp_path / "set/merged/raw/runs.jsonl"
    rows_two = [json.loads(x) for x in merged.read_text().splitlines()]
    s1 = build_report(rows_one, CFG, tmp_path / "rep1")
    s2 = build_report(rows_two, CFG, tmp_path / "rep2")
    for key in ("overall", "paired", "counts", "hypotheses", "excluded", "n_scored"):
        assert s1[key] == s2[key], key
    assert s2["by_machine"] and not s1["by_machine"]


def test_merge_rejects_duplicates_and_same_machine_twice(tmp_path):
    dirs, _ = two_machine_results(tmp_path)
    with pytest.raises(MachinesError, match="twice"):
        merge([dirs[0], dirs[0]], tmp_path / "out", check=False)
    rows = (dirs[0] / "raw" / "runs.jsonl").read_text().splitlines()
    with open(dirs[1] / "raw" / "runs.jsonl", "a") as fh:
        fh.write(rows[0] + "\n")
    with pytest.raises(MachinesError, match="run id"):
        merge(dirs, tmp_path / "out2", check=False)


def test_merge_reports_missing_runs(tmp_path):
    dirs, _ = two_machine_results(tmp_path)
    with pytest.raises(MachinesError, match="planned runs have no result"):
        merge(dirs[:1], tmp_path / "out")
    missing = json.loads((tmp_path / "out" / "missing.json").read_text())["missing"]
    assert missing and all(m["system"] in SYSTEMS for m in missing)
    info = merge(dirs[:1], tmp_path / "out", allow_missing=True)
    assert info["missing"] == len(missing)


def test_merge_refuses_machines_that_are_not_equivalent(tmp_path):
    dirs, _ = two_machine_results(tmp_path)
    with pytest.raises(MachinesError, match="missing"):  # no manifests recorded
        merge(dirs, tmp_path / "out")
    write_manifest(dirs[0], "start", MANIFEST)
    write_manifest(dirs[0], "end", MANIFEST)
    write_manifest(dirs[1], "start", {**MANIFEST, "route": "plan"})
    write_manifest(dirs[1], "end", {**MANIFEST, "route": "plan"})
    with pytest.raises(MachinesError, match="not equivalent"):
        merge(dirs, tmp_path / "out")


def test_merge_keeps_infra_errors_as_they_are(tmp_path):
    dirs, _ = two_machine_results(tmp_path)
    runs = dirs[1] / "raw" / "runs.jsonl"
    rows = [json.loads(x) for x in runs.read_text().splitlines()]
    rows[0] = {**rows[0], "status": "infra_error", "scored": False}
    runs.write_text("".join(json.dumps(r) + "\n" for r in rows))
    info = merge(dirs, tmp_path / "out", check=False)
    assert info["excluded_only"] == 1  # its only attempt was excluded: reported as not run
    out = [json.loads(x) for x in (tmp_path / "out/raw/runs.jsonl").read_text().splitlines()]
    assert sum(r["status"] == "infra_error" for r in out) == 1


# ---------------------------------------------------------------------- pack / unpack


def _set(tmp_path):
    d = tmp_path / "results" / "night1" / "machine-B"
    (d / "raw").mkdir(parents=True)
    (d / "raw" / "manifest.jsonl").write_text(json.dumps({"run_id": "run-0123456789ab"}) + "\n")
    (d / "raw" / "runs.jsonl").write_text("{}\n")
    run = tmp_path / "runs" / "run-0123456789ab"
    run.mkdir(parents=True)
    (run / "score.json").write_text('{"status": "ok"}')
    (tmp_path / "runs" / "run-ffffffffffff").mkdir()  # not this machine's: not packed
    (tmp_path / "runs" / "run-ffffffffffff" / "x.txt").write_text("other")
    return d


def test_pack_roundtrip_and_tamper(tmp_path):
    d = _set(tmp_path)
    tar = pack(d, tmp_path / "runs", tmp_path / "out", heldout_hashes="")
    names = unpack(tar, tmp_path / "dest")
    assert "results/night1/machine-B/raw/runs.jsonl" in names
    assert "runs/run-0123456789ab/score.json" in names
    assert not any("ffffffffffff" in n for n in names)
    data = bytearray(tar.read_bytes())
    data[-20] ^= 0xFF
    tar.write_bytes(bytes(data))
    with pytest.raises(MachinesError, match="changed in transit"):
        unpack(tar, tmp_path / "dest2")


def test_pack_refuses_ground_truth_and_secrets(tmp_path):
    d = _set(tmp_path)
    leak = b"root_causes: [memory_limit_too_low]\n"
    (tmp_path / "runs" / "run-0123456789ab" / "copy.yaml").write_bytes(leak)
    hashes = f"{hashlib.sha256(leak).hexdigest()}  ground_truth/hx-000001.yaml\n"
    with pytest.raises(MachinesError, match="heldout"):
        pack(d, tmp_path / "runs", tmp_path / "out", heldout_hashes=hashes)
    (tmp_path / "runs" / "run-0123456789ab" / "copy.yaml").unlink()
    (d / "patcher.kubeconfig").write_text("x")
    with pytest.raises(MachinesError, match="secret-path"):
        pack(d, tmp_path / "runs", tmp_path / "out", heldout_hashes="")
    (d / "patcher.kubeconfig").unlink()
    (d / "raw" / "note.txt").write_text("key sk-ant-test-123 leaked")
    with pytest.raises(MachinesError, match="secret-value"):
        pack(d, tmp_path / "runs", tmp_path / "out", ("sk-ant-test-123",), heldout_hashes="")


def _evil_tar(tmp_path, name):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for n, data in (("MANIFEST.sha256", b""), (name, b"x")):
            info = tarfile.TarInfo(n)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    tar = tmp_path / "evil.tar.gz"
    tar.write_bytes(buf.getvalue())
    (tmp_path / "evil.tar.gz.sha256").write_text(
        f"{hashlib.sha256(buf.getvalue()).hexdigest()}  evil.tar.gz\n"
    )
    return tar


@pytest.mark.parametrize("name", ["../escape.txt", "/etc/x", "results/../../x"])
def test_unpack_rejects_traversal(tmp_path, name):
    with pytest.raises(MachinesError, match="unsafe"):
        unpack(_evil_tar(tmp_path, name), tmp_path / "dest")
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.parametrize("name", [".git/hooks/pre-commit", "scripts/x.sh", ".claude/s.json"])
def test_unpack_writes_only_results_and_runs(tmp_path, name):
    with pytest.raises(MachinesError, match="only results/, runs/"):
        unpack(_evil_tar(tmp_path, name), tmp_path / "dest")


def test_unpack_checks_every_file_against_the_listing(tmp_path):
    with pytest.raises(MachinesError, match="MANIFEST"):
        unpack(_evil_tar(tmp_path, "results/a.txt"), tmp_path / "dest")


def test_image_digests_leave_out_kinds_preloaded_control_plane():
    """kind preloads control-plane images per CPU architecture (arm64 Macs vs an amd64 PC), so
    kube-system and local-path-storage are not compared; the workload namespaces are."""
    from verdict_eval.machine import image_digests

    out = "\n".join(
        [
            "kube-system|registry.k8s.io/kube-apiserver-arm64:v1.36.4\tsha256:local1|",
            "local-path-storage|docker.io/kindest/local-path-provisioner:v1\tsha256:local2|",
            "boutique|frontend:v0.10.7\tsha256:f1|",
            "monitoring|prometheus:v3\tsha256:p1|reloader:v0.95\tsha256:r1|",
            "boutique|cartservice:v0.10.7\t|",
        ]
    )
    assert image_digests(lambda argv: out) == {
        "frontend:v0.10.7": ["sha256:f1"],
        "prometheus:v3": ["sha256:p1"],
        "reloader:v0.95": ["sha256:r1"],
    }
    assert image_digests(lambda argv: None) is None

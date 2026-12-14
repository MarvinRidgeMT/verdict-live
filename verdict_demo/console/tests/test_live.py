"""Live mode (verdict_demo/console/live.py): discovery, offset streaming, field filtering, HTTP.

Fixture run logs in fixtures/ are cut from docs/examples/live-oom-tier0 and
live-netpol-ask-human (hash chain dropped); no cluster, no network.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from verdict_demo.console import live

HERE = Path(__file__).resolve().parent
CONSOLE = HERE.parent
FIX = HERE / "fixtures"
OOM = (FIX / "runlog-oom.jsonl").read_text().splitlines(keepends=True)
NETPOL = (FIX / "runlog-netpol.jsonl").read_text().splitlines(keepends=True)

# Everything a browser may get for one line. Nothing else (no extra, digests, ids, hashes).
LINE_FIELDS = {"t", "stage", "who", "what", "model", "summary", "tokens", "cost", "ok", "ms"}
SENTINEL = "GROUND-TRUTH-SENTINEL-7f3a"


def run_dir(runs: Path, run_id: str, lines: list[str]) -> Path:
    d = runs / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "runlog.jsonl").write_text("".join(lines))
    return d


def append(d: Path, lines: list[str]) -> None:
    with (d / "runlog.jsonl").open("a") as f:
        f.write("".join(lines))


@pytest.fixture
def slots(tmp_path, monkeypatch):
    """Three slot roots, wired through VERDICT_LIVE_ROOTS."""
    roots = [tmp_path / f"cluster-{n}" / "runs" for n in (1, 2, 3)]
    for r in roots:
        r.mkdir(parents=True)
    monkeypatch.setenv("VERDICT_LIVE_ROOTS", os.pathsep.join(str(r) for r in roots))
    return roots


def snap(lv: live.Live, offsets: dict | None = None) -> dict:
    out = lv.snapshot(offsets or {})
    json.dumps(out)  # must be plain JSON
    return out


# ---------- discovery ----------
def test_zero_runs_is_an_empty_list_with_the_start_command(slots):
    out = snap(live.Live())
    assert out["runs"] == []
    assert out["start"] == "make demo-live"


def test_roots_default_to_main_checkout_and_cluster_slot_worktrees(tmp_path, monkeypatch):
    monkeypatch.delenv("VERDICT_LIVE_ROOTS", raising=False)
    main = tmp_path / "main"
    (main / "runs").mkdir(parents=True)
    for n in (2, 3):
        (main / ".claude" / "worktrees" / f"cluster-{n}" / "runs").mkdir(parents=True)
    (main / ".claude" / "worktrees" / "agent-x" / "runs").mkdir(parents=True)  # not a slot
    (main / ".claude" / "worktrees" / "cluster-4").mkdir(parents=True)  # no runs/ yet
    got = live.roots(main)
    assert got == [
        (1, main / "runs"),
        (2, main / ".claude" / "worktrees" / "cluster-2" / "runs"),
        (3, main / ".claude" / "worktrees" / "cluster-3" / "runs"),
    ]
    # Run from inside a slot's worktree: its .git file points back at the main checkout.
    wt = main / ".claude" / "worktrees" / "cluster-2"
    (main / ".git" / "worktrees" / "cluster-2").mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'cluster-2'}\n")
    assert live.main_checkout(wt) == main
    assert live.roots(wt) == got


def test_discovery_one_card_per_slot_skips_non_runs_old_and_baseline(slots):
    now = time.time()
    a = run_dir(slots[0], "run-aaaaaaaaaaa1", OOM[:5])
    run_dir(slots[1], "run-bbbbbbbbbbb2", NETPOL[:5])
    run_dir(slots[0], "_demo", OOM)  # demo scratch folder, not a run
    (slots[0] / "run-cccccccccc03").mkdir()  # no runlog yet
    old = run_dir(slots[2], "run-ddddddddddd4", OOM)
    os.utime(old / "runlog.jsonl", (now - live.WINDOW_S - 60,) * 2)
    base = json.loads(OOM[1])
    base.update(component="baseline", tier="baseline")
    run_dir(slots[2], "run-eeeeeeeeeee5", [OOM[0], json.dumps(base) + "\n"])
    older = run_dir(slots[0], "run-fffffffffff6", OOM)  # an earlier run in slot 1
    os.utime(older / "runlog.jsonl", (now - 600,) * 2)
    os.utime(a / "runlog.jsonl", (now - 5,) * 2)

    runs = snap(live.Live())["runs"]
    assert [(r["slot"], r["id"]) for r in runs] == [
        (1, "run-fffffffffff6"),  # fills the third place, after the newest of each slot
        (1, "run-aaaaaaaaaaa1"),
        (2, "run-bbbbbbbbbbb2"),
    ]
    assert len(runs) == live.MAX_CASES


def test_a_run_dir_that_appears_late_is_picked_up(slots):
    lv = live.Live()
    assert snap(lv)["runs"] == []
    d = slots[2] / "run-0123456789ab"
    d.mkdir()
    assert snap(lv)["runs"] == []  # folder, no log yet
    (d / "runlog.jsonl").write_text(OOM[0])
    (r,) = snap(lv)["runs"]
    assert (r["slot"], r["status"], r["total"]) == (3, "running", 1)


# ---------- offsets ----------
def test_lines_stream_from_offsets_and_half_written_lines_wait(slots):
    d = run_dir(slots[0], "run-0123456789ab", OOM[:3])
    lv = live.Live()
    (r,) = snap(lv)["runs"]
    assert (r["from"], r["next"], r["total"]) == (0, 3, 3)
    assert r["lines"][0]["summary"] == "Test harness injects the fault"

    with (d / "runlog.jsonl").open("a") as f:
        f.write(OOM[3] + OOM[4][:40])  # one whole line and half of the next
    (r,) = snap(lv, {"run-0123456789ab": 3})["runs"]
    assert (r["from"], r["next"], r["total"]) == (3, 4, 4)
    assert len(r["lines"]) == 1

    with (d / "runlog.jsonl").open("a") as f:
        f.write(OOM[4][40:])
    (r,) = snap(lv, {"run-0123456789ab": 4})["runs"]
    assert (r["from"], r["next"]) == (4, 5)
    assert r["lines"][0]["who"] == "sie.decide"

    (r,) = snap(lv, {"run-0123456789ab": 5})["runs"]
    assert r["lines"] == [] and r["next"] == 5  # nothing new

    (r,) = snap(lv)["runs"]  # a page opened later starts from the beginning
    assert (r["from"], r["next"]) == (0, 5)


def test_long_backlogs_come_in_pages(slots, monkeypatch):
    monkeypatch.setattr(live, "MAX_LINES", 10)
    run_dir(slots[0], "run-0123456789ab", OOM)
    lv = live.Live()
    got, n = [], 0
    for _ in range(10):
        (r,) = snap(lv, {"run-0123456789ab": n})["runs"]
        got += r["lines"]
        n = r["next"]
        if n == r["total"]:
            break
    assert n == r["total"] == len(got)


def test_a_rewritten_log_starts_over(slots):
    d = run_dir(slots[0], "run-0123456789ab", OOM)
    lv = live.Live()
    snap(lv)
    (d / "runlog.jsonl").write_text(OOM[0])
    (r,) = snap(lv)["runs"]
    assert r["total"] == 1


def test_parse_offsets_ignores_anything_malformed():
    assert live.parse_offsets("run-0123456789ab:12,inc-0123456789ab:3") == {
        "run-0123456789ab": 12,
        "inc-0123456789ab": 3,
    }
    assert live.parse_offsets("../../etc:1,run-0123456789ab:-1,run-x:2,,:") == {}


# ---------- filtering ----------
def test_only_whitelisted_fields_and_no_secrets_or_harness_text(slots):
    planted = []
    for raw in OOM:
        r = json.loads(raw)
        r["extra"] = {"kubeconfig": f"apiVersion: v1 {SENTINEL}", "token": "sk-ant-api03-SECRET"}
        if r["component"] == "platform":
            r["result_summary"] = f"injected fault oom_limit_cut variant b ({SENTINEL})"
        planted.append(json.dumps(r) + "\n")
    rep = json.loads(OOM[0])
    rep.update(component="platform", tool="describe_fault", result_summary=SENTINEL)
    planted.insert(1, json.dumps(rep) + "\n")
    d = run_dir(slots[0], "run-0123456789ab", planted)
    for name in ("score.json", "timeline.json", "snapshot.json", "verify_eval.json"):
        (d / name).write_text(json.dumps({"fault": SENTINEL, "cause": SENTINEL}))
    (d / "error.txt").write_text(SENTINEL)

    out = snap(live.Live())
    text = json.dumps(out)
    for bad in (SENTINEL, "sk-ant", "kubeconfig", "oom_limit_cut", "args_digest", "evidence_id"):
        assert bad not in text
    (r,) = out["runs"]
    assert r["status"] == "finished"  # score.json exists: the harness is done (never read)
    for line in r["lines"]:
        assert set(line) == LINE_FIELDS
        assert not line["who"].startswith("report.")
    harness = [x for x in r["lines"] if x["stage"] == "harness"]
    assert [x["summary"] for x in harness] == ["Test harness injects the fault"]
    assert set(r) == {
        "id", "slot", "status", "started", "updated", "from", "next", "total", "lines", "case"
    }  # fmt: skip


def test_sie_calls_keep_model_time_and_cost(slots):
    run_dir(slots[0], "run-0123456789ab", OOM)
    (r,) = snap(live.Live())["runs"]
    sie = [x for x in r["lines"] if x["who"].startswith("sie.")]
    assert {x["who"] for x in sie} >= {"sie.decide", "sie.classify", "sie.embed", "sie.rerank"}
    decide = next(x for x in sie if x["who"] == "sie.decide")
    raw = next(json.loads(x) for x in OOM if '"sie.decide"' in x)
    assert decide["model"] == raw["model"]
    assert decide["ms"] == round(raw["latency_ms"])
    assert decide["cost"] == round(raw["cost_usd"], 6) > 0


# ---------- the case the player draws ----------
def test_tier0_run_is_fixed_with_its_cause_and_no_claude(slots):
    d = run_dir(slots[0], "run-0123456789ab", OOM[:9])
    lv = live.Live()
    (r,) = snap(lv)["runs"]
    c = r["case"]
    assert c["live"] is True and r["status"] == "running" and c["outcome"] is None
    assert c["alerts"][0]["name"] == "ContainerOOMKilled"
    assert c["stages"]["evidence"] == "active"

    append(d, OOM[9:])
    (r,) = snap(lv)["runs"]
    c = r["case"]
    assert r["status"] == "finished"
    assert (c["outcome"], c["tier"], c["decision"]) == ("fixed", "0", "fixed")
    assert c["causes"] == [
        {
            "label": "oom_raise_limit",
            "target": "Deployment/cartservice",
            "score": None,
            "in_set": True,
        }
    ]
    assert c["gate"]["decision"] == "allow"
    assert c["approval"] == {"approved": True, "by": "policy:auto-approve-if-gate-passes"}
    assert c["verify"]["pass"] is True
    assert c["claude_tokens"] == 0
    assert set(c["stages"].values()) == {"done", "end"} and c["stages"]["verify"] == "end"
    assert 0 < c["cost"] < 0.01


PROVISIONAL = {
    "schema_version": "0.1",
    "decision": "ask_human",
    "tier": "1",
    "cause_set": [],
    "error": "run in progress (provisional verdict)",
}


def test_the_agents_provisional_verdict_is_not_read_as_an_answer(slots):
    d = run_dir(slots[0], "run-0123456789ab", OOM[:9])
    (d / "verdict.json").write_text(json.dumps(PROVISIONAL))
    lv = live.Live()
    (r,) = snap(lv)["runs"]
    c = r["case"]
    assert r["status"] == "running" and c["outcome"] is None
    assert c["decision"] is None and c["tier"] != "1"  # not "Claude is investigating"

    append(d, OOM[9:])
    (d / "verdict.json").write_text(
        json.dumps(
            {
                **PROVISIONAL,
                "decision": "fixed",
                "tier": "0",
                "error": None,
                "outcome": {"applied": True},
            }
        )
    )
    (r,) = snap(lv)["runs"]
    assert (r["case"]["outcome"], r["case"]["tier"], r["case"]["decision"]) == (
        "fixed",
        "0",
        "fixed",
    )


def test_verdict_is_final():
    assert live.verdict_is_final(PROVISIONAL) is False
    assert live.verdict_is_final({"decision": "fixed", "outcome": {"applied": True}}) is True
    assert (
        live.verdict_is_final({"decision": "ask_human", "cause_set": [{"cause_label": "x"}]})
        is True
    )
    assert live.verdict_is_final({"decision": "ask_human", "error": "tool failed"}) is True


def test_tier1_blocked_run_reads_the_agents_own_files_only(slots):
    d = run_dir(slots[1], "run-0123456789ab", NETPOL)
    verdict = json.loads(
        (Path(live.REPO) / "docs/examples/live-netpol-ask-human/verdict.json").read_text()
    )
    verdict["error"] = SENTINEL  # not a whitelisted field
    (d / "verdict.json").write_text(json.dumps(verdict))
    (r,) = snap(live.Live())["runs"]
    c = r["case"]
    assert SENTINEL not in json.dumps(r)
    assert (c["outcome"], c["tier"]) == ("blocked", "1")
    assert c["gate"]["decision"] == "block" and c["gate"]["reasons"] == ["not_allowed"]
    assert c["targets"] == ["NetworkPolicy/boutique/productcatalogservice"]
    assert c["causes"][0]["label"] == verdict["cause_set"][0]["cause_label"]
    assert c["claude_tokens"] > 0
    assert c["stages"]["gate"] == "end" and c["stages"]["verify"] == "not_reached"


def test_gate_sending_it_to_a_person_ends_at_the_gate(slots):
    src = Path(live.REPO) / "docs/examples/tier1-adopt-e2e/runlog.jsonl"
    run_dir(slots[0], "run-0123456789ab", src.read_text().splitlines(keepends=True))
    (r,) = snap(live.Live())["runs"]
    c = r["case"]
    assert (c["outcome"], c["decision"]) == ("asked", "ask_human")
    assert c["gate"] == {
        "decision": "ask_human",
        "reasons": ["guard_unavailable"],
        "cluster_unchanged": True,
    }
    assert c["stages"]["gate"] == "end" and c["stages"]["approval"] == "not_reached"


def test_a_run_that_goes_quiet_is_stopped(slots, monkeypatch):
    d = run_dir(slots[0], "run-0123456789ab", OOM[:6])
    past = time.time() - live.STALE_S - 5
    os.utime(d / "runlog.jsonl", (past, past))
    (r,) = snap(live.Live())["runs"]
    assert r["status"] == "stopped"
    assert r["case"]["outcome"] == "asked"
    assert r["case"]["did"] == live.DID["stopped"]


# ---------- over HTTP ----------
@pytest.fixture
def server(slots, monkeypatch):
    monkeypatch.syspath_prepend(str(CONSOLE))
    spec = importlib.util.spec_from_file_location("console_serve", CONSOLE / "serve.py")
    serve = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serve)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield serve, srv.server_address[1]
    srv.shutdown()
    srv.server_close()
    sys.modules.pop("live", None)
    sys.modules.pop("build", None)


def get(port: int, path: str) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path, headers={"Host": "127.0.0.1:8800"})
    resp = conn.getresponse()
    return resp.status, resp.read()


def test_api_live_and_the_live_page(server, slots):
    serve, port = server
    run_dir(slots[0], "run-0123456789ab", OOM[:4])
    status, body = get(port, "/api/live?from=run-0123456789ab:2")
    assert status == 200
    (r,) = json.loads(body)["runs"]
    assert (r["from"], r["next"]) == (2, 4)
    status, body = get(port, "/live")
    assert status == 200 and b'id="live-grid"' in body and b"player.js" in body
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/api/live", headers={"Host": "evil.example:8800"})
    assert conn.getresponse().status == 403

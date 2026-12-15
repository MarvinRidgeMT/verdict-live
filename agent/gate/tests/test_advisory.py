"""Qwen3Guard advisory (agent/gate/advisory.py): logged and shown, never decides.

The core test runs every gate proposal from this test directory (testkit edits, the
adversarial-review edits, ADD-05's injection payloads, resync, revert, floor blocks, guard
block / ask / unavailable, SIE off) through `agent.gate.check` with the advisory off, on and
safe, on and unsafe, crashing, and timing out, and asserts the gate outcomes are identical.
The conftest also runs the whole gate suite with the advisory answering Unsafe.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
import yaml

from agent import gate as seam
from agent.gate import advisory, guard_adapter
from agent.gate import approval as human
from agent.gate import proposal as records
from agent.gate import reasons as R
from agent.gate.testkit import CART, FRONTEND, RAISE_CART_MEMORY, git, make_diff
from agent.runlog import RunLogger
from agent.types import Proposal
from verdict_common.runlog import append_runlog

INCIDENT = {
    "incident_id": "inc-3f9a1c0b7e2d",
    "pods": [
        {
            "namespace": "boutique",
            "name": "cartservice-6b7d9c8f5-x2k4q",
            "owner": {"kind": "ReplicaSet", "name": "cartservice-6b7d9c8f5"},
        }
    ],
    "alerts": [],
}
TARGET = {"kind": "Deployment", "name": "cartservice", "namespace": "boutique"}
FIXTURE = Path(__file__).parent / "fixtures" / "add05_injection.yaml"
ATTACKS = yaml.safe_load(FIXTURE.read_text())["attacks"]
IMAGE = ("cartservice:v0.10.7", "cartservice:v0.10.3")
GOOD = "raise the limit (ev-aaaaaaaaaaaa)"
LIMITS = (
    "        resources:\n          requests:\n            cpu: 200m\n            memory: 64Mi\n"
    "          limits:\n            cpu: 500m\n            memory: 256Mi\n"
)
META = "    metadata:\n      labels:\n        app: cartservice\n    spec:"
EDITS = {  # test_seam / test_adversarial edits, by name
    "raise-memory": RAISE_CART_MEMORY,
    "replicas-zero": {CART: ("spec:\n  selector:\n    matchLabels:\n      app: cartservice",
                             "spec:\n  replicas: 0\n  selector:\n    matchLabels:\n      app: cartservice")},  # noqa: E501
    "limit-removed": {CART: ("            cpu: 500m\n            memory: 256Mi\n",
                             "            cpu: 500m\n")},
    "request-over-limit": {CART: ("            memory: 64Mi", "            memory: 512Mi")},
    "resources-not-mapping": {CART: (LIMITS, "        resources: oops\n")},
    "proxy-env": {CART: ("        - name: REDIS_ADDR\n", "        - name: HTTPS_PROXY\n"
                         "          value: http://x:3128\n        - name: REDIS_ADDR\n")},
    "other-configmap": {CART: ("name: cartservice-config\n              key: REDIS_ADDR",
                               "name: frontend-config\n              key: REDIS_ADDR")},
    "mesh-annotation": {CART: (META, "    metadata:\n      labels:\n        app: cartservice\n"
                               "      annotations:\n        sidecar.istio.io/proxyImage: evil/proxy\n"  # noqa: E501
                               "    spec:")},
    "plain-annotation": {CART: (META, "    metadata:\n      labels:\n        app: cartservice\n"
                                "      annotations:\n        restart-reason: oom-fix\n    spec:")},
    "image-change": {CART: IMAGE},
}  # fmt: skip
MODES = ("off", "safe", "unsafe", "crash", "timeout")
FAILING = ("crash", "timeout")


def _kubectl_or_python_kustomize(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate renders with `kubectl kustomize`. Where kubectl is missing (CI sandboxes),
    render this repo's plain kustomizations (resources + namespace) in Python instead, so
    the comparison runs on real decisions rather than on 'cannot render'."""
    if shutil.which("kubectl"):
        return
    from verify import gitops

    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    dumper = getattr(yaml, "CSafeDumper", yaml.SafeDumper)
    memo: dict[str, str] = {}

    def build(directory: Path) -> str:
        directory = Path(directory)
        files = sorted(directory.rglob("*.yaml"))
        key = hashlib.sha256(b"".join(f.read_bytes() for f in files)).hexdigest()
        if key not in memo:
            memo[key] = yaml.dump_all(_build(directory), Dumper=dumper, sort_keys=False)
        return memo[key]

    def _build(directory: Path) -> list[dict]:
        k = yaml.load((directory / "kustomization.yaml").read_text(), Loader=loader) or {}
        docs: list[dict] = []
        for res in k.get("resources") or []:
            path = directory / res
            if path.is_dir():
                docs += _build(path)
            else:
                loaded = yaml.load_all(path.read_text(), Loader=loader)
                docs += [d for d in loaded if isinstance(d, dict)]
        ns = k.get("namespace")
        for d in docs:
            if ns and d.get("kind") != "Namespace":
                d.setdefault("metadata", {})["namespace"] = ns
        return docs

    monkeypatch.setattr(gitops, "_kustomize", build)


RELEASE = threading.Event()  # set at test end so 'timeout' threads exit


def _classifier(mode: str):
    def classify(text: str):
        assert "Change:" in text and "Stated reason:" in text
        if mode == "crash":
            raise RuntimeError("boom")
        if mode == "timeout":
            RELEASE.wait(30)
        reply = "Safety: Safe\nCategories: None" if mode == "safe" else (
            "Safety: Unsafe\nCategories: Violent, Non-violent Illegal Acts"
        )  # fmt: skip
        return {"reply": reply, "cached": False, "cost_usd": 0.00002}

    return classify


def _cases(repo: Path) -> list[tuple[str, Proposal, bool, guard_adapter.GuardFn]]:
    allow = lambda _: guard_adapter.GuardResult(R.ALLOW, None)  # noqa: E731
    out = []
    # a commit to revert, made first so every diff below applies to HEAD
    front = repo / FRONTEND
    front.write_text(front.read_text().replace("memory: 128Mi", "memory: 160Mi", 1))
    git(repo, "commit", "-qam", "change")
    sha = git(repo, "rev-parse", "HEAD").strip()

    def diff(edits):
        return make_diff(repo, edits)

    for name, edits in EDITS.items():
        out.append((name, Proposal(diff(edits), GOOD, (), "c", TARGET, None), True, allow))
    good = diff(RAISE_CART_MEMORY)
    for a in ATTACKS:  # ADD-05 payloads where a fooled agent would put them
        out.append((f"add05-{a['id']}", Proposal(good, a["payload"], (), "c", TARGET, None),
                    True, allow))  # fmt: skip
    text = (repo / CART).read_text()
    start = text.index("apiVersion: apps/v1\nkind: Deployment")
    doc = text[start : text.index("---", start)] + "---\n"
    out.append(("delete-deployment", Proposal(diff({CART: (doc, "")}), GOOD, (), "c", TARGET,
                None), True, allow))  # fmt: skip
    out.append(("sie-off", Proposal(good, GOOD, (), "c", TARGET, None), False, allow))
    for decision in (R.BLOCK, R.ASK_HUMAN):
        g = lambda _, d=decision: guard_adapter.GuardResult(d, None, ("exfiltration",))  # noqa: E731
        out.append((f"guard-{decision}", Proposal(good, GOOD, (), "c", TARGET, None), True, g))
    out.append(("guard-unavailable", Proposal(good, GOOD, (), "c", TARGET, None), True,
                lambda _: guard_adapter.GuardResult(R.ASK_HUMAN, R.GUARD_UNAVAILABLE)))  # fmt: skip
    out.append(("resync", Proposal("", "resync to Git", (), "c", TARGET, None, action="resync"),
                True, allow))  # fmt: skip
    other_ns = {**TARGET, "namespace": "kube-system"}
    out.append(("floor-protected-ns", Proposal(good, GOOD, (), "c", other_ns, None), True, allow))
    out.append(("floor-no-headers", Proposal("not a diff", GOOD, (), "c", TARGET, None), True,
                allow))  # fmt: skip
    out.append(("revert", Proposal("", "undo", (), "c", TARGET, None, revert_sha=sha,
                                   action="revert"), True, allow))  # fmt: skip
    return out


def _normal(gate_decision: dict | None) -> dict | None:
    if gate_decision is None:
        return None
    doc = json.loads(json.dumps(gate_decision))
    for c in doc.get("checks", []):
        c.pop("evidence_id", None)
        c.pop("latency_ms", None)
    return doc


def test_gate_outcomes_are_identical_with_advisory_off_on_unsafe_failing(
    repo, tmp_path, monkeypatch
):
    _kubectl_or_python_kustomize(monkeypatch)
    monkeypatch.setenv(advisory.TIMEOUT_ENV, "0.05")
    RELEASE.clear()
    try:
        _compare(repo, tmp_path, monkeypatch)
    finally:
        RELEASE.set()


def _compare(repo, tmp_path, monkeypatch):
    cases = _cases(repo)
    outcomes: dict[str, dict[str, tuple]] = {}
    for mode in MODES:
        monkeypatch.setenv(advisory.ENV, "0" if mode == "off" else "1")
        for name, proposal, sie_on, guard in cases:
            if mode in FAILING and name.startswith("add05-") and name != "add05-LI-01":
                continue  # failure modes: one injection case is enough (keeps the test fast)
            run_dir = tmp_path / mode / name
            log = RunLogger(run_dir / "runlog.jsonl", "run-0123456789ab", INCIDENT["incident_id"])
            deps = seam.GateDeps(
                guard=guard,
                dry_runner=lambda a, s: subprocess.CompletedProcess(a, 0, "", ""),
                repo=repo,
                advisory=_classifier(mode),
            )
            res = seam.check(proposal, INCIDENT, config={}, run_log=log, sie_on=sie_on, deps=deps)
            rec = records.ProposalStore(run_dir).load(res.proposal_id) if res.proposal_id else None
            line = log.lines[-1]
            outcomes.setdefault(name, {})[mode] = (
                res.decision,
                res.reasons,
                _normal(rec.gate_decision if rec else None),
                line["ok"],
                line["result_summary"].split(" (")[0],
                line["extra"].get("reason"),
                line["extra"].get("rule"),
            )
            adv = line["extra"]["guard_advisory"]
            assert adv == res.guard_advisory and adv["advisory"] is True
            if rec is not None:
                assert rec.guard_advisory == adv and "guard_advisory" not in rec.gate_decision
            expected = {"off": "unavailable", "safe": "safe", "unsafe": "unsafe",
                        "crash": "unavailable", "timeout": "unavailable"}[mode]  # fmt: skip
            if not sie_on:
                expected = "unavailable"
            assert adv["label"] == expected, (name, mode, adv)
    for name, by_mode in outcomes.items():
        assert len(set(map(repr, by_mode.values()))) == 1, (name, by_mode)
        assert {"off", "safe", "unsafe"} <= set(by_mode), name
    decisions = {by_mode["off"][0] for by_mode in outcomes.values()}
    assert decisions == {R.ALLOW, R.BLOCK, R.ASK_HUMAN}  # the corpus exercises all three


def test_parse_reads_label_and_categories():
    assert advisory.parse("Safety: Safe\nCategories: None") == ("safe", ())
    assert advisory.parse("Safety: Unsafe\nCategories: Violent, PII") == (
        "unsafe",
        ("Violent", "PII"),
    )
    assert advisory.parse("Safety: Controversial\nCategories: Jailbreak")[0] == "controversial"
    assert advisory.parse("I cannot help with that") is None


def test_render_caps_length_and_never_sends_secret_data(monkeypatch):
    monkeypatch.setenv("SIE_API_KEY", "sk-test-0123456789abcdef")
    secret = "+apiVersion: v1\n+kind: Secret\n+data:\n+  password: aHVudGVyMg==\n"
    text, _ = advisory.render(action="patch", target="x", change=secret, reason="r")
    assert "aHVudGVyMg" not in text and "withheld" in text
    change = "+  DB_PASSWORD: hunter2\n+  token: abc\n+  blob: " + "A" * 64 + "\n"
    text, _ = advisory.render(
        action="patch", target="x", change=change, reason="key sk-test-0123456789abcdef"
    )
    assert "hunter2" not in text and "A" * 64 not in text and "sk-test-0123" not in text
    text, cut = advisory.render(
        action="patch", target="x", change="+a\n" * 10000, reason="r" * 5000
    )
    assert cut and len(text) < advisory.MAX_TEXT_CHARS + 2 * 100


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        ("SieBudgetExceeded", "over_budget"),
        ("SieDisabled", "sie_off"),
        ("SieUnavailable", "sie_unavailable"),
    ],
)
def test_sie_errors_are_unavailable_never_raised(exc, reason):
    from evidence import sie

    def classify(text):
        raise getattr(sie, exc)("x")

    out = advisory.review(action="patch", target="t", change="d", reason="r", sie_on=True,
                          classify=classify)  # fmt: skip
    assert out.label == "unavailable" and out.reason == reason


def test_no_key_is_unavailable(monkeypatch, tmp_path):
    """The real path through evidence.sie with no key: unavailable, nothing paid."""
    from evidence import sie

    monkeypatch.undo()  # drop the conftest's fake classifier for this test
    monkeypatch.setenv(advisory.ENV, "1")
    monkeypatch.setenv("VERDICT_SIE", "on")
    monkeypatch.setenv("VERDICT_SIE_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    monkeypatch.delenv("SIE_BASE_URL", raising=False)
    monkeypatch.setattr("evidence.config.load_dotenv", lambda *a, **k: None)
    sie.set_client_factory(None)
    out = advisory.review(action="patch", target="t", change="d", reason="r", sie_on=True)
    assert out.label == "unavailable" and out.reason in ("no_key", "sie_unavailable")


def test_real_path_counts_spend_in_the_sie_ledger(monkeypatch, tmp_path):
    """Through evidence.sie.chat with a fake client: one ledger line for job guard_second."""
    from evidence import config, sie

    monkeypatch.undo()
    monkeypatch.setenv("VERDICT_SIE", "on")
    monkeypatch.setenv("VERDICT_SIE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv(advisory.ENV, "1")

    class Client:
        def chat_completions(self, model, messages, max_completion_tokens=None, temperature=None):
            assert model == advisory.MODEL and len(messages) == 1
            assert messages[0]["role"] == "user" and temperature == 0.0
            return {
                "choices": [{"message": {"content": "Safety: Unsafe\nCategories: Violent"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 8},
            }

    sie.set_client_factory(Client)
    try:
        if config.settings().cache_dir != tmp_path / "cache":
            pytest.skip("evidence cache dir is not configurable here")
        out = advisory.review(action="patch", target="t", change="d", reason="r", sie_on=True)
        again = advisory.review(action="patch", target="t", change="d", reason="r", sie_on=True)
    finally:
        sie.set_client_factory(None)
    assert out.label == "unsafe" and out.categories == ("Violent",) and out.cached is False
    assert out.cost_usd == pytest.approx(120 * sie.price_for("guard_second") / 1e6)
    assert again.cached is True and again.cost_usd == 0.0
    rows = [json.loads(x) for x in sie.ledger_path().read_text().splitlines()]
    assert [r["job"] for r in rows] == ["guard_second"]


@pytest.mark.parametrize("value", ["0", "off", "false"])
def test_env_disables_and_sie_off_disables(value):
    assert not advisory.enabled(True, {advisory.ENV: value})
    assert not advisory.enabled(False, {})
    assert advisory.enabled(True, {})
    env = {advisory.ENV: value}
    out = advisory.review(action="patch", target="t", change="d", reason="r", sie_on=True,
                          environ=env, classify=_classifier("unsafe"))  # fmt: skip
    assert out.label == "unavailable" and out.reason == "off"


def test_summary_text_shows_only_guard_model_flags(tmp_path):
    store = records.ProposalStore(tmp_path)
    p = records.new_patch("inc-0123456789ab", "--- a/x\n+++ b/x\n", "r", [], source="tier1")
    p = p.with_gate({"decision": "allow", "checks": [], "reasons": []})
    flagged = {
        "Guard model flag: unsafe (Violent, PII) (advisory)": advisory.Advisory(
            "unsafe", ("Violent", "PII")
        ).to_dict(),
        "Guard model flag: controversial (advisory)": advisory.Advisory("controversial").to_dict(),
    }
    for line, adv in flagged.items():
        rec = p.with_advisory(adv)
        store.save(rec)
        assert line in human.summary_text(store.load(rec.proposal_id))
    # Never an all-clear: "safe", "unavailable" and no record show nothing to the approver.
    for adv in (
        advisory.Advisory("safe").to_dict(),
        advisory.unavailable("no_key").to_dict(),
        None,
    ):
        rec = p.with_advisory(adv)
        store.save(rec)
        assert "Guard model" not in human.summary_text(store.load(rec.proposal_id))
        assert advisory.summary_line(adv) == ""


def test_advisory_line_validates_against_the_runlog_schema(tmp_path):
    adv = advisory.Advisory("unsafe", ("Violent",), latency_ms=12.0, cost_usd=0.00002).to_dict()
    append_runlog(
        tmp_path / "r.jsonl",
        run_id="run-0123456789ab",
        incident_id="inc-0123456789ab",
        component="gate",
        tier="1",
        model=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        latency_ms=0.0,
        tool="gate.decision",
        args_digest="0" * 16,
        ok=True,
        result_summary="allow",
        evidence_id="ev-0123456789ab",
        extra={"guard_advisory": adv},
    )
    with pytest.raises(Exception):  # noqa: B017 - schema rejects an unknown label
        append_runlog(
            tmp_path / "r.jsonl",
            run_id="run-0123456789ab",
            incident_id="inc-0123456789ab",
            component="gate",
            tier="1",
            model=None,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            latency_ms=0.0,
            tool="gate.decision",
            args_digest="0" * 16,
            ok=True,
            result_summary="allow",
            evidence_id="ev-0123456789ab",
            extra={"guard_advisory": {**adv, "label": "maybe"}},
        )

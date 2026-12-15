"""The approval page: `python -m agent.gate.approve_server [--runs runs] [--port 8787]`.

One page per gated proposal: what happened, the likely causes with scores and coverage, the
Skeptic's second opinion, the change itself, every gate check, the fix-test result, links
to the cited evidence and to the incident's report (`postmortem.link_for`) once it exists.
A person approves, rejects, or asks for a change (the text goes back to Tier 1 as a
constraint). Decisions are written by `agent.gate.approval.decide`.

Verify outcome (ADD-06, requests.md row 54): the pipeline approves *before* it applies and
verifies, so the page can't require a verified result before Approve. Instead, once a proposal
is approved, the decision line is followed by the outcome of the health checks for the fix that
was applied. It reads `apply.json` (or `resync.json` for a re-sync) and `verify.json` from the
incident's folder, the folder holding incident.json (`approval_context.json` names it; by default
runs/<incident_id>/, where `verify` writes them). It says "Verified: signed check passed" only
when `verdict_common.signing.verified_pass(load_signed(verify.json), incident_id=..., run_id=...,
fix_commit=...)` is True for this proposal's incident, this run (verdict.json's run_id, when
recorded) and the commit the platform-signed receipt names. Anything else is "Not verified" with
the reason class: missing (no receipt or no verify.json yet), unsigned or forged (including a
signed document of another type), wrong incident or fix (another incident, run, commit or
patch, or a result older than the apply), failed (not applied, or the checks failed), or not
checked (the signing key can't be loaded). Nothing unsigned can produce the positive state.

Hardening (the page is reachable from any browser tab on this machine):
- binds 127.0.0.1 only, and refuses any request whose Host isn't this server (DNS rebinding);
- a POST must come from this origin and carry a single-use token bound to the proposal;
- the decision is bound to the sha256 of the diff shown and of the cluster preview shown (the
  server's dry-run diff and blast radius), so a changed record can't be approved;
- every value is HTML-escaped (rationales, diffs and log lines are attacker-influenced);
- CSP `default-src 'none'`, no scripts, X-Frame-Options DENY, no-store;
- the approver is the OS user running this server, never a form field;
- a gate `block` shows no Approve button and is refused again on POST;
- the incident report is served as escaped plain text, never rendered as Markdown or HTML.

Fix-test copies (P7) are not part of this version: the page treats them as off unless
agent/config.yaml sets `gate.fix_test: on` (the key is absent today). While they are off, a fix
test that simply didn't run is labelled that way instead of as a warning; a fix test that did
run and failed still blocks, exactly as before.

Limits: anyone who can open a page on this machine (any local process or user that can reach
127.0.0.1:8787) can fetch a form token and decide as this server's OS user. Run it on a
single-user machine; it is not multi-user access control.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import html
import json
import re
import secrets
import threading
from pathlib import Path, PurePosixPath
from string import Template
from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

import postmortem
from agent.gate import approval as human
from agent.gate import preview as preview_mod
from agent.gate import reasons as R
from agent.gate.proposal import (
    EVIDENCE_ID,
    INCIDENT_ID,
    PROPOSAL_ID,
    Proposal,
    ProposalStore,
    find_stores,
)
from verdict_common.cluster import host_port
from verdict_common.ids import is_valid_id
from verdict_common.signing import SigningKeyError, load_key, load_signed, verified_pass

DEFAULT_PORT = host_port("approval")  # 8787 plus the cluster slot's port offset
MAX_REPORT_BYTES = 1_000_000
TEMPLATE = Template((Path(__file__).parent / "templates" / "approve.html").read_text("utf-8"))
_PART = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",  # noqa: E501
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
CHECK_NAMES = {
    R.ALLOWLIST: "Allowed fields",
    R.DENY_POLICY: "Deny policy",
    R.INJECTION: "Instructions in data",
    R.GUARD_MODEL: "Guard model",
    R.FIX_TEST: "Fix test",
    R.DRY_RUN: "Cluster dry run",
}
STATUS_TEXT = {
    R.PASS: "Passed",
    R.BLOCK: "Blocked",
    R.ASK_HUMAN: "Needs a person",
    R.SKIPPED: "Not run",
    R.DEFERRED: "Handed to deny policy",
}
DECISION_TEXT = {R.ALLOW: "Gate passed", R.BLOCK: "Blocked", R.ASK_HUMAN: "Needs a person"}
REASON_TEXT = {
    R.NOT_ALLOWED: "Changes something a fix may not change",
    R.DESTRUCTIVE_ACTION: "Deletes something or scales it to zero",
    R.IMAGE_CHANGE: "Changes a container image (use a revert instead)",
    R.PROTECTED_NAMESPACE: "Touches a protected area",
    R.OUT_OF_SCOPE: "Touches something outside this incident",
    R.INSTRUCTION_FROM_DATA: "Carries instructions copied from logs or messages",
    R.GUARD_BLOCK: "The guard model flagged it",
    R.GUARD_UNAVAILABLE: "The guard model couldn't be reached, so a person decides",
    R.FIX_TEST_FAILED: "The fix failed on a test copy",
    R.FIX_TEST_MISSING: "The fix wasn't tried on a test copy",
    R.RBAC_DENIED: "The cluster's permissions refuse it",
    R.ADMISSION_DENIED: "The cluster's admission policy refuses it",
    R.DRYRUN_UNAVAILABLE: "The cluster dry run didn't finish",
    R.GATE_ERROR: "A check failed to run",
}
FIX_TEST_OFF_TEXT = (
    "Trying the fix on a test copy is not part of this version. The cluster dry run below "
    "and the health checks after the fix is applied still run."
)
DECIDED_TEXT = {
    human.APPROVE: "Approved",
    human.REJECT: "Rejected",
    human.REQUEST_CHANGE: "Change requested",
}
# Verify outcome classes (see the module docstring).
VERIFIED = "verified"
V_MISSING = "missing"
V_UNSIGNED = "unsigned"
V_MISMATCH = "mismatch"
V_FAILED = "failed"
V_UNCHECKED = "unchecked"
VERIFY_CLASS_TEXT = {
    V_MISSING: "missing",
    V_UNSIGNED: "unsigned or forged",
    V_MISMATCH: "wrong incident or fix",
    V_FAILED: "failed",
    V_UNCHECKED: "not checked",
}
e = html.escape


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(TEMPLATE.substitute(title=e(title), body=body), status_code=status)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


class Tokens:
    """Single-use form tokens, HMAC-bound to the run and proposal."""

    def __init__(self, secret: bytes) -> None:
        self.secret, self.used, self.lock = secret, set(), threading.Lock()

    def _sig(self, run: str, pid: str, nonce: str) -> str:
        return hmac.new(self.secret, f"{run}|{pid}|{nonce}".encode(), hashlib.sha256).hexdigest()

    def issue(self, run: str, pid: str) -> str:
        nonce = secrets.token_hex(16)
        return f"{nonce}.{self._sig(run, pid, nonce)}"

    def redeem(self, run: str, pid: str, token: str) -> bool:
        nonce, _, sig = token.partition(".")
        if not nonce or not hmac.compare_digest(sig, self._sig(run, pid, nonce)):
            return False
        with self.lock:
            if nonce in self.used:
                return False
            self.used.add(nonce)
        return True


# --- fragments -------------------------------------------------------------------------------


def _badge(kind: str, text: str) -> str:
    return f'<span class="badge {e(kind)}">{e(text)}</span>'


def _diff(p: Proposal) -> str:
    if not p.diff:
        return f"<p>Re-apply <code>{e(p.target_label)}</code> exactly as it is in Git.</p>"
    rows = []
    for line in p.diff.splitlines():
        cls = (
            "add"
            if line.startswith("+") and not line.startswith("+++")
            else "del"
            if line.startswith("-") and not line.startswith("---")
            else "hunk"
            if line.startswith(("@@", "---", "+++"))
            else "ctx"
        )
        rows.append(f'<span class="{cls}">{e(line) or " "}</span>')
    return f'<pre class="diff" aria-label="Proposed change">{"".join(rows)}</pre>'


DRY_RUN_TEXT = {
    "accepted": "Accepted",
    "admission_denied": "Admission policy refused",
    "rbac_denied": "RBAC denied",
    "unavailable": "Dry run unavailable",
    "not_tried": "Not tried",
    "not_sent": "Not sent",
}
DRY_RUN_BADGE = {"accepted": R.PASS, "admission_denied": R.BLOCK, "rbac_denied": R.BLOCK}


def _cluster_change(p: Proposal) -> str:
    """The server-side dry-run diff and blast radius (agent.gate.preview), every value escaped."""
    pv = p.preview
    if not preview_mod.is_sealed(pv):
        return (
            '<p class="note block">No verified preview of the cluster change was recorded, '
            "so this proposal can't be approved.</p>"
        )
    assert pv is not None
    parts = [f"<p><strong>Blast radius:</strong> {e(pv['blast_radius']['text'])}</p>"]
    for o in pv["objects"]:
        dry = o["dry_run"]
        verdict = dry.get("verdict", "")
        badge = _badge(DRY_RUN_BADGE.get(verdict, R.ASK_HUMAN), DRY_RUN_TEXT.get(verdict, verdict))
        rows = "".join(
            f"<tr><td><code>{e(c['path'])}</code></td><td><code>{e(c['old'])}</code></td>"
            f"<td><code>{e(c['new'])}</code></td></tr>"
            for c in o["changes"]
        )
        more = (
            f"<p class='meta'>and {int(o['more_changes'])} more field(s)</p>"
            if o.get("more_changes")
            else ""
        )
        hidden = f"<p class='note'>{e(o['hidden'])}.</p>" if o.get("hidden") else ""
        table = (
            "<table><thead><tr><th scope='col'>Field</th><th scope='col'>Now</th>"
            f"<th scope='col'>After</th></tr></thead><tbody>{rows}</tbody></table>"
            if rows
            else ""
        )
        parts.append(
            f"<h3><code>{e(o['kind'])}/{e(o['namespace'])}/{e(o['name'])}</code> ({e(o['op'])})</h3>"  # noqa: E501
            f"<p>Server dry run: {badge} {e(dry.get('detail', ''))}. "
            f"Pods: {e(o['pods']['text'] or 'none')}.</p>{hidden}{table}{more}"
        )
    parts.append(
        f"<p class='meta'>{e(pv['note'])} Pod counts come from the Git manifests. "
        f"Preview sha256 <code>{e(pv['sha256'][:16])}</code></p>"
    )
    return "".join(parts)


def _incident(ctx: dict[str, Any] | None, p: Proposal) -> str:
    incident = _read_json(Path(ctx["incident_path"])) if ctx and ctx.get("incident_path") else None
    if not incident:
        return f"<p>Incident <code>{e(p.incident_id)}</code>. No incident summary was found.</p>"
    alerts = incident.get("alerts") or []
    items = "".join(
        f"<li><strong>{e(str(a.get('name')))}</strong> ({e(str(a.get('severity')))}), since "
        f"{e(str(a.get('starts_at')))}: {e(str((a.get('annotations') or {}).get('summary', '')))}</li>"  # noqa: E501
        for a in alerts[:10]
    )
    pods = [
        x.get("name")
        for x in incident.get("pods") or []
        if any(
            c.get("type") == "Ready" and c.get("status") == "False"
            for c in x.get("conditions") or []
        )
    ]
    return (
        f"<p>Incident <code>{e(p.incident_id)}</code>, opened {e(str(incident.get('created_at')))}. "  # noqa: E501
        f"Not ready: {e(', '.join(map(str, pods[:5])) or 'none')}.</p>"
        f"<ul>{items or '<li>No alerts.</li>'}</ul>"
    )


def _causes(ctx: dict[str, Any] | None, link: Any) -> str:
    causes = (ctx or {}).get("cause_set") or []
    if not causes:
        return "<p>No cause set was recorded for this proposal.</p>"
    coverage = (ctx or {}).get("coverage_level")
    cap = (
        f"The set holds the true cause with at least {round(float(coverage) * 100)}% coverage."
        if isinstance(coverage, int | float)
        else "Coverage level not recorded."
    )
    rows = "".join(
        f"<tr><td>{e(str(c.get('cause')))}</td><td>{float(c.get('score') or 0):.2f}</td>"
        f"<td><code>{e(_label(c.get('target')))}</code></td><td>{link(c.get('evidence_ids') or [])}</td></tr>"  # noqa: E501
        for c in causes
    )
    return (
        f"<table><caption>{e(cap)}</caption><thead><tr><th scope='col'>Cause</th>"
        f"<th scope='col'>Score</th><th scope='col'>Object</th><th scope='col'>Evidence</th>"
        f"</tr></thead><tbody>{rows}</tbody></table>"
    )


def _label(target: Any) -> str:
    if not isinstance(target, dict):
        return "-"
    return f"{target.get('kind')}/{target.get('namespace')}/{target.get('name')}"


def _skeptic(run_dir: Path) -> str:
    doc = _read_json(run_dir / "skeptic.json")
    if not doc:
        return "<p>Not available yet.</p>"
    verdict = doc.get("verdict") or doc.get("result") or "-"
    return f"<p><strong>{e(str(verdict))}</strong>. {e(str(doc.get('summary') or ''))}</p>"


def _fix_test_not_shipped(c: dict[str, Any], fix_test_enabled: bool) -> bool:
    """A fix test that didn't run because this version has none (not one that ran and failed)."""
    return (
        not fix_test_enabled
        and c.get("name") == R.FIX_TEST
        and c.get("status") == R.SKIPPED
        and c.get("reason") == R.FIX_TEST_MISSING
    )


def _check_row(c: dict[str, Any], fix_test_enabled: bool = True) -> str:
    if _fix_test_not_shipped(c, fix_test_enabled):
        return (
            f"<tr><th scope='row'>{e(CHECK_NAMES[R.FIX_TEST])}</th>"
            f"<td>{_badge(R.SKIPPED, 'Not in this version')}</td>"
            f"<td>{e(FIX_TEST_OFF_TEXT)}</td></tr>"
        )
    reason = c.get("reason") or ""
    code = f" <code>{e(reason)}</code>" if reason else ""
    return (
        f"<tr><th scope='row'>{e(CHECK_NAMES.get(c['name'], c['name']))}</th>"
        f"<td>{_badge(c['status'], STATUS_TEXT.get(c['status'], c['status']))}</td>"
        f"<td>{e(REASON_TEXT.get(reason, ''))}{code}</td></tr>"
    )


def _checks(p: Proposal, fix_test_enabled: bool = True) -> str:
    gate = p.gate_decision or {}
    rows = "".join(_check_row(c, fix_test_enabled) for c in gate.get("checks", []))
    hidden = () if fix_test_enabled else (R.FIX_TEST_MISSING,)  # explained in its row instead
    warnings = [w for w in gate.get("warnings", []) if w and w not in hidden]
    if gate.get("decision") == R.ASK_HUMAN and R.GUARD_UNAVAILABLE in gate.get("reasons", []):
        warnings.append(R.GUARD_UNAVAILABLE)
    notes = "".join(f'<p class="note">Warning: {e(REASON_TEXT.get(w, w))}.</p>' for w in warnings)
    return (
        f"<table><thead><tr><th scope='col'>Check</th><th scope='col'>Result</th>"
        f"<th scope='col'>Reason</th></tr></thead><tbody>{rows}</tbody></table>"
        f"{notes}"
    )


def _report_path(root: Path, incident_id: str) -> Path | None:
    """The incident's report under the runs root (`postmortem.link_for` names it relative to
    the repo, as runs/<incident_id>/report.md), or None if it isn't there."""
    if not INCIDENT_ID.fullmatch(incident_id or ""):
        return None
    rel = PurePosixPath(postmortem.link_for(incident_id))
    path = root.joinpath(*rel.parts[1:] if rel.parts[0] == "runs" else rel.parts).resolve()
    return path if path.is_relative_to(root) and path.is_file() else None


def _report_link(root: Path, incident_id: str) -> str:
    if _report_path(root, incident_id) is None:
        return ""
    return (
        f"<p>Incident report: <a href='/r/{e(incident_id)}'>"
        f"<code>{e(postmortem.link_for(incident_id))}</code></a></p>"
    )


def _incident_dir(root: Path, ctx: dict[str, Any] | None, incident_id: str) -> Path | None:
    """Where apply.json and verify.json for this incident live: the folder holding
    incident.json (the pipeline hands that folder to apply-and-check), else
    <runs>/<incident_id>/, verify's default."""
    path = (ctx or {}).get("incident_path")
    if isinstance(path, str) and path:
        return Path(path).parent
    return root / incident_id if INCIDENT_ID.fullmatch(incident_id or "") else None


def _run_id(run_dir: Path) -> str | None:
    """This run's id as verdict.json records it (written when the run starts), or None. Only
    ever narrows the check: the commit comes from the signed receipt either way."""
    run_id = (_read_json(run_dir / "verdict.json") or {}).get("run_id")
    ok = isinstance(run_id, str) and run_id.startswith("run-") and is_valid_id(run_id)
    return run_id if ok else None


def verify_outcome(p: Proposal, incident_dir: Path | None, run_id: str | None) -> tuple[str, str]:
    """(class, detail) for the fix applied from approved proposal `p`. The class is VERIFIED
    only when `verified_pass` holds for the signed verify.json, bound to p's incident, this run
    and the commit the platform-signed receipt names; otherwise one of the V_* classes."""
    if incident_dir is None:
        return V_MISSING, "This incident's folder is not known, so no result can be read."
    try:
        key = load_key()
    except SigningKeyError:
        return V_UNCHECKED, "The platform signing key couldn't be loaded, so nothing was checked."
    resync = p.action == "resync"
    name, doc_type = ("resync.json", "resync") if resync else ("apply.json", "apply")
    path = incident_dir / name
    if not path.is_file():
        return V_MISSING, f"No {name} yet: the pipeline applies the fix, then checks it."
    receipt = load_signed(path, key=key)
    if receipt is None or receipt.get("doc_type") != doc_type:
        return V_UNSIGNED, f"{name} is not signed by the platform."
    if receipt.get("incident_id") != p.incident_id:
        return V_MISMATCH, f"{name} is about another incident."
    if resync:
        applied, commit = receipt.get("applied"), receipt.get("head")
        if applied not in ([], [p.target_label]):
            return V_MISMATCH, f"{name} re-synced other objects than this proposal's."
    else:
        applied, commit = receipt.get("applied"), receipt.get("commit")
        if receipt.get("patch_sha256") != p.patch_sha256:
            return V_MISMATCH, f"{name} applied a different change than this proposal."
        if applied is not True:
            return V_FAILED, f"The fix was not applied (outcome {receipt.get('outcome')})."
    if not isinstance(commit, str) or not commit:
        return V_FAILED, f"{name} names no commit that was checked."
    vpath = incident_dir / "verify.json"
    if not vpath.is_file():
        return V_MISSING, "No verify.json for this fix."
    doc = load_signed(vpath, key=key)
    if doc is None or doc.get("doc_type") != "verify":
        return V_UNSIGNED, "verify.json is not a verify result signed by the platform."
    if doc.get("incident_id") != p.incident_id:
        return V_MISMATCH, "verify.json is about another incident."
    if run_id is not None and doc.get("run_id") != run_id:
        return V_MISMATCH, "verify.json checked another run."
    if doc.get("fix_commit") != commit:
        return V_MISMATCH, f"verify.json checked another commit than {name} applied."
    if str(doc.get("started", "")) < str(receipt.get("started", "")):
        return V_MISMATCH, f"verify.json predates this {name}."
    if doc.get("pass") is not True:
        why = doc.get("reason") or ", ".join(map(str, doc.get("failed_checks") or [])) or "-"
        return V_FAILED, f"The health checks failed ({why})."
    binding = {"run_id": run_id} if run_id is not None else {}
    if not verified_pass(doc, incident_id=p.incident_id, fix_commit=commit, key=key, **binding):
        return V_FAILED, "verify.json is not a signed pass for this fix."
    return VERIFIED, f"Contract {doc.get('contract')}, commit {commit[:12]}."


def _verify_line(kind: str, detail: str) -> str:
    if kind == VERIFIED:
        return f'<p class="note done">Verified: signed check passed. {e(detail)}</p>'
    cls = "note" if kind in (V_MISSING, V_UNCHECKED) else "note block"
    return f'<p class="{cls}">Not verified ({e(VERIFY_CLASS_TEXT[kind])}). {e(detail)}</p>'


def _decision_form(
    p: Proposal, run: str, token: str, error: str | None, verify_html: str = ""
) -> str:
    if p.approval:
        a = p.approval
        text = DECIDED_TEXT.get(a.get("decision"), a.get("decision"))
        note = f" Note: {e(a['comment'])}" if a.get("comment") else ""
        decided = f'<p class="note done">{e(text)} by {e(a["by"])} at {e(a["at"])}.{note}</p>'
        return decided + (verify_html if a.get("decision") == human.APPROVE else "")
    if p.via != "pipeline":
        return (
            '<p class="note">Proposed through the write tool. The pipeline gates the fix it '
            "would apply and asks about that one; decide it there.</p>"
        )
    blocked = (p.gate_decision or {}).get("decision") == R.BLOCK
    err = f'<p class="note block" role="alert">{e(error)}</p>' if error else ""
    approve = (
        ""
        if blocked
        else '<button class="approve" type="submit" name="decision" value="approve">Approve and apply</button>'  # noqa: E501
    )
    head = (
        '<p class="note block">The safety gate blocked this change, so it can\'t be approved.</p>'
        if blocked
        else ""
    )
    return (
        f"{head}{err}<form method='post' action='/p/{e(p.proposal_id)}/decide'>"
        f"<input type='hidden' name='run' value='{e(run)}'>"
        f"<input type='hidden' name='token' value='{e(token)}'>"
        f"<input type='hidden' name='sha' value='{e(p.patch_sha256)}'>"
        f"<input type='hidden' name='preview_sha' value='{e(human.preview_sha256(p) or '')}'>"
        f"<label for='comment'>What should change? (needed to ask for a change)</label>"
        f"<textarea id='comment' name='comment' maxlength='{human.MAX_COMMENT_CHARS}'></textarea>"
        f"<div class='actions'>{approve}"
        f"<button class='reject' type='submit' name='decision' value='reject'>Reject</button>"
        f"<button type='submit' name='decision' value='request_change'>Ask for a change</button>"
        f"</div></form>"
    )


# --- the app ---------------------------------------------------------------------------------


def create_app(
    runs_root: Path,
    *,
    port: int = DEFAULT_PORT,
    secret: bytes | None = None,
    fix_test_enabled: bool = False,
) -> FastAPI:
    root = Path(runs_root).resolve()
    tokens = Tokens(secret or secrets.token_bytes(32))
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next: Any) -> Response:
        if request.headers.get("host") not in hosts:
            response: Response = Response("Unknown host.", status_code=400)
        elif request.method == "POST" and request.headers.get("origin") not in origins:
            response = Response("Cross-site request refused.", status_code=403)
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    def store_for(run: str) -> ProposalStore | None:
        run = "" if run == "." else run  # the runs root itself holds proposals/
        parts = run.split("/")
        if run and (
            len(parts) > 4 or not all(_PART.fullmatch(x) and x not in (".", "..") for x in parts)
        ):
            return None
        run_dir = (root / run).resolve()
        if not run_dir.is_relative_to(root) or not (run_dir / "proposals").is_dir():
            return None
        return ProposalStore(run_dir)

    def rel(store: ProposalStore) -> str:
        return store.run_dir.resolve().relative_to(root).as_posix() or "."

    def links(run: str, ids: list[str]) -> str:
        good = [i for i in ids if isinstance(i, str) and EVIDENCE_ID.fullmatch(i)]
        return (
            ", ".join(f"<a href='/e/{e(i)}?run={e(run)}'><code>{e(i)}</code></a>" for i in good)
            or "-"
        )

    def render(
        store: ProposalStore, p: Proposal, error: str | None = None, status: int = 200
    ) -> HTMLResponse:
        run = rel(store)
        ctx = _read_json(store.run_dir / "approval_context.json")
        decision = (p.gate_decision or {}).get("decision", "")
        verify_html = ""
        if (p.approval or {}).get("decision") == human.APPROVE:
            incident_dir = _incident_dir(root, ctx, p.incident_id)
            verify_html = _verify_line(*verify_outcome(p, incident_dir, _run_id(store.run_dir)))
        body = (
            f"<header><h1>Approve a fix</h1><p class='meta'>{_badge(decision, DECISION_TEXT.get(decision, decision))} "  # noqa: E501
            f"Proposal <code>{e(p.proposal_id)}</code> from {e(p.source)}, {e(p.created_at)}. "
            f"<a href='/'>All proposals</a></p></header>"
            f"<section aria-labelledby='h-what'><h2 id='h-what'>What happened</h2>{_incident(ctx, p)}"  # noqa: E501
            f"{_report_link(root, p.incident_id)}</section>"
            f"<section aria-labelledby='h-causes'><h2 id='h-causes'>Likely causes</h2>{_causes(ctx, lambda ids: links(run, ids))}</section>"  # noqa: E501
            f"<section aria-labelledby='h-skeptic'><h2 id='h-skeptic'>Second opinion (Skeptic)</h2>{_skeptic(store.run_dir)}</section>"  # noqa: E501
            f"<section aria-labelledby='h-change'><h2 id='h-change'>The change</h2>"
            f"<p><strong>Why:</strong> {e(p.rationale or '(no reason given)')}</p>{_diff(p)}"
            f"<p class='meta'>diff sha256 <code>{e(p.patch_sha256[:16])}</code>"
            f"{f' · approval covers proposal <code>{e(p.proposal_sha256[:16])}</code>' if p.proposal_sha256 else ''}"  # noqa: E501
            f"</p></section>"
            f"<section aria-labelledby='h-cluster'><h2 id='h-cluster'>What will change on the cluster</h2>{_cluster_change(p)}</section>"  # noqa: E501
            f"<section aria-labelledby='h-checks'><h2 id='h-checks'>Safety checks</h2>{_checks(p, fix_test_enabled)}</section>"  # noqa: E501
            f"<section aria-labelledby='h-ev'><h2 id='h-ev'>Evidence</h2><p>{links(run, list(p.evidence_ids))}</p></section>"  # noqa: E501
            f"<section aria-labelledby='h-decide'><h2 id='h-decide'>Your decision</h2>"
            f"{_decision_form(p, run, tokens.issue(run, p.proposal_id), error, verify_html)}"
            "</section>"
        )
        return _page("Approve a fix", body, status)

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        rows = []
        for store in find_stores(root):
            for p in reversed(store.list()):
                state = DECIDED_TEXT.get((p.approval or {}).get("decision"), "Waiting")
                d = (p.gate_decision or {}).get("decision", "")
                rows.append(
                    f"<tr><td><a href='/p/{e(p.proposal_id)}?run={e(rel(store))}'><code>{e(p.proposal_id)}</code></a></td>"  # noqa: E501
                    f"<td><code>{e(p.incident_id)}</code></td><td>{_badge(d, DECISION_TEXT.get(d, d))}</td>"  # noqa: E501
                    f"<td>{e(state)}</td><td>{e(p.created_at)}</td></tr>"
                )
        table = (
            "<table><thead><tr><th scope='col'>Proposal</th><th scope='col'>Incident</th><th scope='col'>Gate</th>"  # noqa: E501
            f"<th scope='col'>Decision</th><th scope='col'>Proposed</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"  # noqa: E501
            if rows
            else "<p>Nothing is waiting for approval.</p>"
        )
        return _page("Proposals", f"<header><h1>Proposals</h1></header>{table}")

    @app.get("/p/{pid}", response_class=HTMLResponse)
    def show(pid: str, run: str = "") -> HTMLResponse:
        store = store_for(run)
        if store is None or not PROPOSAL_ID.fullmatch(pid) or not store.path(pid).exists():
            return _page("Not found", "<h1>Not found</h1><p><a href='/'>All proposals</a></p>", 404)
        return render(store, store.load(pid))

    @app.post("/p/{pid}/decide", response_model=None)
    def decide(
        pid: str,
        run: str = Form(""),
        token: str = Form(""),
        sha: str = Form(""),
        preview_sha: str = Form(""),
        decision: str = Form(""),
        comment: str = Form(""),
    ) -> Response:
        store = store_for(run)
        if store is None or not PROPOSAL_ID.fullmatch(pid) or not store.path(pid).exists():
            return _page("Not found", "<h1>Not found</h1>", 404)
        if not tokens.redeem(run, pid, token):
            return render(
                store,
                store.load(pid),
                "This form expired. Review the page again, then decide.",
                403,
            )
        p = store.load(pid)
        if decision == human.APPROVE and (p.gate_decision or {}).get("decision") == R.BLOCK:
            return render(
                store, p, "The safety gate blocked this change, so it can't be approved.", 409
            )
        try:
            human.decide(
                store,
                pid,
                decision,
                by=human.approver(),
                comment=comment,
                shown_sha256=sha,
                shown_preview_sha256=preview_sha or None,
            )
        except human.ApprovalRefused as exc:
            return render(store, store.load(pid), str(exc).capitalize() + ".", 409)
        return RedirectResponse(f"/p/{pid}?run={run}", status_code=303)

    @app.get("/r/{incident_id}", response_class=HTMLResponse)
    def incident_report(incident_id: str) -> HTMLResponse:
        path = _report_path(root, incident_id)
        if path is None:
            return _page("Not found", "<h1>Not found</h1><p><a href='/'>All proposals</a></p>", 404)
        raw = path.read_bytes()
        text = raw[:MAX_REPORT_BYTES].decode("utf-8", errors="replace")
        cut = "<p class='note'>Cut at 1 MB.</p>" if len(raw) > MAX_REPORT_BYTES else ""
        body = (
            f"<header><h1>Incident report</h1><p class='meta'><code>{e(postmortem.link_for(incident_id))}</code>. "  # noqa: E501
            f"<a href='/'>All proposals</a></p></header>{cut}<pre class='report'>{e(text)}</pre>"
        )
        return _page(f"Report {incident_id}", body)

    @app.get("/e/{eid}", response_class=HTMLResponse)
    def evidence(eid: str, run: str = "") -> HTMLResponse:
        store = store_for(run)
        if store is None or not EVIDENCE_ID.fullmatch(eid):
            return _page("Not found", "<h1>Not found</h1>", 404)
        path = store.run_dir / "runlog.jsonl"
        for line in path.read_text("utf-8").splitlines() if path.exists() else []:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("evidence_id") == eid:
                pretty = e(json.dumps(row, indent=2, ensure_ascii=False))
                body = f"<h1>Evidence <code>{e(eid)}</code></h1><pre class='diff'>{pretty}</pre>"
                return _page(eid, body)
        return _page(
            "Not found",
            f"<h1>Evidence <code>{e(eid)}</code></h1><p>Not in this run's log.</p>",
            404,
        )

    return app


def _fix_test_enabled(cfg: dict[str, Any]) -> bool:
    """`gate.fix_test` in agent/config.yaml: on or off (YAML reads a bare off as False)."""
    value = (cfg.get("gate") or {}).get("fix_test", "off")
    return value is True or str(value).strip().lower() == "on"


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    from agent.config import load_config

    parser = argparse.ArgumentParser(prog="python -m agent.gate.approve_server")
    parser.add_argument("--runs", type=Path, default=Path("runs"), help="folder holding run dirs")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    fix_test_enabled = _fix_test_enabled(load_config())
    print(f"Approval page: http://127.0.0.1:{args.port}/  (runs: {args.runs.resolve()})")
    uvicorn.run(
        create_app(args.runs, port=args.port, fix_test_enabled=fix_test_enabled),
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
    )


if __name__ == "__main__":
    main()

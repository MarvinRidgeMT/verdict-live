"""Regenerate docs/demo/approval.png from a fixture run (no cluster, no API keys).

    make demo-approval-png            # uv run python scripts/approval_screenshot.py
    uv run python scripts/approval_screenshot.py --fixture-only runs/fixture   # page to click

Builds a throwaway runs folder holding one gated proposal (a Tier 1 OOM fix for
cartservice: raise its memory limit, with the Skeptic's second opinion), serves the approval
page from it on 127.0.0.1 and screenshots the page with headless Chrome. The fixture mirrors
what the pipeline writes (incident.json, approval_context.json, skeptic.json, a proposal
record, the incident's report.md); every id in it is made up.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
INC = "inc-3f9a1c0b7e2d"
RUN = "run-8c41e07b2a9d"
EV = ("ev-0a7e4c19d58f", "ev-5d8be4788941", "ev-c5e637af3c41")
DIFF = """\
--- a/platform/manifests/boutique/cartservice.yaml
+++ b/platform/manifests/boutique/cartservice.yaml
@@ -54,7 +54,7 @@ spec:
           resources:
             requests:
               cpu: 200m
               memory: 64Mi
             limits:
               cpu: 300m
-              memory: 128Mi
+              memory: 192Mi
"""
RATIONALE = (
    "cartservice was OOMKilled 4 times in 6 minutes at its 128Mi limit while working set "
    "memory climbed steadily. Raise the limit to 192Mi (1.5x)."
)
SHOT_W, SHOT_H = 1280, 4000


def _write(path: Path, doc: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def build_fixture(runs: Path) -> str:
    """Write the fixture run under `runs`; return the proposal id."""
    from agent.gate import proposal as records
    from agent.gate import reasons as R

    inc_dir, run_dir = runs / INC, runs / RUN
    _write(
        inc_dir / "incident.json",
        {
            "incident_id": INC,
            "created_at": "2026-12-03T14:06:58Z",
            "pods": [
                {
                    "name": "cartservice-7d9c6b8f4-x2kqp",
                    "conditions": [{"type": "Ready", "status": "False"}],
                }
            ],
            "alerts": [
                {
                    "name": "KubePodCrashLooping",
                    "severity": "warning",
                    "starts_at": "2026-12-03T14:05:41Z",
                    "annotations": {"summary": "cartservice is restarting (OOMKilled)"},
                },
                {
                    "name": "FrontendCartErrors",
                    "severity": "critical",
                    "starts_at": "2026-12-03T14:06:10Z",
                    "annotations": {"summary": "frontend /cart returns 5xx"},
                },
            ],
        },
    )
    (inc_dir / "report.md").write_text(
        f"# Incident report: {INC}\n\nRun `{RUN}`. Fixture report for the approval page.\n",
        encoding="utf-8",
    )
    _write(
        run_dir / "approval_context.json",
        {
            "incident_path": str(inc_dir / "incident.json"),
            "coverage_level": 0.9,
            "cause_set": [
                {
                    "cause": "memory_limit_too_low",
                    "score": 0.94,
                    "target": {
                        "kind": "Deployment",
                        "namespace": "boutique",
                        "name": "cartservice",
                    },
                    "evidence_ids": list(EV[:2]),
                }
            ],
        },
    )
    _write(
        run_dir / "skeptic.json",
        {
            "verdict": "Agrees",
            "summary": "Restarts line up with the memory limit; no other change in the window.",
        },
    )
    runlog = [
        {"evidence_id": e, "component": "evidence", "result_summary": "fixture line"} for e in EV
    ]
    (run_dir / "runlog.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in runlog), encoding="utf-8"
    )
    checks = [
        {"name": n, "status": R.PASS, "reason": None, "detail": "", "evidence_id": EV[2]}
        for n in R.CHECK_ORDER
    ]
    checks = [
        {**c, "status": R.SKIPPED, "reason": R.FIX_TEST_MISSING} if c["name"] == R.FIX_TEST else c
        for c in checks
    ]
    p = records.new_patch(INC, DIFF, RATIONALE, list(EV), source="tier1")
    p = p.with_gate(
        {"decision": R.ALLOW, "checks": checks, "reasons": [], "warnings": [R.FIX_TEST_MISSING]}
    )
    records.ProposalStore(run_dir).save(p)
    return p.proposal_id


def _serve(runs: Path, port: int) -> None:
    import uvicorn

    from agent.gate.approve_server import create_app

    server = uvicorn.Server(
        uvicorn.Config(create_app(runs, port=port), host="127.0.0.1", port=port, log_level="error")
    )
    threading.Thread(target=server.run, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    for _ in range(100):
        try:
            urllib.request.urlopen(url, timeout=1).close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"approval page did not start on {url}")


def _trim(png: Path) -> None:
    """Crop the blank space below the page's last row of content (plus a margin)."""
    from PIL import Image, ImageChops

    img = Image.open(png).convert("RGB")
    box = ImageChops.difference(img, Image.new("RGB", img.size, (255, 255, 255))).getbbox()
    if box:
        img.crop((0, 0, img.width, min(img.height, box[3] + 48))).save(png, optimize=True)


def shoot(url: str, out: Path) -> None:
    if not CHROME.exists():
        raise SystemExit(f"Google Chrome not found at {CHROME}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run(
            [str(CHROME), "--headless=new", "--disable-gpu", "--hide-scrollbars",
             f"--user-data-dir={profile}", "--force-device-scale-factor=1",
             f"--window-size={SHOT_W},{SHOT_H}", f"--screenshot={out}", url],
            check=True, capture_output=True, timeout=60,
        )  # fmt: skip
    _trim(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=REPO / "docs" / "demo" / "approval.png")
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument(
        "--fixture-only",
        type=Path,
        metavar="DIR",
        help="only write the fixture runs folder to DIR (no server, no screenshot, no Chrome)",
    )
    args = ap.parse_args(argv)
    if args.fixture_only:
        build_fixture(args.fixture_only)
        print(f"fixture in {args.fixture_only}; serve it with:")
        print(f"  uv run python -m agent.gate.approve_server --runs {args.fixture_only}")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        runs = Path(tmp) / "runs"
        pid = build_fixture(runs)
        _serve(runs, args.port)
        shoot(f"http://127.0.0.1:{args.port}/p/{pid}?run={RUN}", args.out)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

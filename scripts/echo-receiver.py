#!/usr/bin/env python3
"""Tiny Alertmanager webhook receiver: prints and saves every payload.

Placeholder until P4's incident builder replaces it. Listens on 0.0.0.0:9095 (so
Alertmanager inside kind can reach it via host.docker.internal or the kind gateway)
and writes each POST /alerts body to runs/_echo/<utc-timestamp>-<n>.json. It has no
authentication: run it only on a trusted network, and stop it when not needed.

    python3 scripts/echo-receiver.py [--port 9095] [--out runs/_echo]
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_BODY_BYTES = 5 * 1024 * 1024
log = logging.getLogger("echo-receiver")


def make_handler(out_dir: Path) -> type[BaseHTTPRequestHandler]:
    counter = itertools.count(1)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # health check
            self._reply(200, b"ok\n")

        def do_POST(self) -> None:
            if self.path.split("?", 1)[0] != "/alerts":
                self._reply(404, b"not found\n")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_BODY_BYTES:
                self._reply(400, b"bad content length\n")
                return
            body = self.rfile.read(length)
            try:
                payload = json.loads(body)
            except json.JSONDecodeError as exc:
                log.warning("rejected non-JSON POST on %s: %s", self.path, exc)
                self._reply(400, b"invalid json\n")
                return
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
            target = out_dir / f"{stamp}-{next(counter)}.json"
            target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            alerts = payload.get("alerts", []) if isinstance(payload, dict) else []
            if not isinstance(alerts, list):
                alerts = []
            names = sorted(
                {
                    str((a.get("labels") or {}).get("alertname", "?"))
                    for a in alerts
                    if isinstance(a, dict)
                }
            )
            log.info(
                "POST %s status=%s alerts=%d names=%s -> %s",
                self.path,
                payload.get("status") if isinstance(payload, dict) else "?",
                len(alerts),
                ",".join(names),
                target,
            )
            self._reply(200, b"ok\n")

        def _reply(self, code: int, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: object) -> None:  # silence default access log
            return

    return Handler


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=9095)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--out", type=Path, default=ROOT / "runs" / "_echo")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    args.out.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((args.bind, args.port), make_handler(args.out))
    log.info("listening on %s:%d, saving payloads to %s", args.bind, args.port, args.out)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

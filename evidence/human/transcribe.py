"""Voice note -> ``transcript_<stem>.json`` with timed segments (SIE Whisper large-v3 turbo).

Segments are only returned when asked for (``timestamp_granularities: ["segment"]``), per
https://superlinked.com/models/openai-whisper-large-v3-turbo. No ``instruction``: Whisper
treats it as preceding transcript, not as a command.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evidence.human.sie import WHISPER, SieGateway

OPTIONS = {"timestamp_granularities": ["segment"]}


def _segments(data: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for seg in data.get("segments") or []:
        text = str(seg.get("text", "")).strip()
        if text:
            out.append(
                {
                    "start_s": round(float(seg.get("start", 0.0)), 3),
                    "end_s": round(float(seg.get("end", 0.0)), 3),
                    "text": text,
                }
            )
    if not out and str(data.get("text", "")).strip():
        duration = float(data.get("duration_ms") or 0) / 1000
        out.append({"start_s": 0.0, "end_s": round(duration, 3), "text": data["text"].strip()})
    return out


def transcribe(
    gw: SieGateway, audio_path: Path, entry: dict[str, Any], out_dir: Path
) -> dict[str, Any]:
    payload = audio_path.read_bytes()
    item = {"audio": {"data": payload, "format": audio_path.suffix.lower().lstrip(".")}}
    result, evidence_id = gw.call("sie.transcribe", WHISPER, payload, item, options=OPTIONS)
    data = result.get("data") or {}
    duration = data.get("duration_ms")
    transcript = {
        "file": entry["name"],
        "sha256": entry["sha256"],
        "model": WHISPER,
        "language": data.get("language"),
        "duration_s": round(float(duration) / 1000, 3) if duration is not None else None,
        "text": str(data.get("text", "")).strip(),
        "segments": _segments(data),
        "evidence_id": evidence_id,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"transcript_{audio_path.stem}.json"
    target.write_text(json.dumps(transcript, indent=2, ensure_ascii=False) + "\n", "utf-8")
    return transcript

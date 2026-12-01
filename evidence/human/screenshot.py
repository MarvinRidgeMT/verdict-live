"""Dashboard screenshot -> ``screenshot_<n>.json``: fixed questions, a caption and OCR text.

- Questions: Florence-2 DocVQA (``options={"task": "<DocVQA>"}``, question as ``instruction``),
  https://superlinked.com/docs/extract/vision/ . Local SIE only (not on Serverless).
- Caption: Florence-2 base ``<CAPTION>``.
- OCR: GLM-OCR on Serverless (https://superlinked.com/docs/extract/ocr/), Markdown text in
  ``entities[0].text``.

Florence-2 returns no confidence (the SIE adapter hardcodes score=1.0), so we don't pass that
along. Each answer's confidence is how well it agrees with the independent OCR read of the same
image (``confidence_method: "ocr_agreement"``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from evidence.human.sie import (
    FLORENCE_CAPTION,
    FLORENCE_VQA,
    OCR,
    SieCallError,
    SieGateway,
    SieUnavailable,
)

QUESTIONS = {
    "panel": "What service or panel is shown?",
    "spike_time": "When does the line spike or drop?",
    "value_or_error": "What value or error is shown?",
}
CONF_ALL, CONF_SOME, CONF_NONE = 0.9, 0.6, 0.3
_TOKENS = re.compile(r"[A-Za-z][A-Za-z_.-]{2,}|\d+(?::\d+)?(?:\.\d+)?")


def ocr_agreement(answer: str, ocr_text: str) -> float:
    """0.9 if every content token of the answer appears in the OCR text, 0.6 if some, else 0.3."""
    if not answer.strip():
        return 0.0
    tokens = [t.lower() for t in _TOKENS.findall(answer)]
    if not tokens:
        return CONF_NONE
    haystack = ocr_text.lower()
    hits = sum(1 for t in tokens if t in haystack)
    if hits == len(tokens):
        return CONF_ALL
    return CONF_SOME if hits else CONF_NONE


def _first_text(result: dict[str, Any], label: str | None = None) -> str:
    for entity in result.get("entities") or []:
        if label is None or entity.get("label") == label:
            return str(entity.get("text", "")).strip()
    return ""


def _image_item(payload: bytes, suffix: str) -> dict[str, Any]:
    fmt = "jpeg" if suffix in (".jpg", ".jpeg") else "png"
    return {"images": [{"data": payload, "format": fmt}]}


def read_screenshot(
    gw: SieGateway, image_path: Path, entry: dict[str, Any], n: int, out_dir: Path
) -> dict[str, Any]:
    payload = image_path.read_bytes()
    item = _image_item(payload, image_path.suffix.lower())
    evidence_ids: list[str] = []

    def ask(
        component: str, model: str, label: str | None, **kw: Any
    ) -> tuple[str, str | None, str | None]:
        """``(text, evidence_id, error)``; a failed call gives an empty answer, never a crash."""
        try:
            result, evidence_id = gw.call(component, model, payload, item, **kw)
        except (SieCallError, SieUnavailable) as exc:
            return "", None, str(exc)
        evidence_ids.append(evidence_id)
        return _first_text(result, label), evidence_id, None

    ocr_text, _, ocr_error = ask("sie.ocr", OCR, None)
    caption, _, caption_error = ask(
        "sie.image", FLORENCE_CAPTION, "caption", options={"task": "<CAPTION>"}
    )
    fields = {}
    for name, question in QUESTIONS.items():
        answer, evidence_id, error = ask(
            "sie.image", FLORENCE_VQA, "answer", instruction=question, options={"task": "<DocVQA>"}
        )
        fields[name] = {
            "answer": answer,
            "confidence": ocr_agreement(answer, ocr_text),
            "confidence_method": "ocr_agreement",
            "evidence_id": evidence_id,
            "error": error,
        }
    shot = {
        "file": entry["name"],
        "sha256": entry["sha256"],
        "models": {"vqa": FLORENCE_VQA, "caption": FLORENCE_CAPTION, "ocr": OCR},
        "caption": caption,
        "caption_error": caption_error,
        "ocr_text": ocr_text,
        "ocr_error": ocr_error,
        "fields": fields,
        "evidence_ids": evidence_ids,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"screenshot_{n}.json").write_text(
        json.dumps(shot, indent=2, ensure_ascii=False) + "\n", "utf-8"
    )
    return shot

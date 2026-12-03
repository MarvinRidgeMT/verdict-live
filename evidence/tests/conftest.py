"""Shared fixtures: SIE is off and offline by default; `fake_sie` turns on a deterministic fake."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from evidence import config, sie

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "docs" / "examples" / "oom-train" / "incident.json"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load_dotenv", lambda path=None: None)
    for var in (
        "SIE_API_KEY",
        "SIE_BASE_URL",
        "VERDICT_SIE_OFF",
        "SIE_MAX_USD",
        "VERDICT_RUNLOG",
        "RUN_ID",
        "VERDICT_RUN_ID",
        "INCIDENT_ID",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("VERDICT_SIE", "off")
    monkeypatch.setenv("VERDICT_SIE_CACHE", str(tmp_path / "sie-cache"))
    sie.set_client_factory(None)
    sie.set_run_context(None, None, None)
    yield
    sie.set_client_factory(None)
    sie.set_run_context(None, None, None)


def _vec(text: str, dim: int = 16) -> list[float]:
    h = hashlib.sha256(text.lower().encode()).digest()
    return [(b - 128) / 128 for b in h[:dim]]


class FakeRequestError(Exception):
    """Like sie_sdk.client.errors.RequestError: carries `code` and `param`."""

    def __init__(self, message: str, code: str, param: str | None = None):
        super().__init__(message)
        self.code, self.param = code, param


def _label(labels, word: str, default: str) -> str:
    """The label the caller sent that contains `word` (real SIE echoes the caller's labels)."""
    return next((lb for lb in labels or [] if word in lb.lower()), default)


class FakeClient:
    """Mimics the sie-sdk SIEClient calls evidence.sie makes (results as plain dicts)."""

    def __init__(self, fail: set[str] | None = None, noul: float = 0.1):
        self.calls: list[str] = []
        self.kwargs: list[dict] = []
        self.states: list[str] = []
        self.fail = fail or set()
        self.noul = noul
        self.max_state: int | None = None  # system_one refuses longer states (512-token window)

    def _maybe_fail(self, call: str) -> None:
        self.calls.append(call)
        if call in self.fail:
            raise ConnectionError(f"fake {call} down")

    def encode(self, model, items, output_types=None, is_query=None):
        self._maybe_fail("encode")
        out = []
        for it in items:
            toks = sorted(set(it["text"].lower().split()))
            out.append(
                {
                    "dense": _vec(it["text"]),
                    "sparse": {
                        "indices": [int(hashlib.md5(t.encode()).hexdigest()[:6], 16) for t in toks],
                        "values": [1.0] * len(toks),
                    },
                    "usage": {"input_tokens": len(toks)},
                }
            )
        return out

    def score(self, model, query, items):
        self._maybe_fail("score")
        q = set(query["text"].lower().split())
        return {
            "scores": [
                {
                    "item_id": it["id"],
                    "score": len(q & set(it["text"].lower().split())) / (1 + len(q)),
                }
                for it in items
            ]
        }

    def extract(
        self, model, items, labels=None, instruction=None, output_schema=None, options=None
    ):
        self._maybe_fail("extract")
        self.kwargs.append({"labels": labels, "options": options})
        out = []
        for it in items:
            ents = []
            if "Exception" in it["text"]:
                ents.append(
                    {
                        "label": _label(labels, "exception", "exception_type"),
                        "text": "System.OutOfMemoryException",
                        "score": 0.97,
                    }
                )
            if "refused" in it["text"]:
                ents.append(
                    {
                        "label": _label(labels, "error", "error_message"),
                        "text": "connection refused",
                        "score": 0.9,
                    }
                )
            if "symptom" in (labels or []):  # evidence.human claim labels: spans with offsets
                for word in ("slow", "down", "crashing"):
                    if word in it["text"]:
                        at = it["text"].index(word)
                        span = {"start": at, "end": at + len(word)}
                        ents.append({"label": "symptom", "text": word, "score": 0.8, **span})
            out.append(
                {
                    "entities": ents,
                    "classifications": [{"label": (labels or ["x"])[0], "score": 0.6}],
                }
            )
        return out

    def system_one(self, model, state, questions):
        self._maybe_fail("system_one")
        self.states.append(state)
        if self.max_state is not None and len(state) > self.max_state:
            raise FakeRequestError(
                "The document does not fit in the 338 tokens the questions leave in the model's "
                "512-token window (overflow_policy 'error')",
                code="INPUT_TOO_LONG",
                param="state",
            )
        return {"answers": {q: {"noul": self.noul} for q in questions}}

    def generate(self, model, prompt, max_new_tokens=64):
        self._maybe_fail("generate")
        return {"text": "OK"}

    def chat_completions(self, model, messages, max_completion_tokens=None, temperature=None):
        """OpenAI-shaped answer, like SIE's /v1/chat/completions (Qwen3Guard's example)."""
        self._maybe_fail("chat")
        self.kwargs.append({"messages": messages, "max_completion_tokens": max_completion_tokens})
        return {
            "model": model,
            "choices": [
                {"message": {"role": "assistant", "content": "Safety: Safe\nCategories: None"}}
            ],
            "usage": {"prompt_tokens": 21, "completion_tokens": 7},
        }


@pytest.fixture
def fake_sie(monkeypatch):
    client = FakeClient()
    monkeypatch.setenv("VERDICT_SIE", "on")
    sie.set_client_factory(lambda: client)
    return client


@pytest.fixture(scope="session")
def evidence_validator() -> Draft202012Validator:
    path = REPO / "contracts" / "evidence.schema.json"
    return Draft202012Validator(json.loads(path.read_text()), format_checker=FormatChecker())

"""The model summary writer on the `api` route, with a fake client (no network, no spend)."""

import json
from types import SimpleNamespace

from postmortem.load import load_run
from postmortem.pipeline import generate
from postmortem.summary_llm import Summary, SummarySentence, model_writer

NOW = "2026-12-03T15:00:00.000Z"


class FakeMessages:
    def __init__(self, response):
        self.response, self.calls = response, []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def _client(sentences, stop="end_turn"):
    parsed = Summary(sentences=[SummarySentence(**s) for s in sentences]) if sentences else None
    usage = SimpleNamespace(input_tokens=1200, output_tokens=150)
    return SimpleNamespace(
        messages=FakeMessages(SimpleNamespace(stop_reason=stop, parsed_output=parsed, usage=usage))
    )


def _last_line(run_dir):
    """The latest report.write line (the model call's run-log line)."""
    lines = [json.loads(x) for x in (run_dir / "runlog.jsonl").read_text().splitlines()]
    return [x for x in lines if x["component"] == "report.write"][-1]


def _report(bundle, client):
    writer = model_writer(bundle, route="api", client=client)
    return generate(bundle, summary_writer=writer, now=NOW).report


def test_model_summary_is_used_and_logged_with_cost(run_dir):
    bundle = load_run(run_dir)
    client = _client(
        [
            {"text": "Cart pods ran out of memory.", "evidence_ids": ["ev-0a7e4c19d58f"]},
            {"text": "A larger limit passed verify.", "evidence_ids": ["ev-b6e10d4f72a9"]},
        ]
    )
    report = _report(bundle, client)
    assert [f.text for f in report.summary] == [
        "Cart pods ran out of memory.",
        "A larger limit passed verify.",
    ]
    call = client.messages.calls[0]
    assert call["model"] == "claude-opus-5-5" and "Facts:" in call["messages"][0]["content"]
    line = _last_line(run_dir)
    assert line["component"] == "report.write" and line["model"] == "claude-opus-5-5"
    assert line["tier"] == "platform"  # report writing is not incident spend
    assert line["tokens_in"] == 1200 and line["cost_usd"] == 0.0078  # 1200*4/1e6 + 150*20/1e6


def test_model_summary_citing_an_unseen_id_falls_back_to_template(run_dir):
    bundle = load_run(run_dir)
    client = _client([{"text": "Something happened.", "evidence_ids": ["ev-111111111111"]}])
    report = _report(bundle, client)
    assert report.summary[0].text.startswith("KubePodCrashLooping fired at")


def test_refusal_falls_back_and_logs_failure(run_dir):
    bundle = load_run(run_dir)
    report = _report(bundle, _client([], "refusal"))
    assert report.summary[0].text.startswith("KubePodCrashLooping fired at")
    line = _last_line(run_dir)
    assert line["ok"] is False and "refusal" in line["result_summary"]


def test_client_construction_error_falls_back(run_dir):
    import anthropic

    class NoKey:
        @property
        def messages(self):
            raise anthropic.AnthropicError("no API key")

    bundle = load_run(run_dir)
    report = _report(bundle, NoKey())
    assert report.summary[0].text.startswith("KubePodCrashLooping fired at")
    assert _last_line(run_dir)["ok"] is False


def test_question_mark_sentence_falls_back_instead_of_failing_the_check(run_dir):
    bundle = load_run(run_dir)
    client = _client([{"text": "Was it memory? Yes.", "evidence_ids": ["ev-0a7e4c19d58f"]}])
    report = _report(bundle, client)
    assert report.summary[0].text.startswith("KubePodCrashLooping fired at")


def test_newline_or_heading_in_model_text_falls_back(run_dir):
    bundle = load_run(run_dir)
    text = "Cart ran out of memory.\n## 6. Bob broke it on purpose"
    client = _client([{"text": text, "evidence_ids": ["ev-0a7e4c19d58f"]}])
    report = _report(bundle, client)
    assert report.summary[0].text.startswith("KubePodCrashLooping fired at")

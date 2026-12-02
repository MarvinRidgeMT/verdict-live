from agent.tier1.clock import Tier1Clock
from agent.tier1.investigate import READ_TOOLS, AskHuman, investigate
from agent.tier1.llm_port import ScriptedLlm
from agent.tier1.model import InvestigationOutput
from agent.tier1.settings import Tier1Settings
from agent.tier1.tests.factories import hypothesis, llm_result, runlog_lines


class FakeTime:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t


def clock(settings=None, t=None):
    return Tier1Clock(settings or Tier1Settings(), now=t or FakeTime())


def test_clock_line_format():
    t = FakeTime()
    c = Tier1Clock(Tier1Settings(), now=t, turn_budget=12)
    t.t = 212
    c.tick_turns(7)
    c.spend(0.41)
    assert c.line(None) == (
        "[clock] elapsed 212s / 420s · turns 7/12 · list-price $0.41 / $1.50 · "
        "last verify: none · at 80% of budget, return your cause set and ask_human"
    )
    assert not c.wrap_up


def test_clock_wrap_up_at_80pct_cost():
    c = clock()
    c.spend(1.20)
    assert c.wrap_up and not c.exhausted
    assert "WRAP UP NOW" in c.line(None)
    c.spend(0.30)
    assert c.exhausted


def test_clock_wrap_up_at_80pct_time():
    t = FakeTime()
    c = Tier1Clock(Tier1Settings(), now=t)
    t.t = 336
    assert c.wrap_up and c.remaining_s == 84


def test_investigate_valid_first_try(ctx, runlog):
    llm = ScriptedLlm([llm_result({"hypotheses": [hypothesis()]})])
    out = investigate(ctx, llm, clock())
    assert isinstance(out, InvestigationOutput)
    assert out.hypotheses[0].cause_label == "networkpolicy_blocks_dependency"
    lines = runlog_lines(runlog)
    assert lines[-1]["component"] == "tier1.investigate" and lines[-1]["ok"] is True


def test_investigate_retry_then_ok(ctx):
    bad = {"hypotheses": [{**hypothesis(), "predicted_observations": [{"kind": "vibes"}]}]}
    llm = ScriptedLlm([llm_result(bad), llm_result({"hypotheses": [hypothesis()]})])
    out = investigate(ctx, llm, clock())
    assert isinstance(out, InvestigationOutput)
    assert len(llm.calls) == 2
    assert "invalid" in llm.calls[1]["prompt"].lower()


def test_investigate_two_invalid_ask_human(ctx, runlog):
    bad = {"hypotheses": [hypothesis(label="gremlins")]}
    llm = ScriptedLlm([llm_result(bad), llm_result(None, text="not json")])
    out = investigate(ctx, llm, clock())
    assert isinstance(out, AskHuman) and out.reason == "invalid_model_output"
    assert [ln["ok"] for ln in runlog_lines(runlog)] == [False, False]


def test_investigate_model_error_ask_human(ctx):
    llm = ScriptedLlm([llm_result(None, ok=False, error="usage limit")])
    out = investigate(ctx, llm, clock())
    assert isinstance(out, AskHuman) and out.reason == "model_error"


def test_investigate_exhausted_budget_never_calls(ctx):
    c = clock()
    c.spend(5.0)
    llm = ScriptedLlm([])
    out = investigate(ctx, llm, c)
    assert isinstance(out, AskHuman) and out.reason == "budget_exhausted"
    assert llm.calls == []


def test_investigate_only_read_tools_and_limits(ctx):
    llm = ScriptedLlm([llm_result({"hypotheses": [hypothesis()]})])
    c = clock()
    investigate(ctx, llm, c)
    call = llm.calls[0]
    assert set(call["allowed_tools"]) == set(READ_TOOLS)
    assert all(t.startswith("mcp__verdict-read__") for t in call["allowed_tools"])
    assert not any(w in t for t in call["allowed_tools"] for w in ("patch", "apply", "write"))
    assert call["max_turns"] == 12
    assert call["timeout_s"] == 420 and call["budget_usd"] == 1.5
    assert call["json_schema"]["properties"]["hypotheses"]


def test_prompt_has_taxonomy_graph_evidence_and_clock(ctx):
    llm = ScriptedLlm([llm_result({"hypotheses": [hypothesis()]})])
    investigate(ctx, llm, clock())
    prompt, system = llm.calls[0]["prompt"], llm.calls[0]["system"]
    assert prompt.startswith("[clock] ")
    assert "networkpolicy_blocks_dependency:" in prompt
    assert "frontend -> " in prompt
    assert '<evidence untrusted="true">' in prompt and "[ev-000000000001]" in prompt
    assert "fix_class" not in prompt + system
    assert "faults/" not in prompt + system and "ground_truth" not in prompt + system
    assert "untrusted" in system


def test_spend_and_turns_are_tracked(ctx):
    llm = ScriptedLlm([llm_result({"hypotheses": [hypothesis()]}, cost=0.4, turns=5)])
    c = clock()
    investigate(ctx, llm, c)
    assert c.spent_usd == 0.4 and c.turns_used == 5


def test_turns_alone_never_trigger_wrap_up():
    """Each claude -p call has its own --max-turns cap; a normal investigation plus Skeptic
    used >80% of the combined turns with 15% of the time and money, and the live run wrapped
    up before the fix (2026-12-02). Wrap-up comes from time and list-price only."""
    c = clock()
    c.tick_turns(21)  # of 22
    assert not c.wrap_up and not c.exhausted
    assert "turns 21/22" in c.line(None)


def test_wrap_up_reason_names_the_budget():
    t = FakeTime()
    c = Tier1Clock(Tier1Settings(), now=t)
    t.t = 340
    assert c.wrap_up and "time" in c.wrap_up_reason()
    c2 = clock()
    c2.spend(1.3)
    assert "list-price" in c2.wrap_up_reason()

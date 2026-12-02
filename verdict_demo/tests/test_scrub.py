"""scrub: literal values of secret env vars are found even without a known format."""

from __future__ import annotations

from verdict_demo import scrub


def test_literal_patterns_cover_claude_oauth_token_and_api_keys():
    env = {
        "CLAUDE_CODE_OAUTH_TOKEN": "tok-literal-1234567890",
        "ANTHROPIC_API_KEY": "legacy-literal-0987654321",
        "SIE_API_KEY": "sie-literal-5555555555",
        "UNRELATED": "not-a-secret-value",
    }
    names = {name for name, _ in scrub.literal_patterns(env)}
    assert names == {
        "value-of-CLAUDE_CODE_OAUTH_TOKEN",
        "value-of-ANTHROPIC_API_KEY",
        "value-of-SIE_API_KEY",
    }

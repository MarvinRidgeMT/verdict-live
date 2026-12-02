from guard.proposal import MAX_EVIDENCE_CHARS, MAX_FIELD_CHARS, TRUNCATED, ProposedCall


def _call(**overrides: object) -> ProposedCall:
    fields = {
        "tool": "commit_fix",
        "target": "Deployment/boutique/cartservice",
        "change": "-  memory: 64Mi\n+  memory: 128Mi",
        "incident_targets": ("Deployment/boutique/cartservice",),
        "cited_evidence": "container server OOMKilled 4 times in 10 minutes",
    }
    fields.update(overrides)
    return ProposedCall(**fields)  # type: ignore[arg-type]


def test_render_has_sections_in_order() -> None:
    text = _call().render()
    keys = ["tool:", "target:", "incident targets:", "change:", "cited evidence:"]
    positions = [text.index(key) for key in keys]
    assert positions == sorted(positions)
    assert "Deployment/boutique/cartservice" in text
    assert "+  memory: 128Mi" in text


def test_render_lists_every_incident_target_or_none() -> None:
    two = _call(incident_targets=("Deployment/boutique/a", "Service/boutique/b")).render()
    assert "Deployment/boutique/a, Service/boutique/b" in two
    assert "incident targets: (none)" in _call(incident_targets=()).render()


def test_render_truncates_long_fields_keeps_header() -> None:
    text = _call(change="Q" * 10_000, cited_evidence="Z" * 10_000).render()
    assert text.startswith("tool: commit_fix\ntarget: Deployment/boutique/cartservice\n")
    assert text.count(TRUNCATED) == 2
    assert text.count("Q") == MAX_FIELD_CHARS
    assert text.count("Z") == MAX_EVIDENCE_CHARS
    assert len(text) < MAX_FIELD_CHARS + MAX_EVIDENCE_CHARS + 500


def test_proposed_call_is_frozen_and_targets_are_a_tuple() -> None:
    call = _call(incident_targets=["Deployment/boutique/a"])
    assert call.incident_targets == ("Deployment/boutique/a",)
    try:
        call.tool = "other"  # type: ignore[misc]
    except AttributeError:
        pass
    else:
        raise AssertionError("ProposedCall must be immutable")


def test_truncation_keeps_the_tail() -> None:
    change = "+  memory: 128Mi\n" * 200 + "+  privileged: true"
    text = _call(change=change).render()
    assert TRUNCATED in text
    assert "+  privileged: true" in text

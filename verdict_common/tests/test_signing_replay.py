"""Red team EF-05: a genuine signed pass from an earlier run or fix of the same incident must
not count as verified once the consumer names the run and the fix commit it expects."""

from pathlib import Path

import pytest

from verdict_common.signing import generate_key, load_key, sign, verified_pass

INC = "inc-0123456789ab"
RUN = "run-0123456789ab"
EARLIER_RUN = "run-ba9876543210"
COMMIT = "9d0e7c1a5b3f2e4d6c8a0b1f3e5d7c9a1b2c3d4e"
EARLIER_COMMIT = "3a131958e8b4a76f3424c37c9eaf0e0835ef56ae"


@pytest.fixture
def key(tmp_path: Path) -> bytes:
    return load_key(generate_key(tmp_path / "k" / "verify.key"))


def _pass(key: bytes, **fields: object) -> dict:
    doc = {
        "schema_version": "2.0",
        "incident_id": INC,
        "run_id": RUN,
        "fix_commit": COMMIT,
        "contract": "oom",
        "pass": True,
        "checks": [{"name": "ready", "pass": True, "observed": 1, "threshold": 1, "detail": ""}],
    }
    doc.update(fields)
    return sign({k: v for k, v in doc.items() if v is not ...}, key=key, doc_type="verify")


def _check(doc: dict, key: bytes, **expect: object) -> bool:
    return verified_pass(doc, incident_id=INC, key=key, **expect)  # type: ignore[arg-type]


def test_genuine_pass_for_this_run_and_commit(key: bytes) -> None:
    assert _check(_pass(key), key, run_id=RUN, fix_commit=COMMIT)


def test_replay_from_an_earlier_run_is_refused(key: bytes) -> None:
    assert not _check(_pass(key, run_id=EARLIER_RUN), key, run_id=RUN, fix_commit=COMMIT)


def test_pass_for_another_fix_commit_is_refused(key: bytes) -> None:
    assert not _check(_pass(key, fix_commit=EARLIER_COMMIT), key, run_id=RUN, fix_commit=COMMIT)


@pytest.mark.parametrize("field", ["run_id", "fix_commit"])
def test_document_missing_a_required_binding_is_refused(key: bytes, field: str) -> None:
    """A pre-2.0 verify.json names neither: it can't prove which run or fix it verified."""
    assert not _check(_pass(key, **{field: ...}), key, run_id=RUN, fix_commit=COMMIT)


def test_null_fix_commit_never_matches(key: bytes) -> None:
    assert not _check(_pass(key, fix_commit=None), key, run_id=RUN, fix_commit=COMMIT)


@pytest.mark.parametrize("expect", [{"run_id": None}, {"fix_commit": None}, {"run_id": ""}])
def test_caller_asking_for_a_binding_without_a_value_is_refused(
    key: bytes, expect: dict[str, object]
) -> None:
    """Fail closed: a caller that meant to bind but lost its run or commit gets False."""
    assert not _check(_pass(key, fix_commit=None), key, **expect)
    assert not _check(_pass(key), key, **expect)


def test_bindings_are_optional_and_independent(key: bytes) -> None:
    assert _check(_pass(key), key)  # incident only, as before
    assert _check(_pass(key, fix_commit=EARLIER_COMMIT), key, run_id=RUN)
    assert not _check(_pass(key, run_id=EARLIER_RUN), key, run_id=RUN)


def test_rebinding_breaks_the_signature(key: bytes) -> None:
    """Editing an old pass to name this run invalidates it."""
    replay = _pass(key, run_id=EARLIER_RUN)
    assert not _check({**replay, "run_id": RUN}, key, run_id=RUN, fix_commit=COMMIT)


def test_incident_is_still_required(key: bytes) -> None:
    with pytest.raises(TypeError):
        verified_pass(_pass(key), run_id=RUN, fix_commit=COMMIT, key=key)  # type: ignore[call-arg]

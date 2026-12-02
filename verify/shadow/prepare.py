"""Offline half of a fix test: patch text in, either a clear refusal or the copy's objects.

    from verify.shadow.prepare import prepare_fixtest

    prepared = prepare_fixtest(patch_text, "oom", repo=Path("."))
    if not prepared.testable:
        show(prepared.reason_if_not)   # "not testable on a copy: ..."

Pass `live=kubectl_fetch()` (from `verify.shadow.drift`) to also refuse when the live target
or a ConfigMap it reads differs from Git (drift); without it nothing touches the cluster.

Bad agent input never raises; it becomes `testable=False` with a reason.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from verdict_common.ids import new_id
from verify.shadow.drift import Fetch, check_drift
from verify.shadow.manifests import ObjKey, apply_patch, parse_objects, read_tree
from verify.shadow.patchfile import PatchRejected
from verify.shadow.render import ShadowBundle, ShadowRenderError, render_shadow
from verify.shadow.scope import NOT_TESTABLE, decide

ID_PREFIX = "copy"
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Prepared:
    testable: bool
    reason_if_not: str | None
    fixtest_id: str
    target: ObjKey | None = None
    bundle: ShadowBundle | None = None


def _refused(fixtest_id: str, detail: str) -> Prepared:
    return Prepared(
        testable=False, reason_if_not=f"{NOT_TESTABLE}: {detail}", fixtest_id=fixtest_id
    )


def prepare_fixtest(
    patch: str,
    contract: str,
    repo: Path,
    rev: str = "HEAD",
    fixtest_id: str | None = None,
    live: Fetch | None = None,
) -> Prepared:
    """Validate `patch` against `platform/manifests/` at `rev` in `repo` and render the copy.

    Never raises: a bug or an unexpected input becomes a refusal (logged with its
    traceback), because the approval page must always get an answer. With `live`, the
    target and the ConfigMaps it reads are read from the cluster and compared with Git at
    `rev` once the scope check passes; any difference is a refusal.
    """
    fixtest_id = fixtest_id or new_id(ID_PREFIX)
    try:
        return _prepare(patch, contract, repo, rev, fixtest_id, live)
    except Exception as exc:  # noqa: BLE001 - last resort; logged, never swallowed silently
        log.exception("fix test %s: unexpected error while checking the fix", fixtest_id)
        return _refused(fixtest_id, f"internal error while checking the fix ({type(exc).__name__})")


def _prepare(
    patch: str, contract: str, repo: Path, rev: str, fixtest_id: str, live: Fetch | None
) -> Prepared:
    try:
        files = read_tree(repo, rev)
        before = parse_objects(files)
        after = parse_objects(apply_patch(files, patch))
    except PatchRejected as exc:
        return _refused(fixtest_id, exc.reason)

    decision = decide(before, after, contract)
    if not decision.testable or decision.target is None:
        return Prepared(testable=False, reason_if_not=decision.reason, fixtest_id=fixtest_id)

    if live is not None:
        drift = check_drift(decision.target, before, live)
        if not drift.ok:
            log.info("fix test %s: drift refusal %s", fixtest_id, "; ".join(drift.paths))
            return Prepared(testable=False, reason_if_not=drift.reason, fixtest_id=fixtest_id)

    try:
        bundle = render_shadow(
            target_after=after[decision.target],
            target_before=before[decision.target],
            configmaps_after={k: after[k] for k in decision.configmaps},
            all_after=after,
            fixtest_id=fixtest_id,
        )
    except ShadowRenderError as exc:
        return _refused(fixtest_id, str(exc))
    return Prepared(
        testable=True,
        reason_if_not=None,
        fixtest_id=fixtest_id,
        target=decision.target,
        bundle=bundle,
    )

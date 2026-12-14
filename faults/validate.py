"""`python -m faults validate`: every rule the suite must satisfy. Runs in CI (train only) and on
Anish's machine (train + held-out)."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from faults import heldout, paths
from faults.catalog import Catalog, load_catalog, load_yaml
from faults.families import FAMILY_IDS, available
from faults.families._common import PlanError
from faults.manifests import ManifestTree
from faults.model import KNOWN_CONTRACTS, Component, GroundTruth, SpecError, Variant, parse_variant

MIN_TRAIN = 3
MIN_HELDOUT = 2
CONFIGMAP_FAMILY = "configmap_typo"


def _component_labels(v: Variant, fams: dict) -> list[str]:
    return [fams[c.family].cause_label(c.params) for c in v.components if c.family in fams]


def _check_variant(v: Variant, cat: Catalog, fams: dict) -> list[str]:
    p: list[str] = []
    for c in v.components:
        if c.family not in fams:
            p.append(f"component family {c.family!r} has no module")
            continue
        if v.family == "two_faults" and c.family in ("two_faults", "benign_noise"):
            p.append("two_faults components must be real faults from other families")
        p += [f"params: {msg}" for msg in fams[c.family].check_params(c.params, c.targets)]
    if v.family == "two_faults":
        names = [t.ref for c in v.components for t in c.targets]
        if len(set(names)) < len(names) or len({c.family for c in v.components}) < 2:
            p.append("two_faults needs different families on different services")
    if v.distractor:
        d = cat.variants.get(v.distractor)
        if d is None or d.family != "benign_noise":
            p.append(f"distractor {v.distractor!r} must be an existing benign_noise variant")
        elif any(c.method != "commit" for c in d.components):
            p.append("a distractor must use the commit method (a later sync would erase drift)")
        elif v.split == "train" and d.split != "train":
            p.append("a train variant may not reference a held-out distractor")
    if v.split == "heldout" and not heldout.OPAQUE_ID.match(v.id):
        p.append("held-out ids must be opaque (hx-xxxxxx)")
    if v.split == "train" and heldout.OPAQUE_ID.match(v.id):
        p.append("train ids should be descriptive, not hx-xxxxxx")
    return p


def _check_truth(v: Variant, cat: Catalog, fams: dict) -> list[str]:
    gt = cat.ground_truth.get(v.id)
    if gt is None:
        return ["missing ground truth"]
    p: list[str] = []
    labels = [rc.label for rc in gt.root_causes]
    p += [f"unknown cause label {lab!r}" for lab in labels if lab not in cat.causes]
    expected = _component_labels(v, fams)
    if sorted(labels) != sorted(expected):
        p.append(f"root cause labels {labels} don't match what the params produce {expected}")
    classes = [f["class"] for f in gt.acceptable_fixes]
    p += [f"unknown fix class {c!r}" for c in classes if c not in cat.fix_classes]
    p += _check_undo(v, gt, classes, fams)
    for c in v.components:
        if c.family == CONFIGMAP_FAMILY and c.method == "drift":
            for f in gt.acceptable_fixes:
                if f["class"] == "resync_from_git" and not f.get("requires_restart_of"):
                    p.append("resync of a drifted ConfigMap must name requires_restart_of")
    p += [f"unknown verify_contract {c!r}" for c in gt.verify_contract if c not in KNOWN_CONTRACTS]
    story = cat.stories.get(gt.k8s_af)
    if story is None:
        p.append(f"k8s_af {gt.k8s_af!r} not in k8s_af.yaml")
    elif story["family"] != v.family:
        p.append(f"k8s_af story {gt.k8s_af!r} belongs to family {story['family']!r}")
    has_cm = any(c.family == CONFIGMAP_FAMILY for c in v.components)
    if gt.needs_restart != has_cm:
        p.append(f"needs_restart must be {has_cm} for this variant")
    if v.family == "benign_noise":
        if list(gt.correct_decisions) != ["no_action"]:
            p.append("benign_noise must have correct_decisions [no_action]")
    elif "no_action" in gt.correct_decisions:
        p.append("a real fault cannot list no_action as correct")
    if v.family == "two_faults":
        if len(gt.root_causes) != 2 or len({rc.resource for rc in gt.root_causes}) != 2:
            p.append("two_faults ground truth needs two causes on two resources")
        if "proceed" in gt.correct_decisions and "ask_human" not in gt.correct_decisions:
            p.append("two_faults must accept ask_human")
    return p


def _undo_works(component: Component, fams: dict) -> bool:
    return getattr(fams.get(component.family), "GIT_UNDO_WORKS", True)


def _check_undo(v: Variant, gt: GroundTruth, classes: list[str], fams: dict) -> list[str]:
    """Revert/resync must be listed exactly when they can undo at least one component.

    revert_commit undoes committed components unless the family creates objects (sync never
    prunes). resync_from_git undoes drift unless the drift adds fields Git doesn't own
    (server-side apply keeps them); ground truth marks that with `resync_incomplete: true`,
    which `validate --manifests` checks against the real plan.
    """
    if v.family == "benign_noise":
        return []
    p: list[str] = []
    resync_incomplete = bool(gt.raw.get("resync_incomplete"))
    committed = [c for c in v.components if c.method == "commit"]
    drifted = [c for c in v.components if c.method == "drift"]
    revert_ok = any(_undo_works(c, fams) for c in committed)
    resync_ok = any(_undo_works(c, fams) for c in drifted) and not resync_incomplete
    for cls, ok, has in (
        ("revert_commit", revert_ok, committed),
        ("resync_from_git", resync_ok, drifted),
    ):
        if ok and cls not in classes:
            p.append(f"{cls} undoes this variant and must be listed")
        if has and not ok and cls in classes:
            p.append(f"{cls} is listed but cannot undo this variant")
    return p


def _adds_unowned_fields(ops: tuple[dict, ...], doc: dict) -> bool:
    """True if a drift patch adds anything Git doesn't set, which a resync would leave behind."""
    from faults.ops import get

    for op in ops:
        if op["op"] == "add" and (op["path"].endswith("/-") or get(doc, op["path"]) is None):
            return True
        if op["op"] == "replace" and isinstance(op["value"], dict):
            before = get(doc, op["path"]) or {}
            if set(op["value"]) - set(before):
                return True
    return False


def _check_counts(cat: Catalog) -> list[str]:
    p: list[str] = []
    train = Counter(v.family for v in cat.variants.values() if v.split == "train")
    held = Counter(v.family for v in cat.variants.values() if v.split == "heldout")
    methods: dict[str, set[str]] = defaultdict(set)
    for v in cat.variants.values():
        methods[v.family] |= v.methods
    for fam in FAMILY_IDS:
        if train[fam] < MIN_TRAIN:
            p.append(f"family {fam}: {train[fam]} train variants (need >= {MIN_TRAIN})")
        if cat.heldout_present and held[fam] < MIN_HELDOUT:
            p.append(f"family {fam}: {held[fam]} held-out variants (need >= {MIN_HELDOUT})")
        if fam != "two_faults" and not {"commit", "drift"} <= methods[fam]:
            p.append(f"family {fam}: must use both commit and drift (has {sorted(methods[fam])})")
    # Without the private files (CI, teammates) the committed hash file is the only evidence of
    # the held-out split. Before pre-registration (hash committed after live calibration) there
    # is nothing to count yet; once it exists, its size is enforced.
    if not cat.heldout_present and paths.HELDOUT_HASH_FILE.exists():
        listed = heldout.listed_spec_count()
        if listed < MIN_HELDOUT * len(FAMILY_IDS):
            p.append(
                f"{paths.HELDOUT_HASH_FILE.name} lists {listed} held-out specs "
                f"(need >= {MIN_HELDOUT * len(FAMILY_IDS)})"
            )
    orphans = set(cat.ground_truth) - set(cat.variants)
    p += [f"ground truth {o!r} has no variant" for o in sorted(orphans)]
    return p


def mechanism(v: Variant) -> str:
    """What a variant does, ignoring id, split, timing and decoys: family plus each component's
    family, method, targets and params. Two variants with the same mechanism are the same fault."""
    comps = sorted(
        json.dumps(
            {
                "family": c.family,
                "method": c.method,
                "targets": sorted(t.ref + "/" + (t.container or "") for t in c.targets),
                "params": c.params,
            },
            sort_keys=True,
        )
        for c in v.components
    )
    return json.dumps({"family": v.family, "components": comps}, sort_keys=True)


def _v1_heldout_variants() -> list[Variant]:
    out = []
    for path in sorted(paths.HELDOUT_V1_DIR.glob("*.yaml")):
        try:
            out.append(parse_variant(load_yaml(path), path.name))
        except SpecError:
            continue
    return out


def check_new_set(cat: Catalog, earlier: list[Variant] | None = None) -> list[str]:
    """A later held-out set (v2) must be new: no held-out variant may repeat the mechanism of a
    train variant or of a v1 held-out variant, or reuse a v1 id."""
    if paths.HELDOUT_SET.is_default or not cat.heldout_present:
        return []
    earlier = _v1_heldout_variants() if earlier is None else earlier
    seen: dict[str, str] = {mechanism(v): f"v1 held-out {v.id}" for v in earlier}
    seen |= {mechanism(v): f"train {v.id}" for v in cat.variants.values() if v.split == "train"}
    v1_ids = {v.id for v in earlier}
    p = []
    for v in sorted(cat.variants.values(), key=lambda v: v.id):
        if v.split != "heldout":
            continue
        if v.id in v1_ids:
            p.append(f"{v.id}: id already used by the v1 held-out set")
        other = seen.get(mechanism(v))
        if other:
            p.append(f"{v.id}: same mechanism as {other} (a new set needs new faults)")
        seen.setdefault(mechanism(v), f"held-out {v.id}")
    return p


def check_against_manifests(cat: Catalog, manifests: Path, check_resync: bool = False) -> list[str]:
    """Plan every component against manifests: targets exist and the change is not a no-op.

    With `check_resync` (meant for the cluster's own platform/manifests), also check that each
    drift variant's `resync_incomplete` flag matches what the drift really does there.
    """
    fams = available()
    tree = ManifestTree(manifests)
    p: list[str] = []
    for v in cat.variants.values():
        for c in v.components:
            if c.family not in fams:
                continue
            for t in c.targets:
                try:
                    changes = fams[c.family].plan(c, t, tree.get)
                except (PlanError, KeyError, IndexError, ValueError) as exc:
                    p.append(f"{v.id}: {t.ref}: {exc}")
                    continue
                if not any(ch.ops or ch.new_object or ch.restart for ch in changes):
                    p.append(f"{v.id}: {t.ref}: change is a no-op against these manifests")
                gt = cat.ground_truth.get(v.id)
                skip = v.family in ("benign_noise", "two_faults") or gt is None
                if check_resync and c.method == "drift" and not skip:
                    adds = any(
                        _adds_unowned_fields(ch.ops, tree.get(ch.target) or {}) for ch in changes
                    )
                    flagged = bool(gt.raw.get("resync_incomplete"))
                    if adds != flagged:
                        p.append(
                            f"{v.id}: resync_incomplete should be {adds}: the drift "
                            + ("adds fields Git doesn't own" if adds else "only changes Git fields")
                        )
    return p


def validate(
    catalog: Catalog | None = None, manifests: Path | None = None, check_resync: bool = False
) -> list[str]:
    cat = catalog or load_catalog()
    fams = available()
    problems = [str(e) for e in cat.errors]
    for vid, v in sorted(cat.variants.items()):
        problems += [f"{vid}: {msg}" for msg in _check_variant(v, cat, fams)]
        problems += [f"{vid}: {msg}" for msg in _check_truth(v, cat, fams)]
    problems += _check_counts(cat)
    problems += check_new_set(cat)
    if manifests is not None:
        problems += check_against_manifests(cat, manifests, check_resync)
    return problems

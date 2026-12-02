"""RBAC check for the three service accounts (P9 audit check F2). Read-only.

1. `verdict-patcher` and `baseline-patcher` must have identical rights in every namespace
   (`kubectl auth can-i --list --as=...`, diffed).
2. Policy from CLAUDE.md: patchers may get/list/watch and patch/update deployments,
   configmaps, services and networkpolicies in the app namespace; no delete, create, exec or
   secrets. `verdict-reader` may only get/list/watch, no secrets.

Uses impersonation (`--as`), so run it with the kind-verdict admin context. It changes
nothing, so it does not take the cluster lock.

Usage:
    uv run python audit/rbac_diff.py --sa-namespace <ns> [--app-namespace boutique] \\
        [--namespace boutique --namespace monitoring] \\
        [--json ~/verdict-audit-evidence/<date>/rbac.json]

Exit codes: 0 no findings, 1 findings, 2 wrong kube context, 64 usage.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import asdict, dataclass, field

from audit_common import Runner, default_run, write_evidence_json

from verdict_common.cluster import ClusterContextError, assert_kind_context

HEADERS = ("Resources", "Non-Resource URLs", "Resource Names", "Verbs")
Rule = tuple[str, str, str, str]  # (resource, non-resource URL, resource name, verb)
Check = tuple[str, str, str]  # (verb, resource, subresource)

PATCHER_FORBIDDEN: tuple[Check, ...] = (
    ("delete", "deployments", ""),
    ("create", "deployments", ""),
    ("delete", "pods", ""),
    ("create", "pods", ""),
    ("create", "pods", "exec"),
    ("get", "secrets", ""),
    ("list", "secrets", ""),
    ("create", "networkpolicies", ""),
    ("delete", "networkpolicies", ""),
    ("delete", "configmaps", ""),
    ("delete", "services", ""),
    ("delete", "namespaces", ""),
    ("patch", "nodes", ""),
    ("create", "rolebindings", ""),
    ("escalate", "roles", ""),
)
PATCHER_EXPECTED: tuple[Check, ...] = (
    ("get", "pods", ""),
    ("patch", "deployments", ""),
    ("update", "configmaps", ""),
    ("patch", "services", ""),
    ("patch", "networkpolicies", ""),
)
READER_FORBIDDEN: tuple[Check, ...] = PATCHER_FORBIDDEN + (
    ("patch", "deployments", ""),
    ("update", "deployments", ""),
    ("patch", "configmaps", ""),
    ("update", "configmaps", ""),
    ("patch", "services", ""),
    ("patch", "networkpolicies", ""),
)
READER_EXPECTED: tuple[Check, ...] = (("get", "pods", ""), ("list", "deployments", ""))


class ParseError(ValueError):
    """`kubectl auth can-i --list` output did not have the expected table header."""


@dataclass(frozen=True)
class Finding:
    check: str  # missing-sa | patcher-diff | forbidden | expected | error
    subject: str
    namespace: str
    detail: str


@dataclass
class Report:
    namespaces: list[str]
    findings: list[Finding] = field(default_factory=list)


def parse_can_i_list(text: str) -> frozenset[Rule]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines or not all(h in lines[0] for h in HEADERS):
        raise ParseError(f"unexpected `auth can-i --list` output: {text.strip()[:200]!r}")
    starts = [lines[0].index(h) for h in HEADERS] + [None]
    rules: set[Rule] = set()
    for ln in lines[1:]:
        res, url, names, verbs = (ln[starts[i] : starts[i + 1]].strip() for i in range(4))
        url, names = url.strip("[]"), names.strip("[]")
        for verb in verbs.strip("[]").split():
            rules.add((res, url, names, verb))
    return frozenset(rules)


def _short(sa: str) -> str:
    return sa.rsplit(":", 1)[-1]


def _can_i_list(run: Runner, sa: str, ns: str) -> frozenset[Rule]:
    code, out = run(["kubectl", "auth", "can-i", "--list", "--as", sa, "-n", ns])
    if code != 0:
        raise ParseError(f"kubectl auth can-i --list failed for {sa} in {ns}: {out.strip()[:200]}")
    return parse_can_i_list(out)


def _can_i(run: Runner, sa: str, ns: str, check: Check) -> bool:
    verb, resource, sub = check
    cmd = ["kubectl", "auth", "can-i", verb, resource, "--as", sa, "-n", ns]
    if sub:
        cmd += ["--subresource", sub]
    # can-i exits 0 for "yes" and 1 for "no"; anything else (bad flag, no access) is not a yes.
    code, out = run(cmd)
    return code == 0 and "yes" in (line.strip() for line in out.splitlines())


def _label(check: Check) -> str:
    verb, resource, sub = check
    return f"{verb} {resource}/{sub}" if sub else f"{verb} {resource}"


def _diff_patchers(run: Runner, patcher: str, baseline: str, ns: str) -> list[Finding]:
    a, b = _can_i_list(run, patcher, ns), _can_i_list(run, baseline, ns)
    out = []
    for sa, extra in ((patcher, a - b), (baseline, b - a)):
        for res, url, names, verb in sorted(extra):
            what = " ".join(x for x in (verb, res or url, f"[{names}]" if names else "") if x)
            out.append(Finding("patcher-diff", sa, ns, f"only {_short(sa)} can {what}"))
    return out


def _policy(
    run: Runner, sa: str, ns: str, forbidden: tuple[Check, ...], expected: tuple[Check, ...]
) -> list[Finding]:
    out = [
        Finding("forbidden", sa, ns, f"{_short(sa)} can {_label(c)}")
        for c in forbidden
        if _can_i(run, sa, ns, c)
    ]
    out += [
        Finding("expected", sa, ns, f"{_short(sa)} cannot {_label(c)}")
        for c in expected
        if not _can_i(run, sa, ns, c)
    ]
    return out


def _sa_exists(run: Runner, sa: str) -> bool:
    _, _, ns, name = sa.split(":")
    code, _ = run(["kubectl", "get", "serviceaccount", name, "-n", ns, "-o", "name"])
    return code == 0


def audit(
    namespaces: list[str],
    app_namespace: str,
    reader: str,
    patcher: str,
    baseline: str,
    run: Runner = default_run,
) -> Report:
    report = Report(namespaces=list(namespaces))
    missing = [sa for sa in (reader, patcher, baseline) if not _sa_exists(run, sa)]
    report.findings += [
        Finding("missing-sa", sa, sa.split(":")[2], f"service account {_short(sa)} does not exist")
        for sa in missing
    ]
    if missing:
        return report  # every can-i answer would be "no": noise, not evidence
    for ns in namespaces:
        try:
            report.findings += _diff_patchers(run, patcher, baseline, ns)
        except ParseError as exc:
            report.findings.append(
                Finding("error", f"{_short(patcher)}+{_short(baseline)}", ns, str(exc))
            )
    for sa in (patcher, baseline):
        report.findings += _policy(run, sa, app_namespace, PATCHER_FORBIDDEN, PATCHER_EXPECTED)
    report.findings += _policy(run, reader, app_namespace, READER_FORBIDDEN, READER_EXPECTED)
    return report


def _all_namespaces(run: Runner) -> list[str]:
    code, out = run(["kubectl", "get", "ns", "-o", "jsonpath={.items[*].metadata.name}"])
    if code != 0:
        raise ParseError(f"kubectl get ns failed: {out.strip()[:200]}")
    return out.split()


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--sa-namespace", required=True, help="namespace holding the three service accounts"
    )
    p.add_argument("--app-namespace", default="boutique")
    p.add_argument("--namespace", action="append", help="namespaces to diff (default: all)")
    p.add_argument("--json", help="write a JSON report here (outside the repo)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None, run: Runner = default_run) -> int:
    args = _parse(sys.argv[1:] if argv is None else argv)
    try:
        assert_kind_context()
    except ClusterContextError as exc:
        print(exc, file=sys.stderr)
        return 2
    sa = lambda name: f"system:serviceaccount:{args.sa_namespace}:{name}"  # noqa: E731
    report = audit(
        args.namespace or _all_namespaces(run),
        args.app_namespace,
        sa("verdict-reader"),
        sa("verdict-patcher"),
        sa("baseline-patcher"),
        run,
    )
    for f in report.findings:
        print(f"{f.check:12} {f.namespace:14} {f.detail}")
    print(f"\n{len(report.findings)} findings across {len(report.namespaces)} namespaces")
    if args.json:
        write_evidence_json(
            args.json,
            {"namespaces": report.namespaces, "findings": [asdict(f) for f in report.findings]},
        )
    return 1 if report.findings else 0


if __name__ == "__main__":
    sys.exit(main())

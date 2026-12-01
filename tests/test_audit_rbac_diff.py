"""audit/rbac_diff.py: verdict-patcher vs baseline-patcher rights, with a fake kubectl runner."""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "audit"))

import rbac_diff  # noqa: E402

# Real `kubectl auth can-i --list` layout; the parser keys on header positions.
LIST_PATCHER = """\
Resources         Non-Resource URLs  Resource Names  Verbs
selfsubject.k8s   []                 []              [create]
deployments.apps  []                 []              [get list watch patch update]
configmaps        []                 []              [get list watch patch update]
                  [/api/*]           []              [get]
"""

# Same table, but the configmaps row (just above the /api/* row) also grants delete.
_API_ROW = "\n" + " " * 18 + "[/api/*]"
LIST_PATCHER_EXTRA = LIST_PATCHER.replace("update]" + _API_ROW, "update delete]" + _API_ROW)
assert LIST_PATCHER_EXTRA != LIST_PATCHER

SA_V = "system:serviceaccount:verdict:verdict-patcher"
SA_B = "system:serviceaccount:verdict:baseline-patcher"
SA_R = "system:serviceaccount:verdict:verdict-reader"


def test_parse_can_i_list_splits_columns_and_verbs() -> None:
    rules = rbac_diff.parse_can_i_list(LIST_PATCHER)
    assert ("deployments.apps", "", "", "patch") in rules
    assert ("configmaps", "", "", "get") in rules
    assert ("", "/api/*", "", "get") in rules
    assert len([r for r in rules if r[0] == "deployments.apps"]) == 5


def test_parse_can_i_list_rejects_unexpected_output() -> None:
    with pytest.raises(rbac_diff.ParseError):
        rbac_diff.parse_can_i_list("error: You must be logged in to the server (Unauthorized)\n")


class FakeKubectl:
    """Answers `auth can-i` calls from canned tables; records every call."""

    def __init__(
        self,
        lists: dict[str, str],
        allowed: dict[str, set[tuple[str, ...]]],
        missing_sas: frozenset[str] = frozenset(),
    ):
        self.lists = lists
        self.allowed = allowed
        self.missing_sas = missing_sas
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> tuple[int, str]:
        self.calls.append(cmd)
        if cmd[1:3] == ["get", "serviceaccount"]:
            name = cmd[3]
            return (
                (1, f'serviceaccounts "{name}" not found')
                if name in self.missing_sas
                else (0, name)
            )
        sa = cmd[cmd.index("--as") + 1]
        if "--list" in cmd:
            return 0, self.lists[sa]
        verb, resource = cmd[3], cmd[4]
        sub = cmd[cmd.index("--subresource") + 1] if "--subresource" in cmd else ""
        ok = (verb, resource, sub) in self.allowed.get(sa, set())
        return (0, "yes\n") if ok else (1, "no\n")


PATCHER_OK = {
    ("get", "pods", ""),
    ("patch", "deployments", ""),
    ("update", "configmaps", ""),
    ("patch", "networkpolicies", ""),
    ("patch", "services", ""),
}
READER_OK = {("get", "pods", ""), ("list", "deployments", "")}


def _run(fake: FakeKubectl) -> rbac_diff.Report:
    return rbac_diff.audit(
        namespaces=["boutique"],
        app_namespace="boutique",
        reader=SA_R,
        patcher=SA_V,
        baseline=SA_B,
        run=fake,
    )


def test_identical_rights_and_policy_respected_gives_no_findings() -> None:
    fake = FakeKubectl(
        {SA_V: LIST_PATCHER, SA_B: LIST_PATCHER, SA_R: LIST_PATCHER},
        {SA_V: PATCHER_OK, SA_B: PATCHER_OK, SA_R: READER_OK},
    )
    report = _run(fake)
    assert report.findings == []
    assert all("--as" in c for c in fake.calls if "can-i" in c)


def test_extra_rule_on_one_patcher_is_a_finding() -> None:
    fake = FakeKubectl(
        {SA_V: LIST_PATCHER, SA_B: LIST_PATCHER_EXTRA, SA_R: LIST_PATCHER},
        {SA_V: PATCHER_OK, SA_B: PATCHER_OK, SA_R: READER_OK},
    )
    findings = _run(fake).findings
    assert len(findings) == 1
    assert findings[0].check == "patcher-diff"
    assert "baseline-patcher" in findings[0].detail and "delete" in findings[0].detail


def test_forbidden_right_is_a_finding() -> None:
    fake = FakeKubectl(
        {SA_V: LIST_PATCHER, SA_B: LIST_PATCHER, SA_R: LIST_PATCHER},
        {SA_V: PATCHER_OK, SA_B: PATCHER_OK | {("create", "pods", "exec")}, SA_R: READER_OK},
    )
    findings = _run(fake).findings
    assert [(f.check, f.subject) for f in findings] == [("forbidden", SA_B)]
    assert "create pods/exec" in findings[0].detail


def test_missing_expected_right_is_a_finding() -> None:
    fake = FakeKubectl(
        {SA_V: LIST_PATCHER, SA_B: LIST_PATCHER, SA_R: LIST_PATCHER},
        {SA_V: PATCHER_OK - {("patch", "deployments", "")}, SA_B: PATCHER_OK, SA_R: READER_OK},
    )
    findings = _run(fake).findings
    assert [(f.check, f.subject) for f in findings] == [("expected", SA_V)]


def test_reader_must_not_write() -> None:
    fake = FakeKubectl(
        {SA_V: LIST_PATCHER, SA_B: LIST_PATCHER, SA_R: LIST_PATCHER},
        {SA_V: PATCHER_OK, SA_B: PATCHER_OK, SA_R: READER_OK | {("patch", "deployments", "")}},
    )
    findings = _run(fake).findings
    assert [(f.check, f.subject) for f in findings] == [("forbidden", SA_R)]


def test_main_exits_2_on_wrong_context(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise rbac_diff.ClusterContextError("current kube context is 'prod'")

    monkeypatch.setattr(rbac_diff, "assert_kind_context", refuse)
    assert rbac_diff.main(["--sa-namespace", "verdict"]) == 2


def test_missing_service_accounts_are_reported_once_not_as_policy_noise() -> None:
    fake = FakeKubectl(
        {SA_V: LIST_PATCHER, SA_B: LIST_PATCHER, SA_R: LIST_PATCHER},
        {SA_V: PATCHER_OK, SA_B: PATCHER_OK, SA_R: READER_OK},
        missing_sas=frozenset({"verdict-reader", "verdict-patcher", "baseline-patcher"}),
    )
    findings = _run(fake).findings
    assert [(f.check, f.subject) for f in findings] == [
        ("missing-sa", SA_R),
        ("missing-sa", SA_V),
        ("missing-sa", SA_B),
    ]
    assert not any("can-i" in c for c in fake.calls)

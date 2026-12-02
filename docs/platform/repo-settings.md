# Repo settings (owner: Anish)

What is configured on `MarvinRidgeMT/verdict-live`, why, and how to check or change it. Sections 1 to 4 were applied on 2026-12-01; section 5 waits for P2; section 6 waits for the repo going public. The org is on the GitHub **Team** plan, so branch protection and push rulesets work on the private repo.

```bash
REPO=MarvinRidgeMT/verdict-live
```

Check everything at once:

```bash
gh api "repos/$REPO/branches/main/protection" --jq '{checks: .required_status_checks.checks, strict: .required_status_checks.strict, force: .allow_force_pushes.enabled, deletions: .allow_deletions.enabled, admins: .enforce_admins.enabled, reviews: .required_pull_request_reviews.required_approving_review_count}'
gh api "repos/$REPO/rulesets" --jq '.[] | {id, name, target, enforcement}'
gh api "repos/$REPO" --jq '{visibility, delete_branch_on_merge}'
gh api "repos/$REPO/actions/permissions/workflow"
```

## 1. Branch protection on `main` (applied)

| Setting | Value |
|---|---|
| Required check | `fast-ci` (job name in `.github/workflows/ci.yml`), `app_id` 15368 = GitHub Actions |
| Require a PR | yes, 0 approvals |
| Up to date with `main` before merge (`strict`) | no |
| Force-push / delete `main` | blocked |
| Applies to admins (`enforce_admins`) | no |

Why these values:
- `app_id` 15368 means only an Actions run satisfies the check, not a status anyone posts through the API.
- 0 approvals keeps six days of parallel work moving. Raise it to 1 if review matters more than speed.
- `strict: false` because with many parallel PRs, strict mode turns into constant rebasing. CI also runs on `main` after every merge.
- Admins aren't bound, so Anish can land the reveal commit or an emergency fix. All three collaborators are admins, so in practice anyone *can* push to `main` directly; the rule is that nobody does except for those two cases.

To re-apply (or change a value):

```bash
gh api -X PUT "repos/$REPO/branches/main/protection" --input - <<'EOF'
{
  "required_status_checks": { "strict": false, "checks": [ { "context": "fast-ci", "app_id": 15368 } ] },
  "enforce_admins": false,
  "required_pull_request_reviews": {
    "required_approving_review_count": 0,
    "dismiss_stale_reviews": false,
    "require_code_owner_reviews": false
  },
  "restrictions": null,
  "required_linear_history": false,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": false
}
EOF
```

## 2. Lock the guards themselves (applied)

A PR runs its own copy of the guards and workflows, so a PR that loosens them (an allowlist line, a `.gitleaks.toml` exception, an env var in `ci.yml`) would turn its own check green. With many agent sessions "fixing CI", that's the likeliest way the guards quietly stop working. A **push ruleset** named `lock CI guards` (id `28484268`) rejects any push, on any branch, that touches:

- `scripts/guards/**`
- `scripts/ci/**`
- `.github/workflows/**`
- `.gitleaks.toml`
- `.pre-commit-config.yaml`

It has **no bypass**: all three collaborators are admins, so an admin bypass would exempt everyone. Verified on 2026-12-01: a push to a new branch that changed `.gitleaks.toml` was rejected with "File path is restricted" and no branch was created. Docs: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets

**To change a guard on purpose** (Anish only): disable the ruleset, push, re-enable. The toggle shows up in the repo's audit log.

```bash
gh api -X PUT "repos/$REPO/rulesets/28484268" -f enforcement=disabled
# push the guard change, get it merged
gh api -X PUT "repos/$REPO/rulesets/28484268" -f enforcement=active
```

If a teammate's push is rejected with "File path is restricted", their change touches a guard file: ask Anish, don't work around it.

## 3. Auto-delete merged branches (applied)

`delete_branch_on_merge` is on. To re-apply: `gh repo edit "$REPO" --delete-branch-on-merge`.

## 4. Actions: read-only default token (already set)

`default_workflow_permissions` is `read` and workflows can't approve PRs. The workflows also declare `permissions: contents: read` themselves. To re-apply:

```bash
gh api -X PUT "repos/$REPO/actions/permissions/workflow" -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false
```

## 5. Pending: lock `faults/heldout.sha256` once P2 commits it

The manifest belongs in the ruleset, but a path restriction also blocks *creating* the file, so it stays out until P2 has committed it to `main` with every held-out hash. Then (Anish):

```bash
gh api -X PUT "repos/$REPO/rulesets/28484268" --input - <<'EOF'
{ "rules": [ { "type": "file_path_restriction", "parameters": { "restricted_file_paths": [
  "scripts/guards/**", "scripts/ci/**", ".github/workflows/**",
  ".gitleaks.toml", ".pre-commit-config.yaml", "faults/heldout.sha256" ] } } ] }
EOF
```

After that, any further manifest update needs the disable/re-enable dance from section 2. Until then, review any diff to the manifest by eye.

## 6. Pending: after the repo goes public

Before flipping to public, run `make prepublic-scan`. It fetches every branch and PR ref (`refs/pull/*/head`, which also go public) and runs the guards and gitleaks over all of them. Anything found on a pushed commit counts as leaked: rotate the key or re-draw that held-out part. Then delete stale branches and close or delete PRs that carried it.

Once public, turn on secret scanning and push protection (free on public repos), a second net behind gitleaks:

```bash
gh api -X PATCH "repos/$REPO" --input - <<'EOF'
{ "security_and_analysis": {
    "secret_scanning": { "status": "enabled" },
    "secret_scanning_push_protection": { "status": "enabled" } } }
EOF
```

## 7. In the repo

- `.github/pull_request_template.md`: what changed, contracts touched (yes/no), tests run, screenshots or run folders.
- `.github/CODEOWNERS`: Anish owns platform/, faults/, verify/, incident/, mcp_read/, eval/ (verdict_eval), contracts/, verdict_common/, the guards and CI. Sid and Abhinav add their own directories. With `require_code_owner_reviews: false` CODEOWNERS only *requests* reviews. Making them blocking isn't worth it: GitHub doesn't count a code owner's approval of their own PR, and Anish owns most directories, so every one of his PRs would then need Sid's or Abhinav's approval.
- `.github/ISSUE_TEMPLATE/contract-change.md`: "Contract change request".

# Recommended repo settings (Anish applies these)

Nothing here has been applied. Read, then run the commands yourself. The org is on the GitHub **Team** plan, so branch protection works on the private repo now. Checked 2026-11-30: `main` is unprotected and auto-delete of merged branches is off.

```bash
REPO=MarvinRidgeMT/verdict-live
```

## 1. Branch protection on `main`

Require a PR and a green **fast-ci** check (the job name in `.github/workflows/ci.yml`). No force-push, no deletion. Admins aren't forced (`enforce_admins: false`), so you can still land the reveal commit or an emergency fix. 0 required approvals keeps six days of parallel work moving; raise it to 1 if review matters more than speed. `strict: false` means a PR doesn't have to be rebased onto the latest `main` before merging. With many parallel PRs, strict mode turns into constant rebasing. CI also runs on `main` after every merge.

```bash
gh api -X PUT "repos/$REPO/branches/main/protection" --input - <<'EOF'
{
  "required_status_checks": { "strict": false, "checks": [ { "context": "fast-ci" } ] },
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

`fast-ci` must have run at least once (it has, on `anish/ci`) for GitHub to offer it as a check. If the API rejects `checks`, replace it with `"contexts": ["fast-ci"]`.

Check:

```bash
gh api "repos/$REPO/branches/main/protection" --jq '{checks: .required_status_checks.checks, force: .allow_force_pushes.enabled, reviews: .required_pull_request_reviews.required_approving_review_count}'
```

## 2. Auto-delete merged branches

```bash
gh repo edit "$REPO" --delete-branch-on-merge
```

## 3. Actions: read-only default token

The workflows already declare `permissions: contents: read`. This makes it the default for any new workflow too.

```bash
gh api -X PUT "repos/$REPO/actions/permissions/workflow" -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false
```

## 4. After the repo goes public: secret scanning and push protection

Free on public repos. A second net behind gitleaks.

```bash
gh api -X PATCH "repos/$REPO" --input - <<'EOF'
{ "security_and_analysis": {
    "secret_scanning": { "status": "enabled" },
    "secret_scanning_push_protection": { "status": "enabled" } } }
EOF
```

Before flipping to public, run `make guards secrets` on `main`; both scan the full history.

## 5. Already in the repo (this PR)

- `.github/pull_request_template.md`: what changed, contracts touched (yes/no), tests run, screenshots or run folders.
- `.github/CODEOWNERS`: Anish owns platform/, faults/, verify/, incident/, mcp_read/, eval/ (verdict_eval), contracts/, verdict_common/, the guards and CI. Sid and Abhinav add their own directories. With `require_code_owner_reviews: false` CODEOWNERS only *requests* reviews; set it to `true` in step 1 to make them blocking.
- `.github/ISSUE_TEMPLATE/contract-change.md`: "Contract change request".

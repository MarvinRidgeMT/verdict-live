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

`fast-ci` must have run at least once (it has, on `anish/ci`) for GitHub to offer it as a check. `app_id` 15368 is GitHub Actions: only an Actions run can satisfy the check, not a status anyone posts through the API. If the API rejects `checks`, replace it with `"contexts": ["fast-ci"]`.

Check:

```bash
gh api "repos/$REPO/branches/main/protection" --jq '{checks: .required_status_checks.checks, force: .allow_force_pushes.enabled, reviews: .required_pull_request_reviews.required_approving_review_count}'
```

Trade-off you're choosing: 0 approvals and `enforce_admins: false` keep six days of parallel work fast, but they mean nothing *forces* a second pair of eyes. Section 1b covers the one place that matters most.

## 1b. Lock the guards themselves (recommended, after this PR merges)

A PR runs its own copy of the guards and workflows, so a PR that loosens them (an allowlist line, a `.gitleaks.toml` exception, a dropped line in `faults/heldout.sha256`, an env var in `ci.yml`) turns its own check green. With many agent sessions "fixing CI", that's the likeliest way the guards quietly stop working. A **push ruleset** with "Restrict file paths" rejects any push that touches these files. It's available on the Team plan for private repos (docs checked 2026-12-01: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets).

All three of you are repo admins, so an admin bypass would exempt everyone. This ruleset therefore has **no bypass**. To change a guard on purpose, disable the ruleset, push, and re-enable it; the toggle shows up in the repo's audit log.

```bash
gh api -X POST "repos/$REPO/rulesets" --input - <<'EOF'
{
  "name": "lock CI guards",
  "target": "push",
  "enforcement": "active",
  "bypass_actors": [],
  "rules": [
    { "type": "file_path_restriction",
      "parameters": { "restricted_file_paths": [
        "scripts/guards/**", "scripts/ci/**", ".github/workflows/**",
        ".gitleaks.toml", ".pre-commit-config.yaml", "faults/heldout.sha256"
      ] } }
  ]
}
EOF
```

Including `faults/heldout.sha256` means P2 must register all hashes *before* you enable this (or disable/re-enable around each update). If the API rejects the body, create it in Settings → Rules → Rulesets → New push ruleset → Restrict file paths, with the same paths.

Disable / re-enable later:

```bash
ID=$(gh api "repos/$REPO/rulesets" --jq '.[] | select(.name=="lock CI guards") | .id')
gh api -X PUT "repos/$REPO/rulesets/$ID" -f enforcement=disabled
gh api -X PUT "repos/$REPO/rulesets/$ID" -f enforcement=active
```

The lighter alternative is `"require_code_owner_reviews": true` in step 1. But GitHub doesn't count a code owner's approval of their own PR, and you own most directories in CODEOWNERS, so every one of your PRs would then need Sid's or Abhinav's approval.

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

Before flipping to public, run `make prepublic-scan`. It fetches every branch and PR ref (`refs/pull/*/head`, which also go public) and runs the guards and gitleaks over all of them. Anything found on a pushed commit counts as leaked: rotate the key or re-draw that held-out part. Then delete stale branches and close or delete PRs that carried it.

## 5. Already in the repo (this PR)

- `.github/pull_request_template.md`: what changed, contracts touched (yes/no), tests run, screenshots or run folders.
- `.github/CODEOWNERS`: Anish owns platform/, faults/, verify/, incident/, mcp_read/, eval/ (verdict_eval), contracts/, verdict_common/, the guards and CI. Sid and Abhinav add their own directories. With `require_code_owner_reviews: false` CODEOWNERS only *requests* reviews; set it to `true` in step 1 to make them blocking.
- `.github/ISSUE_TEMPLATE/contract-change.md`: "Contract change request".

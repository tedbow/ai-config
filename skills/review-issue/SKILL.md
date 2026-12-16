---
name: review-issue
description: This skill should be used when the user asks to "review a drupal.org issue", "review an issue", "review a gitlab issue", "review a github pr", "check issue status", "analyze a merge request", or wants to examine a Drupal.org issue, GitLab issue, or GitHub PR's code changes, discussion, and CI status.
version: 2.4.0
---

# Issue Review Skill

You are reviewing a Drupal.org issue, GitLab issue, or GitHub PR to provide comprehensive feedback on code changes, discussion context, and CI status.

## Workflow

### 1. Get Issue Identifier

First, determine the issue source:

**GitHub PR** — input matches:
```
https://github.com/<owner>/<repo>/pull/<number>
```
Extract: `owner`, `repo`, `pr_number`.

**GitLab issue** — input matches:
```
https://<host>/<namespace>/<project>/-/work_items/<iid>
https://<host>/<namespace>/<project>/-/issues/<iid>
```
Examples:
- `https://git.drupalcode.org/project/canvas/-/work_items/3591459`
- `https://git.drupalcode.org/project/canvas/-/issues/3591459`
- `https://gitlab.com/some-org/some-project/-/work_items/456`

Extract: `host`, `project_path` (e.g., `project/canvas`), `issue_iid`.

**Drupal.org issue** — one of:
- plain number (e.g., `3503194`)
- `https://www.drupal.org/project/<project>/issues/<number>` (`www.` optional)
- `https://drupal.org/i/<number>` (`www.` optional)

**If nothing provided, or only a series label such as "PR 21" / "MR 21":**

A short number like "PR 21" is usually a position in a series of MRs (for example the Canvas
Workspaces series), not an issue number or an MR iid. Do not look it up as either. The branch
name will often carry the real issue number, so resolve it locally first:
- Get current git branch: `git rev-parse --abbrev-ref HEAD` (for example
  `3592308-workspaces-mr-21-decide` → issue `3592308`, series label `mr-21`)
- If the site root has a `.site-meta.json`, read `issue_url`, `mr_iid` and `target_branch` from
  it; they confirm the issue and give the MR without a search.
- The site directory name often repeats both (for example `canvas-ws-mr-21-3592308`).
- Check that the series label in the branch or directory matches the one the user gave. If it
  does not, say so and ask before reviewing.
- Extract issue number (digits before first hyphen) → treat as Drupal.org issue, **unless** the repo belongs to a project whose issue queue has migrated to GitLab work items (e.g. canvas — check the git remote host/project). In that case treat it as a GitLab work item: use `https://git.drupalcode.org/<project_path>/-/work_items/<number>` and `project#nid` refs for `drupalorg`.
- If no match, ask user for issue number or URL

### 2. Fetch Issue Data

#### GitHub path

```bash
gh pr view {{pr_url}} --json number,title,body,state,author,reviews,statusCheckRollup,commits,comments,headRefName,baseRefName,mergeStateStatus
```

Fetch inline review comments:
```bash
gh api repos/{{owner}}/{{repo}}/pulls/{{pr_number}}/comments
```

Extract:
- title, state, description/body
- `headRefName` (source branch), `baseRefName` (target branch)
- `author`
- Reviews with reviewers, decisions (APPROVED/CHANGES_REQUESTED/COMMENTED), and comment text
- `statusCheckRollup` (CI status per check)
- Comments thread for discussion context

#### GitLab path

For `git.drupalcode.org` hosts, prefer `drupalorg issue:show {{issue_url}} --format=llm --with-comments`. For other hosts, use `glab`:

```bash
glab api --hostname {{host}} /projects/{{encoded_project_path}}/issues/{{issue_iid}}
```
(If 404, try `/projects/{{encoded_project_path}}/work_items/{{issue_iid}}`)

```bash
glab api --hostname {{host}} "/projects/{{encoded_project_path}}/issues/{{issue_iid}}/notes?sort=asc&per_page=100"
```

Extract:
- title, state/status, description
- Comments with authors, dates, key discussion points
- Open questions and concerns

#### Drupal.org path

```bash
drupalorg issue:show {{issue_number}} --format=llm --with-comments
```

Parse the output to extract:
- **Issue metadata**: title, status, category, component, version
- **Issue summary**: description and problem statement
- **Discussion**: comments with authors, dates, and key points
- **Related issues**: dependencies, duplicates, follow-ups
- **Open questions**: unresolved discussion points
- **Concerns raised**: issues mentioned in comments

### 3. Fetch MR/PR Data

#### GitHub path

The PR itself is the code artifact. From the `gh pr view` output:
- `headRefName` = source branch
- `baseRefName` = target branch
- `state` = open/merged/closed
- `mergeStateStatus` = mergeable state (CLEAN, DIRTY, BLOCKED, etc.)

No separate MR fetch needed — proceed to Step 4.

#### GitLab path

```bash
glab api --hostname {{host}} /projects/{{encoded_project_path}}/issues/{{issue_iid}}/related_merge_requests
```

From the result, find the open MR. Then fetch full MR details:
```bash
glab api --hostname {{host}} /projects/{{encoded_project_path}}/merge_requests/{{mr_iid}}
```

Extract from MR:
- `web_url`, `diff_url` (or construct as `web_url + "/diffs"`)
- `title`, `description`, `state`
- `source_branch`, `target_branch`
- `has_conflicts`, `blocking_discussions_resolved`
- `author`

#### Drupal.org path

```bash
do.php gitlab:mrinfo {{issue_number}}
```
Stays on `do.php` — `drupalorg mr:list`/`mr:status` need the MR iid already known (they don't
discover it from a bare D.o issue number the way `do.php` does via the issue's GitLab fork), and
richer fields like `description`/`has_conflicts`/`blocking_discussions_resolved` aren't returned
by `drupalorg`'s MR commands yet.

Parse the JSON output to extract:
- `web_url`: URL to the MR page
- `diff_web_url`: URL to view the diff
- `title`: MR title
- `description`: MR description
- `state`: opened/merged/closed
- `source_branch`: branch with changes
- `target_branch`: usually the main branch
- `has_conflicts`: boolean for merge conflicts
- `blocking_discussions_resolved`: boolean for unresolved discussions
- `author`: MR author information

**If no open MRs found (either path):**
- Inform user that there are no open merge requests
- Provide issue URL
- Stop here

**Save the target branch** from MR data for later use (e.g., `1.x`, `2.x`, `11.x`).

### 4. Checkout the MR/PR Branch Locally

**No local site yet?** For Drupal.org / git.drupalcode.org issues, first check with the
`find-dev-folder` skill. If nothing exists, create one by APFS-cloning a template:
```bash
do.php site:clone {{site_dir}} --issue-url={{issue_url}} --no-open
```
The command checks out the MR branch itself, so skip the checkout below and `cd` into the new
site. This also covers Drupal core issues (project `drupal`): for those, read
`../work-on-mr/core-sites.md` before running anything in the site — the site root is the git
checkout, there is no Drush, and every CLI command must use the PHP binary recorded in
`.site-meta.json`.

#### GitHub path

```bash
gh pr checkout {{pr_url}}
```

#### GitLab path

From within the project repo directory:
```bash
GITLAB_HOST={{host}} glab mr checkout {{mr_iid}}
```

#### Drupal.org path

```bash
do.php mr-checkout {{issue_number}}
```

This command will:
- Update the local target branch from origin (or pull if currently on it)
- Add the fork as a remote if needed
- Fetch and checkout the MR branch

### 5. Analyze Code Changes

Analyze the merge request using local git and files:

**Get the diff against target branch:**
```bash
git diff origin/{{target_branch}}...HEAD
```

**For a summary of changed files:**
```bash
git diff origin/{{target_branch}}...HEAD --stat
```

**Read specific changed files** using the Read tool for full context.

**Analyze the changes:**
- Provide a **high-level summary** focusing on architecture and approach
- Identify the **nature of changes**: new feature, bug fix, refactoring, API change
- Review **architectural patterns**: design decisions, code structure, API design
- Assess **test coverage**: are tests added/updated appropriately?
- Check **documentation**: inline comments, docblocks, README updates
- Note **potential concerns**: security, performance, maintainability, BC breaks

**Run local code quality checks (optional but recommended):**
```bash
# PHP CodeSniffer
../../../vendor/bin/phpcs -s . --standard=phpcs.xml --basepath=.

# PHPStan
../../../vendor/bin/phpstan analyze --memory-limit=256M --configuration=phpstan.neon .
```

**Drupal core issues:** the two commands above assume a contrib module directory. In a core site
run `./core/scripts/dev/commit-code-check.sh` from the site root instead, run the PHPUnit tests
that match the change, and grep the tests the MR touches for `markTestSkipped()` — a green
pipeline does not cover a skipped test. Details in `../work-on-mr/core-sites.md`.

**Use reference materials:**
- Consult `${CLAUDE_PLUGIN_ROOT}/skills/review-issue/references/review-guidelines.md` for Drupal-specific review criteria
- Check `${CLAUDE_PLUGIN_ROOT}/skills/review-issue/references/common-issues.md` for common pitfalls

**Keep analysis concise:**
- Focus on high-level architectural concerns
- Don't provide line-by-line commentary unless critical
- User can drill deeper into specific files if needed

### 6. Check CI Status

#### GitHub path

CI status is already available from `statusCheckRollup` in the `gh pr view` output. Extract:
- Overall rollup state (SUCCESS/FAILURE/PENDING)
- Per-check name and conclusion

No browser automation needed.

#### GitLab path

Pipeline status is available via `glab ci status` (works anonymously on git.drupalcode.org). From within the checked-out repo (step 4 already checked out the MR branch):

```bash
GITLAB_HOST={{host}} glab ci status --output json
```

Or, without relying on the local checkout:
```bash
GITLAB_HOST={{host}} glab ci status --repo {{project_path}} --branch={{source_branch}} --output json
```

**Host mismatch:** `git.drupalcode.org` and `git.drupal.org` are the same GitLab instance under
two hostnames. `glab` matches `GITLAB_HOST` literally against the configured remote's URL host —
no DNS/alias awareness. If the checked-out repo's remotes use `git.drupal.org` (common when the
remote was added by `do.php`/`drupalorg` tooling) but `{{host}}` from the issue URL is
`git.drupalcode.org`, `glab` errors with "none of the git remotes ... correspond to the
GITLAB_HOST". Fix: retry with the remote's actual host instead of `{{host}}`:
```bash
git remote get-url origin | sed -E 's#.*[@/]([^/:]+)[:/].*#\1#'
```
Use that value for `GITLAB_HOST` on retry.

Extract:
- Overall pipeline status (`success`/`failed`/`running`/etc.)
- Failed job names and their `web_url`s

**Handle failures gracefully:**
- If `glab ci status` errors (e.g. no pipeline found) or auth fails, fall back to manual check
- Provide URL: `{{mr_data.web_url}}/-/pipelines`
- Note: "Unable to automatically check CI status, please verify manually"

#### Drupal.org path

Same `glab ci status` approach as GitLab path above.

### 7. Generate Review Summary

**Output format:** if the user asked for self-review XML (or named a `.xml` output file), follow
the `self-review-format` skill instead of printing the markdown below, and skip step 8 unless the
user also asked to post. The findings stay the same; only the container changes. Link MR notes,
commits and the work item in comment bodies; you have the URLs from steps 2 and 3. If the user
also wants a guide, hand the issue summary, MR description and CI state to `self-review-guide`.

Display a comprehensive review summary in the terminal:

```markdown
## Issue Review: {{issue_identifier}}

### Issue Details
- **Title**: {{title}}
- **Status**: {{status}} | **Category**: {{category}}
- **URL**: {{issue_url}}

### Merge Request
- **URL**: {{mr_url}}
- **State**: {{state}}
- **Source → Target**: {{source_branch}} → {{target_branch}}
- **Has Conflicts**: {{has_conflicts}}
- **Blocking Discussions Resolved**: {{blocking_discussions_resolved}}

### Code Changes Summary
{{high-level analysis of diff}}

**Nature of changes**: {{feature/bugfix/refactoring/etc}}
**Architecture**: {{design patterns, approach taken}}
**Test coverage**: {{assessment of tests}}
**Documentation**: {{assessment of docs}}

### Discussion Summary
{{key points from comments}}

**Open questions**:
- {{list of unresolved questions}}

**Concerns raised**:
- {{list of concerns from discussion}}

### GitLab CI Status
{{pipeline status from glab ci status}}

- Pipeline: {{status}}
- Failed jobs: {{if any}}
- {{or "Check manually at {{mr_url}}/-/pipelines"}}

### Review Findings

**Overall Assessment**: {{summary judgment}}

**Strengths**:
- {{positive aspects}}

**Concerns**:
- {{issues to address}}

**Suggestions**:
- {{recommendations for improvement}}
```

### 8. Offer to Post Response

Use AskUserQuestion to ask if user wants to post their review. Options depend on issue type:

**GitHub PR:**
```
options:
  - label: "Post comment to GitHub PR"
    description: "Add review comment to the GitHub pull request"
  - label: "Approve PR"
    description: "Submit an approving review"
  - label: "Request changes"
    description: "Submit review requesting changes"
  - label: "No, just show summary"
    description: "Don't post, just display the review summary"
```

**GitLab issue:**
```
options:
  - label: "Post to GitLab MR"
    description: "Add review comment to the GitLab merge request"
  - label: "No, just show summary"
    description: "Don't post, just display the review summary"
```

**Drupal.org issue:**
```
options:
  - label: "Post to Drupal.org issue"
    description: "Add review comment to the Drupal.org issue queue"
  - label: "Post to GitLab MR"
    description: "Add review comment to the GitLab merge request"
  - label: "Post to both"
    description: "Add review comments to both Drupal.org and GitLab"
  - label: "No, just show summary"
    description: "Don't post, just display the review summary"
```

If user selects "No, just show summary", stop here.

### 9. Post Response (if requested)

#### Post to GitHub PR

```bash
# Comment only:
gh pr comment {{pr_url}} --body "{{review_text}}"

# Or with review decision:
gh pr review {{pr_url}} --comment --body "{{review_text}}"
gh pr review {{pr_url}} --approve --body "{{review_text}}"
gh pr review {{pr_url}} --request-changes --body "{{review_text}}"
```

#### Post to Drupal.org (Drupal.org issues only)

Use browser automation to navigate and post comment:

1. **Navigate to issue**: Open `https://drupal.org/i/{{issue_number}}`
2. **Get page snapshot** to find the comment form
3. **Fill and submit comment**:
   - Click to focus the comment textarea
   - Type the review text
   - Click to submit the comment
   - Handle login if needed (prompt user to login first)

#### Post to GitLab MR

Use browser automation to navigate and post MR comment:

1. **Navigate to MR**: Open `{{mr_data.web_url}}`
2. **Get page snapshot** to find the comment form
3. **Fill and submit comment**:
   - Click to focus the comment textarea
   - Type the review text
   - Click to submit the comment
   - Handle authentication if needed

#### Confirmation

After posting, confirm success:
- "Review posted to GitHub PR: {{pr_url}}" (GitHub)
- "Review posted to Drupal.org: https://drupal.org/i/{{issue_number}}" (Drupal.org)
- "Review posted to GitLab: {{mr_data.web_url}}" (GitLab)
- Note any errors encountered

## Error Handling

- **Branch has no issue number**: Ask user to provide issue number, GitLab URL, or GitHub PR URL
- **Issue not found**: Verify issue number/URL and check connectivity
- **No open MRs**: Inform user, provide issue URL, stop workflow (Drupal.org/GitLab; N/A for GitHub — PR is the artifact)
- **Browser automation fails**: Fall back to manual URLs, continue with review
- **Cannot post comment**: Provide instructions for manual posting

## Tips

- Keep code analysis high-level and architectural
- Reference Drupal best practices from bundled guidelines
- Be constructive in feedback - suggest improvements
- Note both strengths and concerns
- Consider backwards compatibility implications
- Check for Drupal coding standards adherence
- Verify API changes are documented

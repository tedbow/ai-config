# Next session: Phase A of the triage workflow plan

Run with `claude-work` (the full fetch needs `JIRA_API_TOKEN`). Paste the block
below as the first message. To have the agent read the plan and ask questions
first, drop the "Build:" section.

```
Implement Phase A of todo/triage-workflow-plan.md: the deterministic data layer.

Context:
- The site-clone work that plan depends on is done and committed in
  ~/projects/drupal-scripts (do.php site:template / site:clone / site:gc,
  .site-meta.json). Don't touch it.
- Existing fetchers to mirror: jira/fetch-sprint.sh.tmpl and
  jira/fetch-activity.sh.tmpl (curl + jq, pipe-delimited rows).
  scripts/lib.sh sources .env. glab is authenticated for git.drupalcode.org
  as tedbow; drupalorg, do.php, gh are on PATH. Never probe for tools.

Build:
1. gitlab/fetch-gitlab-work.sh — my GitLab to-dos (pending plus done in the
   last N days), issues assigned to me, MRs where I'm reviewer, and recently
   updated issues in GITLAB_WATCH_PROJECTS. One deduped pipe-delimited row
   per item: SOURCE | KIND | REF | STATE | UPDATED | URL | TITLE.
   No Jira access at all.
2. scripts/fetch-issue-detail.sh <url-or-number> — dispatch by URL type
   (drupal.org -> do.php info; drupalcode work_items -> drupalorg issue:show
   plus related MRs and pipeline status; GitHub PR -> gh pr view). Write a
   compact data/issues/<slug>.md, last 5 comments only, skip if fresh.
3. scripts/triage-fetch.sh [--open-only] [--refresh] [--days N] — builds
   ~/triage/$(date +%F)/data/ by running the above. Jira parts are skipped
   with --open-only so claude-mine can run it. Add GITLAB_USERNAME and
   GITLAB_WATCH_PROJECTS to .env.example.

Rules: scripts fetch, agents assess — no agent changes in this step.
Keep output bounded and deterministic. Preserve work_items URLs verbatim.
Verify with: scripts/triage-fetch.sh --open-only --days 3, then inspect
data/gitlab-work.txt (expect review_requested rows) and data/issues/ sizes.
Commit when green; don't push.
```

## After Phase A

Phases B–D are in `todo/triage-workflow-plan.md`: agents read the data files
(daily-triage rewrite, canvas-triage for claude-mine, work modes), herdr worker
launching via `site:clone` + `CLAUDE_PROFILE`, then the HaaS ddev pool.

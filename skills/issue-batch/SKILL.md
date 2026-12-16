---
name: issue-batch
description: This skill should be used when the user gives several GitLab work item links, or a link to a filtered work item listing (https://git.drupalcode.org/project/<p>/-/work_items?...), and wants them handled together - "work these issues", "work on everything in this list", "status of these issues", "write handoffs for these", "handoffs only", or runs /issue-batch with links. Fetches every item with its MRs, CI and local checkout, writes a handoff file per item and, unless told "handoffs only", creates missing sites and fans out one agent per item to do the next steps. Any project or parent. For one issue use work-on-mr or review-issue; for "the workspaces follow-ups" without links use canvas-workspaces-follow-ups.
version: 1.0.0
---

# Issue batch

Take a set of GitLab work items, find out where each one stands, write a
handoff for each and, in work mode, have one agent per item do what can be
done now.

Input is one or more URLs in any mix:

- work items: `https://git.drupalcode.org/project/canvas/-/work_items/3592530`
- a project listing with its filters:
  `https://git.drupalcode.org/project/canvas/-/work_items?state=opened&parent_id=281092`

With no URL in the request, ask for one. Do not guess a project or parent.

## Modes

| Mode | When | What happens |
|---|---|---|
| **Work** (default) | no mode named | fetch, create missing sites, one agent per item: handoff, then the steps possible now |
| **Handoffs only** | "handoffs only", "status", "check", "what is blocking", "don't work on them" | fetch, one agent per item that already has a site, each stops after its handoff. No sites, commits or pushes |

Name the mode in the first line of the reply. Anything else in the request
("only fix CI", "wait for !2093", "skip 3592208") applies to the whole batch:
pass it to every agent it concerns.

## 1. Fetch

```bash
~/.claude-mine/skills/issue-batch/scripts/fetch-batch.py '<url>' ['<url>' ...]
```

Quote the URLs, listings hold `?` and `&`. The last line printed is the output
folder, under `~/triage/issue-batch/<date>/`. Every run fetches fresh data.

Options: `--exclude IID`, `--mr N` (which MR to use when an item has several),
`--max N` (default 15), `--active-hours N` (default 6). `--help` has the rest.

- **Exit 2**: the input was refused, for example a listing filter the script
  cannot reproduce. Tell Ted which one. Do not drop the filter and rerun:
  that widens the batch.
- **Exit 3**: more items than `--max`. Give the count and ask whether to
  narrow the list or raise the limit. Each item costs an agent and maybe a site.
- **Errors in `FETCH-INFO.txt`**: report them. Those items get no agent.

Do not run `glab` or git in the sites to collect status. If a fact is missing,
extend the script; `references/gitlab-notes.md` has the API quirks.

## 2. Read the plan

Read `plan.txt`, `mrs.txt`, `overlaps.txt` and `local.txt`. Leave the per-item
files to the agents. `plan.txt` decides what each item gets:

| action | Work mode | Handoffs-only mode |
|---|---|---|
| `WORK` | agent, work | agent, handoff only |
| `CREATE` | create the site, then agent, work | no agent, one line in the report |
| `HANDOFF` | agent, handoff only; pass on the reason | agent, handoff only |
| `NONE` | no agent, one line in the report | same |

Do not upgrade an action. `HANDOFF` means the checkout holds work that could be
lost, someone else is active on the MR, or it is unclear which MR to use. Ted
can overrule it in the session.

The `push` column says whether the agent may push: `yes` when Ted authored the
MR or is assigned to the MR or the item. For other people's MRs the agent
commits locally and stops there, unless Ted says in this session to push them.

Then settle what the items share: files changed by several MRs
(`overlaps.txt`), MRs whose target branch is another item's branch, and links
between items. Those decide the order in the report and go in the briefs.

## 3. Create missing sites (work mode)

For each `CREATE` row, one at a time:

```bash
do.php site:clone <project>-<iid> --issue-url=<MR URL> --no-open -n
```

Pass the MR URL, not the item URL, so the right MR is checked out. With no
template for the target branch, `-n` builds one, which takes several minutes
once per branch: run it in the background with a long timeout. If a clone
fails, report the error and drop the item. Never delete or rebuild a site.

## 4. Fan out

Launch one `general-purpose` agent per item, all in one message. Each works in
its own checkout. The brief holds:

- "Read `~/.claude-mine/skills/issue-batch/references/agent-brief.md` first and
  follow it."
- the item's `plan.txt` row and its mode: work or handoff only, and why;
- push: yes or no;
- the fetch folder and the item's files: `issues/<key>.md`,
  `mrs/<key>-<MR>.md`, `local/<key>.md` (absent for a site created this run);
- the repo path inside the site (`<site>/modules/contrib/<project>`);
- overlaps and dependencies with other items in the batch;
- Ted's extra instructions that concern this item.

Wait for the agents. Do not assess the items yourself meanwhile.

## 5. Report

Under 600 words unless asked for more:

1. Mode, number of items, and anything true of all of them.
2. One bullet per item that had an agent: item URL, MR URL, what was pushed or
   committed locally (shas), test results, what is left, what it waits on,
   decisions needed.
3. One line per item without an agent, with the reason from `plan.txt`. Name
   the sites created.
4. A suggested order for what is left, based on the overlaps.

Say what failed with the failing test or error. Commits that were not pushed
are "local only", not "done".

## Rules

- The main session does not edit code, commit or push. Agents do, each in its
  own checkout.
- No comments, thread resolution, description edits, labels, assignees or Draft
  changes unless Ted asks in the session. Then load `glab:glab` first and show
  the text before posting.
- No force-push, no rebase, no push to the canonical project's own branches,
  except an MR whose source branch lives there.
- Keep URLs in the form the source uses. Never turn a `/-/work_items/` URL into
  `drupal.org/i/`.

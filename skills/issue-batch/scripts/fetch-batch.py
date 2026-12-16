#!/usr/bin/env python3
"""Fetch a batch of GitLab work items, their MRs, CI and local checkouts.

Read-only: GitLab is only read. In the site folders the only git commands are
fetch, status, rev-parse, rev-list, log, branch, for-each-ref, stash list,
remote -v and merge-tree (a dry run that writes no ref).

Usage:
  fetch-batch.py [options] URL [URL ...]

Each URL is a work item (https://HOST/GROUP/PROJECT/-/work_items/N, or
/-/issues/N) or a project listing (https://HOST/GROUP/PROJECT/-/work_items?...).
Quote listing URLs: they hold ? and &. URLs can be mixed, also across projects.

A listing filter this script cannot reproduce is an error, never ignored:
dropping a filter would widen the batch.

Output, default ~/triage/issue-batch/<YYYY-MM-DD>/<slug>/; KEY is <project>-<iid>:
  plan.txt             one row per item: action, push, reason, site, MR
  items.txt            the items, and which URL each came from
  mrs.txt              MRs that belong to an item, and MRs that only mention it
  overlaps.txt         files changed by the open MRs of two or more items
  local.txt            git state of each checkout
  issues/KEY.md        description, linked items, comments
  mrs/KEY-MR.md        description, threads, failing jobs, changed files
  local/KEY.md         detail behind local.txt
  FETCH-INFO.txt       when, inputs, counts, errors

Exit codes: 0 ok, 1 nothing usable, 2 bad input, 3 more items than --max
(items.txt is written, nothing else is fetched).
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[3]
# Files agents leave in a checkout; they are never MR content.
NOISE = re.compile(r"(review\.xml|review\.guide\.xml|\.md|CLAUDE[^/]*)$|^\.claude(/|$)")
ERRORS = []


def log(msg):
    print(f"[fetch-batch] {msg}", file=sys.stderr)


def die(msg, code=2):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def load_env():
    """Values from the repo's .env, which is shell syntax, so let bash read it."""
    env_file = REPO_ROOT / ".env"
    if not env_file.exists():
        return {}
    keys = ["SITES_DIR", "GITLAB_HOST", "GITLAB_USERNAME"]
    script = 'source "$1" >/dev/null; shift; for k in "$@"; do printf "%s\\0" "${!k:-}"; done'
    out = subprocess.run(["bash", "-c", script, "_", str(env_file), *keys],
                         capture_output=True, text=True)
    return {k: v for k, v in zip(keys, out.stdout.split("\0")) if v}


# --- GitLab ---------------------------------------------------------------

class ApiError(Exception):
    pass


HOST = ""


def glab(args, stdin=None):
    r = subprocess.run(["glab", "api", "--hostname", HOST, *args],
                       input=stdin, capture_output=True, text=True)
    if r.returncode != 0:
        lines = (r.stderr.strip() or r.stdout.strip()).splitlines()
        raise ApiError(f"glab api {args[0]}: {lines[0] if lines else 'failed'}")
    return r.stdout


def rest(path):
    return json.loads(glab([path]))


def rest_all(path):
    """All pages of a list endpoint. glab prints one JSON array per page."""
    text, out, pos, dec = glab([path, "--paginate"]), [], 0, json.JSONDecoder()
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        page, pos = dec.raw_decode(text, pos)
        if not isinstance(page, list):
            raise ApiError(f"{path}: expected a list")
        out.extend(page)
    return out


def graphql(query, variables):
    body = json.dumps({"query": query, "variables": variables})
    data = json.loads(glab(["graphql", "--input", "-", "-H", "Content-Type: application/json"], body))
    if data.get("errors"):
        raise ApiError("graphql: " + "; ".join(e["message"] for e in data["errors"]))
    return data["data"]


# --- Input URLs -----------------------------------------------------------

ITEM_PATH = re.compile(r"^/(?P<p>.+?)/-/(?:work_items|issues)/(?P<iid>\d+)/?$")
LIST_PATH = re.compile(r"^/(?P<p>.+?)/-/(?:work_items|issues)/?$")
DISPLAY_PARAMS = {"sort", "first_page_size", "last_page_size", "page_after", "page_before", "show"}


def parse_listing(url, query):
    """Listing query string -> workItems() arguments. Dies on anything unknown."""
    args = {"state": "opened"}
    multi = defaultdict(list)
    for key, value in parse_qsl(query, keep_blank_values=False):
        name = key[:-2] if key.endswith("[]") else key
        if name in DISPLAY_PARAMS:
            continue
        if value.lower() in ("none", "any", "upcoming", "started"):
            die(f"listing filter {key}={value} is a wildcard this script cannot reproduce: {url}")
        if name == "state":
            if value not in ("opened", "closed", "all"):
                die(f"unknown state {value}: {url}")
            args["state"] = value
        elif name == "parent_id":
            # The URL carries the global work item id, not the iid.
            if not value.isdigit():
                die(f"parent_id must be a number: {url}")
            args["hierarchyFilters"] = {"parentIds": [f"gid://gitlab/WorkItem/{value}"]}
        elif name == "label_name":
            multi["labelName"].append(value)
        elif name in ("assignee_username", "assignee_usernames"):
            multi["assigneeUsernames"].append(value)
        elif name == "author_username":
            args["authorUsername"] = value
        elif name == "milestone_title":
            multi["milestoneTitle"].append(value)
        elif name == "type":
            multi["types"].append(value.upper())
        elif name == "search":
            args["search"] = value
            args["in"] = ["TITLE", "DESCRIPTION"]
        else:
            die(f"listing filter '{key}' is not supported; remove it or pass the issue links: {url}")
    args.update(multi)
    return args


ARG_TYPES = {
    "state": "IssuableState", "hierarchyFilters": "HierarchyFilterInput",
    "labelName": "[String!]", "assigneeUsernames": "[String!]", "authorUsername": "String",
    "milestoneTitle": "[String!]", "types": "[IssueType!]", "search": "String",
    "in": "[IssuableSearchableField!]",
}

ITEM_FIELDS = """
  iid title state webUrl
  widgets {
    ... on WorkItemWidgetLabels { labels { nodes { title } } }
    ... on WorkItemWidgetAssignees { assignees { nodes { username } } }
    ... on WorkItemWidgetHierarchy { hasChildren parent { iid title state webUrl } }
    ... on WorkItemWidgetLinkedItems {
      linkedItems { nodes { linkType workItem { iid title state webUrl } } }
    }
  }
"""


def make_item(project, node, source):
    w = {}
    for widget in node["widgets"]:
        w.update(widget)
    nodes = lambda k: ((w.get(k) or {}).get("nodes") or [])
    return {
        "project": project, "iid": node["iid"], "title": node["title"],
        "state": node["state"], "url": node["webUrl"], "source": source,
        "key": f"{project.rsplit('/', 1)[-1]}-{node['iid']}",
        "labels": [n["title"] for n in nodes("labels")],
        "assignees": [n["username"] for n in nodes("assignees")],
        "parent": w.get("parent"), "has_children": bool(w.get("hasChildren")),
        "links": [n for n in nodes("linkedItems") if n.get("workItem")],
    }


def query_listing(project, args, url):
    decl = "".join(f", ${k}: {ARG_TYPES[k]}" for k in args)
    use = "".join(f", {k}: ${k}" for k in args)
    q = (f"query($path: ID!, $after: String{decl}) {{ project(fullPath: $path) {{"
         f" workItems(first: 50, after: $after{use}) {{"
         f" pageInfo {{ hasNextPage endCursor }} nodes {{ {ITEM_FIELDS} }} }} }} }}")
    items, after = [], None
    while True:
        data = graphql(q, {"path": project, "after": after, **args})["project"]
        if data is None:
            raise ApiError(f"project {project} not found")
        page = data["workItems"]
        items += [make_item(project, n, url) for n in page["nodes"]]
        if not page["pageInfo"]["hasNextPage"] or len(items) >= 500:
            return items
        after = page["pageInfo"]["endCursor"]


def query_iids(project, iids):
    q = (f"query($path: ID!, $iids: [String!]) {{ project(fullPath: $path) {{"
         f" workItems(iids: $iids, first: 100) {{ nodes {{ {ITEM_FIELDS} }} }} }} }}")
    data = graphql(q, {"path": project, "iids": iids})["project"]
    if data is None:
        raise ApiError(f"project {project} not found")
    found = {n["iid"]: make_item(project, n, "link") for n in data["workItems"]["nodes"]}
    for iid in iids:
        if iid not in found:
            ERRORS.append(f"{project} work item {iid} not found")
    return [found[i] for i in iids if i in found]


def resolve_items(urls):
    """URLs -> items, in input order, without duplicates."""
    wanted, listings = defaultdict(list), []
    for url in urls:
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or u.netloc != HOST:
            die(f"not a {HOST} URL: {url}")
        path = unquote(u.path)
        if path.startswith("/groups/"):
            die(f"group listings are not supported, only project listings: {url}")
        m = ITEM_PATH.match(path)
        if m:
            if m["iid"] not in wanted[m["p"]]:
                wanted[m["p"]].append(m["iid"])
            continue
        m = LIST_PATH.match(path)
        if not m:
            die(f"not a work item link or a project work item listing: {url}")
        listings.append((m["p"], parse_listing(url, u.query), url))
    out, seen = [], set()
    batches = [query_iids(p, iids[i:i + 100]) for p, iids in wanted.items() for i in range(0, len(iids), 100)]
    for listing in listings:
        batches.append(query_listing(*listing))
        log(f"{len(batches[-1])} items in {listing[2]}")
        if not batches[-1]:
            ERRORS.append(f"listing matched no items: {listing[2]}")
    for item in (i for b in batches for i in b):
        if (item["project"], item["iid"]) not in seen:
            seen.add((item["project"], item["iid"]))
            out.append(item)
    return out


# --- Merge requests -------------------------------------------------------

def belongs(mr, iid):
    """related_merge_requests also returns MRs that merely mention the issue."""
    if re.match(rf"{iid}(\D|$)", mr["source_branch"]) or re.search(rf"(?<!\d){iid}(?!\d)", mr["title"]):
        return True
    closes = rf"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b:?\s+\S*(?<!\d){iid}(?!\d)"
    return bool(re.search(closes, mr.get("description") or "", re.I))


def hours_since(stamp):
    t = dt.datetime.fromisoformat(re.sub(r"\.\d+", "", stamp).replace("Z", "+00:00"))
    return int((dt.datetime.now(dt.timezone.utc) - t).total_seconds() // 3600)


def fetch_issue(item, out):
    base = f"projects/{quote(item['project'], safe='')}"
    issue = rest(f"{base}/issues/{item['iid']}")
    notes = [n for n in rest_all(f"{base}/issues/{item['iid']}/notes?sort=asc&per_page=100") if not n["system"]]
    human = [n for n in notes if n["author"]["username"] != "drupalbot"]
    bot = [n for n in notes if n["author"]["username"] == "drupalbot"]
    lines = [f"# {item['title']}", "", f"- URL: {item['url']}", f"- State: {item['state']}",
             f"- Labels: {', '.join(item['labels']) or '-'}",
             f"- Assignees: {', '.join(item['assignees']) or '-'}",
             f"- Author: {issue['author']['username']}, updated: {issue['updated_at']}"]
    if item["parent"]:
        p = item["parent"]
        lines.append(f"- Parent: {p['title']} ({p['state']}) {p['webUrl']}")
    if item["has_children"]:
        lines.append("- Has child items (not fetched)")
    for link in item["links"]:
        w = link["workItem"]
        lines.append(f"- Linked, {link['linkType']}: {w['title']} ({w['state']}) {w['webUrl']}")
    lines += ["", "## Description", "", issue.get("description") or "", "",
              "## Comments (non-system, oldest first)", ""]
    for n in human:
        lines += [f"### [{n['author']['username']} {n['created_at'][:16]}] note {n['id']}", "", n["body"], ""]
    if bot:
        lines.append("### drupalbot notes")
        lines += [f"- {n['created_at'][:16]} " + " ".join(re.sub(r"<[^>]*>", "", n["body"]).split())[:120] for n in bot]
    (out / "issues" / f"{item['key']}.md").write_text("\n".join(lines) + "\n")

    found = {m["iid"]: m for m in rest_all(f"{base}/issues/{item['iid']}/related_merge_requests?per_page=100")}
    for m in rest_all(f"{base}/merge_requests?state=all&search={item['iid']}&per_page=100"):
        found.setdefault(m["iid"], m)
    # A related MR can live in another project; only this project's are workable.
    own = [m for m in found.values() if m["web_url"].startswith(f"https://{HOST}/{item['project']}/-/")]
    item["mrs"] = [m for m in own if belongs(m, item["iid"])]
    item["mentions"] = [m for m in own if not belongs(m, item["iid"])]


def fetch_mr(item, mr, out, me, my_name, active_hours):
    base = f"projects/{quote(item['project'], safe='')}/merge_requests/{mr['iid']}"
    full = rest(base)
    mr.update(full)
    threads = [d for d in rest_all(f"{base}/discussions?per_page=100") if not d["notes"][0]["system"]]
    mr["unresolved"] = sum(1 for d in threads if d["notes"][0].get("resolvable") and not d["notes"][0].get("resolved"))
    mr["files"], jobs, jobs_note = [], [], ""
    if mr["state"] == "opened":
        mr["files"] = sorted({d["new_path"] for d in rest_all(f"{base}/diffs?per_page=100")})
        last = rest(f"{base}/commits?per_page=1")
        mr["last_commit"] = last[0]["committed_date"] if last else None
        mr["last_author"] = last[0]["author_name"] if last else "-"
        mr["hours"] = hours_since(mr["last_commit"]) if last else None
        try:
            mr["fork"] = rest(f"projects/{mr['source_project_id']}")["path_with_namespace"]
        except (ApiError, KeyError):
            mr["fork"] = "?"
        assigned = {a["username"] for a in mr["assignees"]} | set(item["assignees"])
        mr["mine"] = me in assigned or mr["author"]["username"] == me
        # Unassigned MRs count too: what matters is who pushed last.
        mr["active_elsewhere"] = (me not in assigned and mr["last_author"] != my_name
                                  and mr["hours"] is not None and mr["hours"] < active_hours)
        pipe = mr.get("head_pipeline")
        if pipe:
            try:
                jobs = rest_all(f"projects/{pipe['project_id']}/pipelines/{pipe['id']}/jobs?per_page=100")
            except ApiError:
                jobs_note = "PIPELINE JOBS NOT READABLE: the lists below are empty, not green."
        else:
            jobs_note = "No head pipeline."
    bad = ("failed", "canceled")
    blocking = [j for j in jobs if j["status"] in bad and not j["allow_failure"]]
    allowed = [j for j in jobs if j["status"] == "failed" and j["allow_failure"]]
    rest_jobs = Counter((j["status"], re.sub(r" \([^)]*\).*| \d+/\d+$", "", j["name"]))
                        for j in jobs if j["status"] not in ("success", *bad))
    pipe = mr.get("head_pipeline") or {}
    mr["ci"] = f"{pipe.get('status', 'none')}, {len(blocking)} blocking" + (" (jobs unreadable)" if "NOT" in jobs_note else "")
    users = lambda k: ", ".join(u["username"] for u in mr.get(k) or []) or "-"
    lines = [f"# MR !{mr['iid']}: {mr['title']}", "", f"- URL: {mr['web_url']}",
             f"- State: {mr['state']}, draft: {mr['draft']}",
             f"- Source: {mr.get('fork', '?')} {mr['source_branch']} -> {mr['target_branch']}",
             f"- Head sha: {mr['sha']}",
             f"- Merge status: {mr.get('detailed_merge_status')}, conflicts: {mr.get('has_conflicts')}",
             f"- Author: {mr['author']['username']}, assignees: {users('assignees')}, reviewers: {users('reviewers')}",
             f"- Updated: {mr['updated_at']}, merged: {mr.get('merged_at') or '-'}",
             f"- Last commit: {mr.get('last_commit') or '-'} by {mr.get('last_author', '-')}",
             f"- Head pipeline: {pipe.get('status', '-')} {pipe.get('web_url', '')}",
             "", "## Description", "", mr.get("description") or "", "",
             f"## Review threads (non-system, {mr['unresolved']} unresolved)", ""]
    for d in threads:
        first = d["notes"][0]
        pos = first.get("position") or {}
        lines.append(f"### thread {d['id'][:8]} resolved={first.get('resolved', 'n/a')} "
                     f"file={pos.get('new_path', '-')} line={pos.get('new_line', '-')}")
        lines += [f"- [{n['author']['username']} {n['created_at'][:16]}] {n['body']}" for n in d["notes"]] + [""]
    lines += ["## Head pipeline jobs not green", ""] + ([jobs_note, ""] if jobs_note else [])
    lines += ["Blocking (failed or canceled, allow_failure false):"]
    lines += [f"- {j['status']} {j['name']} {j['web_url']}" for j in blocking] or ["- none"]
    lines += ["", "Allowed to fail (failed):"] + ([f"- {j['name']}" for j in allowed] or ["- none"])
    lines += ["", "Other (manual, skipped, pending, running):"]
    lines += [f"- [{n}x] {status} {name}" for (status, name), n in sorted(rest_jobs.items())] or ["- none"]
    lines += ["", f"## Changed files ({len(mr['files'])})", ""] + [f"- {f}" for f in mr["files"]]
    (out / "mrs" / f"{item['key']}-{mr['iid']}.md").write_text("\n".join(lines) + "\n")


# --- Local checkouts ------------------------------------------------------

def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    return r.returncode, r.stdout.rstrip("\n")


def site_repo(site, project):
    """The git checkout of the project inside a site; core is the site root."""
    name = project.rsplit("/", 1)[-1]
    candidates = [site] if name == "drupal" else [
        site / "modules/contrib" / name, site / "web/modules/contrib" / name, site / "docroot/modules/contrib" / name]
    return next((c for c in candidates if (c / ".git").exists()), None)


def find_sites(item, sites_dir):
    ids = [item["iid"]] + [str(m["iid"]) for m in item["mrs"]]
    token = re.compile(rf"(?<!\d){item['iid']}(?!\d)")
    out = []
    for site in sorted(p for p in sites_dir.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))):
        hit = bool(token.search(site.name))
        meta_file = site / ".site-meta.json"
        if not hit and meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text())
            except ValueError:
                meta = {}
            if meta.get("canonical_path") == item["project"]:
                tail = re.search(r"/(\d+)/?(?:[?#].*)?$", meta.get("issue_url") or "")
                hit = bool((tail and tail[1] in ids) or token.match(meta.get("branch") or "")
                           or str(meta.get("mr_iid") or "") in ids[1:])
        repo = site_repo(site, item["project"]) if hit else None
        if repo:
            out.append((site, repo))
    return out


def inspect(item, site, repo, mr):
    """Git state of one checkout, measured against the MR's head and target."""
    s = {"site": str(site), "repo": str(repo), "mr": mr and mr["iid"]}
    remotes = git(repo, "remote", "-v")[1]
    canonical = next((l.split()[0] for l in remotes.splitlines()
                      if re.search(rf"[:/]{re.escape(item['project'])}(\.git)?\s", l)), None)
    s["fetched"] = bool(canonical) and git(repo, "fetch", "-q", canonical)[0] == 0
    s["branch"] = git(repo, "rev-parse", "--abbrev-ref", "HEAD")[1]
    s["head"] = git(repo, "rev-parse", "HEAD")[1]
    status = [(l[:2], l[3:].strip('"')) for l in git(repo, "status", "--porcelain")[1].splitlines()]
    s["untracked"] = [p for c, p in status if c == "??" and not NOISE.search(p)]
    # Tracked changes are never filtered: a switch could lose any of them.
    s["tracked"] = [f"{c} {p}" for c, p in status if c != "??"]
    s["stashes"] = len(git(repo, "stash", "list")[1].splitlines())
    heads = {m["sha"] for m in item["mrs"]}
    s["head_pushed"] = s["head"] in heads or bool(git(repo, "branch", "-r", "--contains", "HEAD")[1])
    s["unpushed"] = [b for b in git(repo, "for-each-ref", "refs/heads", "--format=%(refname:short)")[1].splitlines()
                     if not git(repo, "branch", "-r", "--contains", b)[1]]
    s["at_mr"] = bool(mr) and s["head"] == mr["sha"]
    s["behind"] = s["ahead"] = s["merge"] = "?"
    s["merge_out"] = s["commits"] = ""
    if mr and canonical:
        target = f"{canonical}/{mr['target_branch']}"
        # The MR head is readable from the canonical remote, fork remote or not.
        if git(repo, "cat-file", "-e", mr["sha"] + "^{commit}")[0] != 0:
            git(repo, "fetch", "-q", canonical, f"refs/merge-requests/{mr['iid']}/head")
        rc, counts = git(repo, "rev-list", "--left-right", "--count", f"{mr['sha']}...{target}")
        if rc == 0:
            s["ahead"], s["behind"] = counts.split()
            rc, s["merge_out"] = git(repo, "merge-tree", "--write-tree", "--name-only", mr["sha"], target)
            if rc == 0:
                s["merge"] = "clean"
            elif rc == 1:
                s["merge"] = "CONFLICT: " + " ".join(s["merge_out"].split("\n\n")[0].splitlines()[1:])
            s["commits"] = git(repo, "log", "--oneline", "-40", f"{target}..{mr['sha']}")[1]
    s["detail"] = [f"## {repo}", "", f"- Site: {site}", f"- Branch: {s['branch']} @ {s['head']}",
                   f"- HEAD is the MR head: {s['at_mr']}; HEAD is on some remote: {s['head_pushed']}",
                   f"- Fetched from the canonical remote: {s['fetched']}",
                   f"- MR head vs target: ahead {s['ahead']}, behind {s['behind']}, dry-run merge {s['merge']}",
                   f"- Stashes: {s['stashes']}", "", "### Remotes", "", remotes, "",
                   "### Changes to tracked files", "", *(s["tracked"] or ["none"]), "",
                   "### Untracked files (agent files hidden)", "", *(s["untracked"] or ["none"]), "",
                   "### Local branches in no remote", "", *(s["unpushed"] or ["none"]), "",
                   "### MR commits not on the target", "", s["commits"] or "none or unknown", "",
                   "### Handoff files", "",
                   *([str(p) for p in sorted([*repo.glob("hand-off*.md"), *repo.glob("handoff*.md")])] or ["none"]), "",
                   "### merge-tree output", "", s["merge_out"] or "-", ""]
    return s


# --- Plan -----------------------------------------------------------------

def choose_mr(item, preferred):
    """The one MR to work on, or (None, why not)."""
    opened = [m for m in item["mrs"] if m["state"] == "opened"]
    if not opened:
        merged = [f"!{m['iid']}" for m in item["mrs"] if m["state"] == "merged"]
        return None, "no open MR" + (f" ({', '.join(merged)} merged)" if merged else "")
    picked = [m for m in opened if str(m["iid"]) in preferred] or opened
    if len(picked) > 1:
        return None, "several open MRs (" + ", ".join(f"!{m['iid']}" for m in picked) + "); rerun with --mr N"
    return picked[0], ""


def plan(item):
    """(action, reason). WORK, CREATE (site, then work), HANDOFF (no work), NONE."""
    if item.get("failed"):
        return "NONE", "fetch failed: " + item["failed"]
    if item["state"] != "OPEN":
        return "NONE", "closed"
    site = item["sites"][0] if item["sites"] else None
    stop = "HANDOFF" if site else "NONE"
    mr = item["mr"]
    if not mr:
        return stop, item["mr_why"]
    if mr["active_elsewhere"]:
        return stop, f"someone else is on it: last commit {mr['hours']}h ago by {mr['last_author']}"
    if not site:
        return "CREATE", "no local site"
    if site["tracked"]:
        return "HANDOFF", f"{len(site['tracked'])} uncommitted changes to tracked files"
    if not site["head_pushed"]:
        return "HANDOFF", "HEAD has commits that are on no remote"
    return "WORK", "at MR head" if site["at_mr"] else "clean, must move to the MR head first"


def table(path, header, rows):
    path.write_text("\n".join([header, *(" | ".join(str(c) for c in r) for r in rows)]) + "\n")


def main():
    global HOST
    env = load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("urls", nargs="+", metavar="URL")
    ap.add_argument("--max", type=int, default=15, help="stop when the batch is larger (default 15)")
    ap.add_argument("--exclude", action="append", default=[], metavar="IID", help="leave an item out; repeatable")
    ap.add_argument("--mr", action="append", default=[], metavar="N", help="MR to use when an item has several; repeatable")
    ap.add_argument("--active-hours", type=int, default=6, help="leave an MR alone when someone else committed this recently and it is not assigned to --me (default 6)")
    ap.add_argument("--me", default=env.get("GITLAB_USERNAME"))
    ap.add_argument("--sites", type=Path, default=Path(env.get("SITES_DIR", Path.home() / "sites")))
    ap.add_argument("--host", default=env.get("GITLAB_HOST", "git.drupalcode.org"))
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    HOST = a.host
    if not a.me:
        die("set GITLAB_USERNAME in the repo's .env or pass --me")
    if not a.sites.is_dir():
        die(f"sites folder not found: {a.sites}")
    if not shutil.which("glab"):
        die("glab not found")

    try:
        user = rest(f"users?username={quote(a.me)}")
        if not user:
            die(f"no GitLab user {a.me}")
        my_name = user[0]["name"]
        items = resolve_items(a.urls)
    except ApiError as e:
        die(str(e), 1)
    items = [i for i in items if i["iid"] not in a.exclude]
    if not items:
        die("no work items found. " + "; ".join(ERRORS), 1)

    digest = hashlib.sha1(" ".join(sorted(a.urls)).encode()).hexdigest()[:6]
    slug = f"{items[0]['key']}-x{len(a.urls)}-{digest}" if len(a.urls) > 1 else \
        (items[0]["key"] if ITEM_PATH.match(unquote(urlsplit(a.urls[0]).path)) else f"listing-{digest}")
    out = a.out or Path.home() / "triage/issue-batch" / dt.date.today().isoformat() / slug
    if out.exists() and any(out.iterdir()):
        if not (out / "items.txt").exists():
            die(f"{out} exists and is not a fetch folder; refusing to overwrite")
        shutil.rmtree(out)
    for d in ("issues", "mrs", "local"):
        (out / d).mkdir(parents=True, exist_ok=True)
    table(out / "items.txt", "key | state | assignees | labels | title | url | from",
          [(i["key"], i["state"], ",".join(i["assignees"]) or "-", ",".join(i["labels"]) or "-",
            i["title"], i["url"], i["source"]) for i in items])
    if len(items) > a.max:
        print(f"{len(items)}{'+' if len(items) >= 500 else ''} items, more than --max {a.max}. Listed in {out}/items.txt; nothing else fetched.", file=sys.stderr)
        print(out)
        sys.exit(3)

    def safely(item, fn, *args):
        try:
            fn(item, *args)
        except (ApiError, KeyError, ValueError, OSError) as e:
            item["failed"] = f"{type(e).__name__}: {e}"
            ERRORS.append(f"{item['key']}: {item['failed']}")

    def fetch(item):
        log(f"fetching {item['key']}")
        item.update(mrs=[], mentions=[], sites=[], mr=None, mr_why="")
        safely(item, fetch_issue, out)
        for mr in item["mrs"]:
            if not item.get("failed"):
                safely(item, fetch_mr, mr, out, a.me, my_name, a.active_hours)
        if item.get("failed"):
            return
        item["mr"], item["mr_why"] = choose_mr(item, a.mr)
        for site, repo in find_sites(item, a.sites):
            item["sites"].append(inspect(item, site, repo, item["mr"]))
        mr = item["mr"]
        # Best checkout first: at the MR head, then on its branch, then clean.
        item["sites"].sort(key=lambda s: (not s["at_mr"], not (mr and s["branch"] == mr["source_branch"]),
                                          bool(s["tracked"]), not s["head_pushed"]))
        if item["sites"]:
            (out / "local" / f"{item['key']}.md").write_text(
                f"# Local checkouts for {item['key']}\n\n" + "\n".join("\n".join(s["detail"]) for s in item["sites"]))

    with cf.ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(fetch, items))

    plans = []
    for i in items:
        action, reason = plan(i)
        mr = i["mr"]
        push = "-" if not mr else ("yes" if mr["mine"] else f"no (MR by {mr['author']['username']})")
        plans.append((i["key"], action, push, reason, i["sites"][0]["site"] if i["sites"] else "-",
                      mr["web_url"] if mr else "-", i["url"], i["title"]))
    table(out / "plan.txt", "key | action | push | reason | site | MR | work item | title", plans)
    table(out / "mrs.txt", "key | MR | state | draft | CI | unresolved threads | conflicts | target | fork | branch | last commit | title",
          [(i["key"], f"!{m['iid']}", m["state"], m["draft"], m.get("ci", "-"), m.get("unresolved", "-"),
            m.get("has_conflicts"), m["target_branch"], m.get("fork", "-"), m["source_branch"],
            f"{m['hours']}h ago by {m['last_author']}" if m.get("hours") is not None else "-", m["title"])
           for i in items for m in i["mrs"]]
          + [(i["key"], f"!{m['iid']}", m["state"], "mentions the item only, not its MR", m["title"])
             for i in items for m in i["mentions"]])
    touched = defaultdict(set)
    for i in items:
        for m in i["mrs"]:
            for f in m.get("files", []):
                touched[(i["project"], f)].add(f"{i['key']} !{m['iid']}")
    table(out / "overlaps.txt", "file | open MRs changing it",
          [(f, ", ".join(sorted(k))) for (_, f), k in sorted(touched.items())
           if len({x.split()[0] for x in k}) > 1])
    table(out / "local.txt", "key | repo | branch | HEAD | at MR head | MR ahead | MR behind target | dry-run merge | tracked changes | untracked | stashes | unpushed branches",
          [(i["key"], s["repo"], s["branch"], s["head"][:10], s["at_mr"], s["ahead"], s["behind"], s["merge"],
            len(s["tracked"]), len(s["untracked"]), s["stashes"], ",".join(s["unpushed"]) or "none")
           for i in items for s in i["sites"]])
    counts = Counter(p[1] for p in plans)
    info = [f"fetched: {dt.datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z}", *(f"input: {u}" for u in a.urls),
            f"items: {len(items)}; " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
            f"errors: {len(ERRORS)}", *(f"  {e}" for e in ERRORS)]
    (out / "FETCH-INFO.txt").write_text("\n".join(info) + "\n")
    print("\n".join(info), file=sys.stderr)
    print(out)


if __name__ == "__main__":
    main()

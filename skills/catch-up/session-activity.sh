#!/bin/bash
#
# Report when a Claude Code session was last worked on and what was asked in it,
# read from the session's transcript file rather than from the model's context.
#
# The transcript is the only reliable source for this: the context may have
# been compacted, and turns on a rewound branch are in the file but were never
# shown to the model that is now answering.
#
# A catch-up that another session asked for (/catch-up all sessions) is not the
# user being here: its turns are left out of the timing, so changes it reported
# but the user never read still count as new.
#
# Usage: session-activity.sh <session-id> [--gap-hours N] [--prompts N]
#   --gap-hours N   a pause of at least N hours counts as "away" (default 12)
#   --prompts N     list the last N typed prompts (default 15)
#
# Read-only. Requires: jq.

set -euo pipefail

SESSION_ID="${1:-}"
[ -n "$SESSION_ID" ] || { echo "usage: $(basename "$0") <session-id> [--gap-hours N] [--prompts N]" >&2; exit 2; }
shift
GAP_HOURS=12
PROMPTS=15
while [ $# -gt 0 ]; do
  case "$1" in
    --gap-hours) GAP_HOURS="$2"; shift 2 ;;
    --prompts) PROMPTS="$2"; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

# This script may be reached through a symlink in <config>/skills/, so resolve
# the real directory to find the repo's own scripts.
SELF_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SELF_DIR/../.." && pwd)"

# A session lives under whichever config dir the CLI was started with.
TRANSCRIPT=""
for cfg in "${CLAUDE_CONFIG_DIR:-}" "$HOME"/.claude "$HOME"/.claude-*; do
  [ -n "$cfg" ] && [ -d "$cfg/projects" ] || continue
  for f in "$cfg"/projects/*/"$SESSION_ID".jsonl; do
    [ -f "$f" ] && { TRANSCRIPT="$f"; break 2; }
  done
done
[ -n "$TRANSCRIPT" ] || { echo "No transcript found for session $SESSION_ID" >&2; exit 1; }

echo "transcript: $TRANSCRIPT"
echo "issue_fetch_script: $REPO_ROOT/scripts/fetch-issue-detail.sh"
echo "now: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo

# First pass keeps only the few small fields needed, so the slurp below stays
# cheap on a transcript of any size.
jq -c '
  select(.timestamp != null and (.isSidechain | not))
  | {
      type, subtype, uuid,
      parent: (.parentUuid // .logicalParentUuid),
      t: (.timestamp | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601),
      meta: ((.isMeta // false) or (.isCompactSummary // false)),
      # The phrase is the first line of the request; see SKILL.md.
      asked: (.origin.kind == "peer"
              and ((.origin.body // "") | startswith("Please run the catch-up skill in this session"))),
      peer: (.origin.kind == "peer"),
      human: ((.origin.kind // "human") == "human"),
      text: (
        if .type == "system" then (.content // "" | tostring)
        elif .type == "user" then
          (.message.content
           | if type == "string" then .
             elif type == "array" then (map(select(.type == "text") | .text) | join(" "))
             else "" end)
        else "" end
        | gsub("\\s+"; " ") | .[0:400]
      )
    }
' "$TRANSCRIPT" | jq -rs --argjson gap "$GAP_HOURS" --argjson n "$PROMPTS" '
  def day: strftime("%Y-%m-%d");
  def stamp: strftime("%Y-%m-%d %H:%M UTC");
  def ago($now): (($now - .) / 3600) as $h
    | if $h < 48 then "\($h | floor)h" else "\($h / 24 | floor) days" end;
  # Follow parent links from the newest entry: everything reached is the
  # branch the model is on now; anything else was rewound away.
  def branch($m; $leaf):
    {u: $leaf, acc: {}} | until(.u == null or .acc[.u]; .acc[.u] = true | .u = $m[.u]) | .acc;

  now as $now
  | (map(select(.uuid != null))) as $linked
  | ($linked | map({key: .uuid, value: .parent}) | from_entries) as $parents
  | branch($parents; ($linked | last | .uuid)) as $on
  # Mark the turns that belong to a requested catch-up: from the request until
  # the user types something or another session asks for something else.
  | (reduce .[] as $e ({on: false, out: []};
        (if $e.asked then .on = true
         elif $e.peer then .on = false
         elif $e.type == "user" and $e.human and ($e.meta | not) and ($e.text | length) > 0
         then .on = false else . end)
        | .on as $on | .out += [$e + {requested: $on}])
     | .out) as $marked
  | ($marked | map(select(.type == "user" or .type == "assistant"))) as $turns
  | ($turns | last | .requested // false) as $now_requested
  | ($turns | map(select(.asked) | .t)) as $asked
  | ($turns | map(select(.requested | not) | .t) | sort) as $times
  | ([range(0; ($times | length) - 1) | select($times[. + 1] - $times[.] >= $gap * 3600)] | last) as $i
  | (map(select(
        .type == "user" and (.meta | not) and (.text | length) > 0
        and (.text | test("^(<local-command|<bash-|<task-notification|<system-reminder|Caveat:|\\[Request interrupted)") | not)
      ))) as $prompts
  | "## Timing",
    "session started: \($times[0] | stamp)",
    (if $now_requested and ($times | length) > 0 then
       "last active before the latest pause: \($times[-1] | stamp) (\($times[-1] | ago($now)) ago)",
       "returned: not yet. This run was asked for by another session."
     elif $i == null then
       "no pause of \($gap)h or more: the session has been worked on continuously"
     else
       "last active before the latest pause: \($times[$i] | stamp) (\($times[$i] | ago($now)) ago)",
       "returned: \($times[$i + 1] | stamp) after \((($times[$i + 1] - $times[$i]) / 86400 * 10 | round) / 10) days away"
     end),
    (if ($asked | length) > 0 then
       "catch-ups asked for by another session (the user may not have read them): \($asked | map(stamp) | join(", "))"
     else empty end),
    "",
    "## Typed prompts per day",
    ($prompts | group_by(.t | day)[] | "\(.[0].t | day): \(length)"),
    "",
    "## Last \($n) typed prompts (oldest first)",
    "OFF-BRANCH = on a rewound branch: in the transcript, never in the current context.",
    ($prompts | .[-$n:][]
      | "\(.t | stamp)\(if $on[.uuid] then "" else " [OFF-BRANCH]" end): \(.text[0:300])"),
    "",
    "## Recaps written when the user stepped away (newest last)",
    (map(select(.type == "system" and .subtype == "away_summary")) | .[-3:][]
      | "\(.t | stamp): \(.text)")
'

#!/bin/bash
#
# List the Claude Code sessions that are open in a terminal right now, with
# how long ago the user last typed in each and a short excerpt of where each
# one stands.
#
# Only sessions of the current profile are listed: the one in
# $CLAUDE_CONFIG_DIR, or ~/.claude when that is not set. Other profiles are
# never read.
#
# Usage: open-sessions.sh [--over Nd|Nh] [--exclude SESSION_ID] [--brief]
#   --over      only sessions whose last typed prompt is at least this old
#   --exclude   leave this session out (the one asking)
#   --brief     one line per session, no excerpt
#
# A session is open when its process is alive, is the same process that
# registered (process IDs get reused), and has a terminal. Age is counted from
# the last prompt the user typed, so messages from other sessions, background
# task notices and built-in commands such as /clear do not make it look recent.
#
# "UNANSWERED" marks a session whose last typed prompt never got a written
# reply, and "INTERRUPTED" one where the user stopped that reply. "catch-up
# report" says when another session last had it catch up.
#
# Read-only. Requires: jq. Uses herdr for pane IDs when run inside it.

set -euo pipefail

OVER=""
EXCLUDE=""
BRIEF=0
usage() { echo "usage: $(basename "$0") [--over Nd|Nh] [--exclude SESSION_ID] [--brief]" >&2; exit 2; }
while [ $# -gt 0 ]; do
  case "$1" in
    --over) [ $# -ge 2 ] || usage; OVER="$2"; shift 2 ;;
    --exclude) [ $# -ge 2 ] || usage; EXCLUDE="$2"; shift 2 ;;
    --brief) BRIEF=1; shift ;;
    *) usage ;;
  esac
done
OVER_SECONDS=0
if [ -n "$OVER" ]; then
  [[ "$OVER" =~ ^([0-9]+)([dh])$ ]] || usage
  # 10# so that "08d" is not read as octal.
  case "${BASH_REMATCH[2]}" in
    d) OVER_SECONDS=$((10#${BASH_REMATCH[1]} * 86400)) ;;
    h) OVER_SECONDS=$((10#${BASH_REMATCH[1]} * 3600)) ;;
  esac
fi
command -v jq >/dev/null || { echo "ERROR: jq is required." >&2; exit 1; }

CONFIG="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
[ -d "$CONFIG/sessions" ] || { echo "No session registry at $CONFIG/sessions" >&2; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# pid -> herdr pane. Empty when not running inside herdr.
: > "$TMP/panes"
if [ "${HERDR_ENV:-}" = 1 ] && command -v herdr >/dev/null; then
  herdr workspace list > "$TMP/workspaces.json" 2>/dev/null || echo '{}' > "$TMP/workspaces.json"
  { herdr agent list 2>/dev/null || true; } \
    | jq -r '.result.agents[]? | [.pane_id, .workspace_id, .agent_status] | @tsv' > "$TMP/agents"
  while IFS=$'\t' read -r pane ws state; do
    label="$(jq -r --arg w "$ws" '.result.workspaces[]? | select(.workspace_id == $w) | "\(.label) #\(.number)"' "$TMP/workspaces.json")"
    { herdr pane process-info --pane "$pane" 2>/dev/null </dev/null || true; } \
      | jq -r --arg p "$pane" --arg l "$label" --arg s "$state" \
          '.result.process_info.foreground_processes[]? | [.pid, $p, $s, $l] | @tsv' >> "$TMP/panes"
  done < "$TMP/agents"
fi

read -r -d '' DIGEST <<'JQ' || true
def text:
  .message.content
  | if type == "string" then .
    elif type == "array" then ([.[] | select(.type == "text") | .text] | join("\n"))
    else "" end;
def secs: sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601;
def oneline: gsub("\\s+"; " ");
# Built-in commands (/clear, /list-agents) start with <command-name>; skills
# typed as slash commands start with <command-message> and do count.
def noise: test("^\\s*(<command-name>|<local-command|<bash-|<task-notification|<system-reminder|Caveat:|\\[Request interrupted|\\[Cross-session)");
reduce (inputs | fromjson? | select(type == "object" and (.isSidechain | not))) as $r
  ({title: "", prompts: [], reply: "", recap: "", waiting: "", requested: false, report: null};
   if $r.type == "ai-title" then .title = ($r.aiTitle // .title)
   elif $r.type == "custom-title" then .custom = ($r.customTitle // .custom)
   elif $r.type == "system" and $r.subtype == "away_summary" then
     .recap = ($r.content // "" | tostring | oneline | sub(" *\\(turn off recaps in /config\\)$"; ""))
   elif $r.type == "assistant" then
     ($r | text) as $t
     | if ($t | length) == 0 then .
       # A requested catch-up is not an answer to what the user last typed.
       # Some sessions only send their verdict, so look for the report itself.
       elif .requested then
         (if ($t | test("\\*\\*Verdict:")) then .report = ($r.timestamp | secs) else . end)
         | .reply = ($t | oneline)
       else .waiting = "" | .reply = ($t | oneline) end
   elif $r.type == "user" and $r.origin.kind == "peer" then
     # The phrase is the first line of the request; see SKILL.md.
     .requested = (($r.origin.body // "") | startswith("Please run the catch-up skill in this session"))
   elif $r.type == "user" and ($r.isMeta | not) and ($r.isCompactSummary | not)
        and (($r.origin.kind // "human") == "human") and $r.timestamp != null then
     ($r | text) as $t
     # Only a prompt with no written reply yet can be left open by this.
     | if ($t | test("^\\s*\\[Request interrupted")) then
         (if .waiting != "" then .waiting = "INTERRUPTED: the user stopped the reply to the last prompt; it may still matter" else . end)
       elif ($t | length) > 0 and ($t | noise | not)
       then .requested = false | .waiting = "UNANSWERED: the last prompt never got a written reply"
         | .prompts = (.prompts + [{t: ($r.timestamp | secs), text: ($t | oneline)}])[-3:]
       else . end
   else . end)
| (.prompts | last | .t // ($s.startedAt / 1000)) as $last
| {
    last: $last, age: (now - $last), name: $s.name, title: (.custom // .title),
    id: $s.sessionId, cwd: $s.cwd, tty: $tty, status: $s.status,
    pane: $pane, space: $space, herdr: $herdr,
    typed: (.prompts | length > 0), waiting: .waiting,
    report: (if .report then now - .report else null end),
    prompts: [.prompts[] | .text[0:200]],
    recap: .recap[0:500], reply: .reply[-600:]
  }
JQ

: > "$TMP/rows"
for reg in "$CONFIG"/sessions/*.json; do
  [ -f "$reg" ] || continue
  # A session can exit, or rewrite its file, while this loop runs.
  entry="$(jq -c 'select(.pid and .sessionId)' "$reg" 2>/dev/null || true)"
  [ -n "$entry" ] || continue
  pid="$(jq -r .pid <<<"$entry")"
  id="$(jq -r .sessionId <<<"$entry")"
  [ "$id" != "$EXCLUDE" ] || continue
  [ "$(jq -r '.kind // "interactive"' <<<"$entry")" = interactive ] || continue

  tty="$(ps -o tty= -p "$pid" 2>/dev/null | tr -d ' ' || true)"
  case "$tty" in ''|'?'|'??') continue ;; esac
  # The registry records the start time in UTC, in the format ps prints.
  started="$(LC_ALL=C TZ=UTC ps -o lstart= -p "$pid" 2>/dev/null | xargs || true)"
  registered="$(jq -r '.procStart // ""' <<<"$entry" | xargs)"
  [ -z "$registered" ] || [ "$started" = "$registered" ] || continue

  pane=""; herdr_state=""; space=""
  IFS=$'\t' read -r _ pane herdr_state space < <(awk -F'\t' -v p="$pid" '$1 == p' "$TMP/panes") || true

  transcript=/dev/null
  for f in "$CONFIG"/projects/*/"$id".jsonl; do
    [ -f "$f" ] && { transcript="$f"; break; }
  done
  jq -nRc --argjson s "$entry" --arg tty "$tty" --arg pane "$pane" \
    --arg space "$space" --arg herdr "$herdr_state" "$DIGEST" < "$transcript" >> "$TMP/rows"
done

jq -rs --argjson over "$OVER_SECONDS" --argjson brief "$BRIEF" --arg config "$CONFIG" '
  def ago: if . < 172800 then "\(. / 3600 | floor)h" else "\(. / 86400 | floor)d" end;
  length as $open
  | map(select(.age >= $over)) | sort_by(.age) as $rows
  | "profile: \($config)",
    "open sessions: \($open), matching: \($rows | length)",
    ($rows[]
     | "",
       "## \(if .title == "" then .name else .title end)",
       "name: \(.name) | last typed: \(.age | ago) ago\(if .typed then "" else " (nothing typed; counted from start)" end) | status: \(.status)\(if .herdr != "" then " | herdr: \(.herdr)" else "" end)",
       "where: \(if .pane != "" then "pane \(.pane) in \(.space)" else .tty end) | cwd: \(.cwd) | session: \(.id)",
       (if .waiting != "" then .waiting else empty end),
       (if .report then "catch-up report: written \(.report | ago) ago, in its own pane" else empty end),
       (if $brief == 1 then empty else
          (.prompts[] | "prompt: \(.)"),
          (if .recap != "" then "recap: \(.recap)" else empty end),
          (if .reply != "" then "end of last reply: \(.reply)" else empty end)
        end))
' "$TMP/rows"

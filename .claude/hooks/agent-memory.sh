#!/usr/bin/env bash
# SessionStart hook (startup|resume|clear|compact): role- and lane-scoped memory for agent teams.
# Design + probe: reports/2026-12-02-adr-lane-scoped-memory.md.
#
# The always-loaded core (CLAUDE.md + its @imports) is the same for every session. This hook adds
# ONE agent's own memory on top, resolved from disk on every start, so it survives compaction AND a
# process restart:
#   - any agent (orchestrator or worker): prints reports/team/<agent>/memory.md — its [orch] or
#     [lane:<agent>] lessons, curated by the ORCHESTRATOR (rules §10.42: one writer per curated
#     surface; workers send findings to their board.md inbox); AGENT_MEMORY=0 turns the body off;
#   - orchestrator: also a one-line-per-lane INDEX of the other memories (not their contents).
# Silent when there is no team (no .claude/agents/team-*.md), no mapping for this session, or an
# empty file — a solo project pays nothing. The memory body is capped at AGENT_MEMORY BYTES
# (.claude/keel-caps, default 8000; a byte cap is ≈ characters for English, fewer for Turkish), and
# the WHOLE output — header, index, warning included — is kept under 9500 bytes because Claude Code
# caps one hook's output at 10k. An overflow prints the head plus a warning, never silently. A
# symlinked memory.md is ignored (it could point at another agent's file). Always exits 0.
set -u
export LC_ALL=C   # every size below is BYTES (${#x} counts characters under a UTF-8 locale)
DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
ls "$DIR"/.claude/agents/team-*.md >/dev/null 2>&1 || exit 0
[ -f "$DIR/.claude/agent-team-sessions" ] || exit 0

payload="$(cat 2>/dev/null || true)"
sid="$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
case "$sid" in ''|*[!A-Za-z0-9_-]*) exit 0 ;; esac
# exact first-column match (a grep pattern would treat the id as a regex)
ag="$(awk -v s="$sid" '$1"" == s"" { print $2; exit }' "$DIR/.claude/agent-team-sessions" 2>/dev/null)"
case "$ag" in ''|*[!A-Za-z0-9_.-]*|.*) exit 0 ;; esac   # never a path: no '/', no leading dot
charter="$DIR/.claude/agents/team-${ag}.md"
[ -f "$charter" ] || exit 0

cap=8000
if [ -f "$DIR/.claude/keel-caps" ]; then
  while IFS='=' read -r k v || [ -n "$k" ]; do   # `|| [ -n ]`: a last line without a newline still counts
    v="${v%%#*}"
    k="$(printf '%s' "$k" | tr -d '[:space:]\r')"; v="$(printf '%s' "$v" | tr -cd '0-9')"
    # no digits (empty / comment-only) → keep the default; all zeros → 0 (disabled); else ≤ 6 digits
    [ -n "$v" ] && { v="$(printf '%s' "$v" | sed 's/^0*//')"; v="${v:-0}"; v="${v:0:6}"; }
    [ "$k" = AGENT_MEMORY ] && [ -n "$v" ] && cap=$v
  done < "$DIR/.claude/keel-caps"
fi
orch=0; grep -q '^Role: orchestrator' "$charter" 2>/dev/null && orch=1
mem="$DIR/reports/team/${ag}/memory.md"
[ -L "$mem" ] && mem=""

# Orchestrator index FIRST, so its size counts against the output budget (≤ 20 lines + a "more" line).
idx=""
if [ "$orch" = 1 ]; then
  k=0; more=0
  for f in "$DIR"/reports/team/*/memory.md; do
    [ -s "$f" ] && [ ! -L "$f" ] || continue
    n="$(basename "$(dirname "$f")")"
    [ "$n" = "$ag" ] && continue
    k=$((k + 1)); [ "$k" -gt 20 ] && { more=$((more + 1)); continue; }
    idx="${idx}  @${n}: $(grep -c '^- ' "$f") entries, $(wc -c < "$f") bytes"$'\n'
  done
  [ "$more" -gt 0 ] && idx="${idx}  … and ${more} more (ls reports/team/*/memory.md)"$'\n'
  [ -n "$idx" ] && idx="[keel] Lane memories (each loaded only by its own agent; Read one when routing or reviewing that lane):"$'\n'"$idx"
fi
# whole-output budget: body ≤ 9000 − index − the agent name (repeated 3× in the header + warning),
# leaving ~500 bytes of the 9500 for the fixed text of those two lines
budget=$((9000 - ${#idx} - 3 * ${#ag}))
[ "$cap" -gt "$budget" ] && cap=$budget
[ "$cap" -le 0 ] && mem=""   # AGENT_MEMORY=0 disables the body (the orchestrator index still prints)

if [ -n "$mem" ] && [ -s "$mem" ]; then
  size=$(wc -c < "$mem")
  if [ "$orch" = 1 ]; then
    echo "[keel] Your role memory, @${ag} (reports/team/${ag}/memory.md — [orch] lessons, loaded only by you):"
  else
    echo "[keel] Your lane memory, @${ag} (reports/team/${ag}/memory.md — curated by the orchestrator; send new findings to your board.md inbox, never edit this file):"
  fi
  if [ "$size" -le "$cap" ]; then
    cat "$mem"; [ -n "$(tail -c1 "$mem")" ] && echo   # a file without a final newline must not glue onto the next line
  else
    # cut at the last whole line inside the cap (a byte cut can split a line or a UTF-8 character)
    chunk="$(head -c "$cap" "$mem"; printf x)"; chunk="${chunk%x}"
    case "$chunk" in
      *$'\n'*) [ "${chunk: -1}" = $'\n' ] || chunk="${chunk%$'\n'*}"$'\n'; printf '%s' "$chunk" ;;
      *) chunk="" ;;
    esac
    echo "[keel] reports/team/${ag}/memory.md is ${size} bytes, over the ${cap}-byte budget (AGENT_MEMORY in .claude/keel-caps, minus the lane index): the rest was NOT loaded — the orchestrator should distill it (/keel-distill)."
  fi
fi
printf '%s' "$idx"
exit 0

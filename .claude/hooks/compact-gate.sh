#!/usr/bin/env bash
# PreCompact hook, matcher "manual" — the ENFORCEMENT the warning lacked: block a manual /compact
# while the disk is stale (THIS session changed the tree but its surface is untouched), with "write
# it down first". Exit 2 = block (per current docs, "Exit code 2 behavior": PreCompact blocks
# compaction); on older CLIs exit 2 only showed stderr — so this degrades to a loud warning, never
# breaks. Auto-compact is NEVER blocked (a blocked auto-compact could wedge a full-context session):
# the matcher restricts us to manual, and a payload check backstops CLIs that ignore the matcher.
set -u
DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
payload="$(cat 2>/dev/null || true)"

# Not a Keel project (no handover file) → never gate. Matters when the keel PLUGIN is installed
# globally: without this, every dirty non-Keel repo would have /compact blocked.
[ -f "$DIR/HANDOVER.md" ] || [ -f "$DIR/HANDOVER.local.md" ] || exit 0

# Auto-compact backstop: if a CLI ignores the "manual" matcher, still let auto pass.
printf '%s' "$payload" | grep -q '"trigger"[[:space:]]*:[[:space:]]*"auto"' && exit 0

# Emergency bypasses (documented in the block message):
#  - one-shot marker:  touch .claude/compact-force && /compact   (consumed on use)
#  - inline token:     /compact keel-force   (works when the CLI forwards custom instructions)
if [ -f "$DIR/.claude/compact-force" ]; then rm -f "$DIR/.claude/compact-force"; exit 0; fi
printf '%s' "$payload" | grep -qi 'keel-force' && exit 0

git -C "$DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0

# Whose surface: the ROLE decides (rules §10.42, same logic as pre-compact-snapshot.sh). A WORKER
# never writes HANDOVER, so blocking it with "run /keel-compact" named a remedy it may not use —
# field: two workers blocked, both forced through within seconds. Its surface is its own board.
sid="$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
ag=""
[ -n "$sid" ] && [ -f "$DIR/.claude/agent-team-sessions" ] \
  && ag="$(grep -m1 "^${sid} " "$DIR/.claude/agent-team-sessions" 2>/dev/null | awk '{print $2}')"
tp="$(printf '%s' "$payload" | sed -n 's/.*"transcript_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"   # this session's own record of what it did
surface="HANDOVER.md"
if [ -n "$ag" ] && grep -q '^Role: worker' "$DIR/.claude/agents/team-${ag}.md" 2>/dev/null; then
  surface="reports/team/${ag}/board.md"
fi
# A repo whose HANDOVER.md is not its own (the kit itself: a shipped template) keeps the session block in a
# git-ignored HANDOVER.local.md; where that file exists it is the surface (docs/memory-files.md).
[ "$surface" = "HANDOVER.md" ] && [ -f "$DIR/HANDOVER.local.md" ] && surface="HANDOVER.local.md"

# What THIS session changed, against the baseline the SessionStart hook recorded (session_tree.py):
# a team tree is never clean, so "tree dirty?" blocked sessions that had changed nothing. A surface
# update is a checkpoint: work after it gates again, committing what it described does not.
verdict="$(python3 "$(dirname "$0")/session_tree.py" check "$DIR" "$sid" "$surface" "$ag" "$tp" 2>/dev/null)"
case "$verdict" in
  quiet) exit 0 ;;
  stale) ;;
  *) # nobase (the session predates its baseline, or no python): the old dirty-tree test.
    # Telemetry must never trigger the gate: exclude .claude/ritual-log (normally git-ignored
    # anyway; this guards projects that skipped the .gitignore hunk) and the stats report it feeds.
    changed="$(git -C "$DIR" status --porcelain 2>/dev/null | grep -vE '\.claude/ritual-log|reports/ritual-stats\.md|^\?\? reports/$')"
    [ -z "$changed" ] && exit 0                                          # clean tree → nothing unsaved
    # The local record is ignored by git, or untracked for ever: only its age says anything.
    if [ "$surface" = "HANDOVER.local.md" ]; then
      [ -n "$(find -L "$DIR/$surface" -mmin -30 2>/dev/null)" ] && exit 0
    # Surface modified in the working tree → the ritual ran (or is running) → fresh enough.
    elif [ -n "$(git -C "$DIR" status --porcelain -- "$surface" 2>/dev/null)" ]; then
      exit 0
    fi
    # Surface committed as the most recent history touching it AND that commit is FRESH (≤30 min):
    # covers "write it → approved commit → compact right after". The freshness bound matters —
    # without it, any session starting from a surface-carrying commit would pass forever.
    last=$(git -C "$DIR" log -1 --format=%H -- "$surface" 2>/dev/null)
    if [ -n "$last" ]; then
      behind=$(git -C "$DIR" rev-list --count "${last}..HEAD" 2>/dev/null || echo 0)
      age=$(( $(date +%s) - $(git -C "$DIR" log -1 --format=%ct -- "$surface" 2>/dev/null || echo 0) ))
      [ "${behind:-0}" -eq 0 ] && [ "$age" -le 1800 ] && exit 0
    fi ;;
esac

[ -n "${CLAUDE_PROJECT_DIR:-}" ] && \
  echo "$(date '+%F %T') compact-gate BLOCK${ag:+ @$ag}: stale manual /compact" >> "${CLAUDE_PROJECT_DIR}/.claude/ritual-log" 2>/dev/null || true
if [ "${surface#HANDOVER}" != "$surface" ]; then
  echo "[keel] /compact BLOCKED: this session changed the tree but ${surface} was not updated — the summary would be the only record of this session. Run /keel-compact (refreshes HANDOVER/LESSONS/TASKS/PLAN, then hands you back to /compact). Emergency bypass: '/compact keel-force' or 'touch .claude/compact-force' then /compact." >&2
else
  echo "[keel] /compact BLOCKED: this session changed the tree but ${surface} was not updated — write what you did and why there, then /compact again. Rituals are the orchestrator's (rules §10.42): do not run /keel-compact or /keel-handover. Emergency bypass: '/compact keel-force' or 'touch .claude/compact-force' then /compact." >&2
fi
exit 2

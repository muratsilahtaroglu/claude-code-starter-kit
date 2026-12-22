#!/usr/bin/env bash
# Stop hook — gentle, NON-blocking nudge to write the session's WHY down when THIS session changed
# the tree but its durable surface is untouched (rules.md §1.4). Always exits 0 (never blocks stopping).
#
# "This session" is measured against the baseline session-start-reground.sh records (session_tree.py):
# a team repo's tree is never clean, and the old "tree dirty?" test fired on every turn (field: 686
# nudges in one log, 60-190 a day) — a reminder that always shows is one nobody reads. A session that
# started before the baseline existed falls back to the old test.
# The surface follows the ROLE (rules §10.42, same logic as pre-compact-snapshot.sh): a WORKER never
# writes HANDOVER — its WHY goes to reports/team/<agent>/board.md, and it is never told to run a ritual.

DIR="${CLAUDE_PROJECT_DIR:-.}"
payload="$(cat 2>/dev/null || true)"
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

verdict="$(python3 "$(dirname "$0")/session_tree.py" check "$DIR" "$sid" "$surface" "$ag" "$tp" 2>/dev/null)"
case "$verdict" in
  quiet) exit 0 ;;
  stale) ;;
  *) # nobase / no python: the old test. Ask git about the exact file (an unanchored grep would be
     # fooled by e.g. backend/HANDOVER.md).
     [ -z "$(git -C "$DIR" status --porcelain 2>/dev/null)" ] && exit 0
     if [ "$surface" = "HANDOVER.local.md" ]; then   # ignored by git: only its age says anything
       [ -n "$(find -L "$DIR/$surface" -mmin -30 2>/dev/null)" ] && exit 0
     else
       [ -n "$(git -C "$DIR" status --porcelain -- "$surface" 2>/dev/null)" ] && exit 0
     fi ;;
esac

# Telemetry (rules §9 observability): record that the nudge actually FIRED. Without this line a
# Stop hook is invisible — "did the handover reminder ever appear?" cannot be answered from the
# ritual-log, which is the only durable record of what the enforcement layer did. Guarded on
# CLAUDE_PROJECT_DIR so an ad-hoc probe never writes into the live log.
[ -n "${CLAUDE_PROJECT_DIR:-}" ] && \
  echo "$(date '+%F %T') nudge handover${ag:+ @$ag}" >> "${CLAUDE_PROJECT_DIR}/.claude/ritual-log" 2>/dev/null || true
if [ "${surface#HANDOVER}" != "$surface" ]; then
  printf '{"systemMessage":"Reminder (rules.md §1.4): this session changed the tree but %s was not updated — consider /keel-handover before ending (about to /compact? run /keel-compact instead: it refreshes the disk first, then hands off)."}\n' "$surface"
else
  printf '{"systemMessage":"Reminder (rules.md §10.42): this session changed the tree but %s was not updated — write what you did and why there before ending. /keel-handover and /keel-compact are the orchestrator'"'"'s (rules §10.42), not yours."}\n' "$surface"
fi
exit 0

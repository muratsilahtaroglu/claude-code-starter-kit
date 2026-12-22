#!/usr/bin/env bash
# PreCompact hook (manual + auto) — side-effect only: PreCompact stdout CANNOT inject instructions
# into the compaction summary (that's SessionStart's job — see session-start-reground.sh); the
# manual-compact BLOCKING gate lives in compact-gate.sh (matcher "manual"). What this one CAN do is
# make compaction safe: snapshot the memory files so nothing is lost if the summary goes wrong, and
# warn (systemMessage) if the handover looks stale. Always exits 0 — never blocks auto-compact.
set -u
DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
payload="$(cat 2>/dev/null || true)"   # carries "trigger": manual|auto
SNAP="$DIR/.claude/snapshots"

# If the snapshot dir can't be created, say so loudly — a silent no-op would defeat the safety net —
# but still fall through to the staleness warning below.
if mkdir -p "$SNAP" 2>/dev/null; then
  ts=$(date +%Y%m%d-%H%M%S)
  for f in HANDOVER.md HANDOVER.local.md LESSONS.md TASKS.md; do
    [ -f "$DIR/$f" ] && cp "$DIR/$f" "$SNAP/${ts}-${f}" 2>/dev/null
  done
  # Prune: keep the 30 most recent SELF-GENERATED snapshots only (never touch user-dropped files).
  ls -1t "$SNAP" 2>/dev/null | tail -n +31 | while IFS= read -r old; do
    case "$old" in
      [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-*-*.md) rm -f "$SNAP/$old" ;;
    esac
  done
else
  printf '{"systemMessage":"[keel] pre-compact snapshot FAILED: cannot create .claude/snapshots/ — memory files are NOT backed up for this compaction."}\n'
fi

# Stale-disk warning: tree changed but THIS session's durable surface is untouched → the summary may
# be the only record. The surface depends on the ROLE (rules §10.42 single writer): a WORKER never
# writes HANDOVER — its WHY belongs in its own board — so its debt is judged against, and settled on,
# `reports/team/<agent>/board.md`. Orchestrator / solo / unidentified sessions: HANDOVER.md.
# Ask git about the exact file (an unanchored grep would be fooled by e.g. backend/HANDOVER.md).
sid=$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
ag=""
[ -n "$sid" ] && [ -f "$DIR/.claude/agent-team-sessions" ] \
  && ag=$(grep -m1 "^${sid} " "$DIR/.claude/agent-team-sessions" 2>/dev/null | awk '{print $2}')
tp="$(printf '%s' "$payload" | sed -n 's/.*"transcript_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"   # this session's own record of what it did
surface="HANDOVER.md"
if [ -n "$ag" ] && grep -q '^Role: worker' "$DIR/.claude/agents/team-${ag}.md" 2>/dev/null; then
  surface="reports/team/${ag}/board.md"
fi
# A repo whose HANDOVER.md is not its own (the kit itself: a shipped template) keeps the session block in a
# git-ignored HANDOVER.local.md; where that file exists it is the surface (docs/memory-files.md).
[ "$surface" = "HANDOVER.md" ] && [ -f "$DIR/HANDOVER.local.md" ] && surface="HANDOVER.local.md"
# Judged against THIS session's baseline (session_tree.py, recorded at SessionStart): a team tree is
# never clean, and "surface not dirty" read a surface COMMITTED minutes earlier as "untouched" (field:
# HANDOVER committed 09:42, STALE-DISK at the 09:47 compact). No baseline → the old dirty-tree test.
stale=0
if git -C "$DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  case "$(python3 "$(dirname "$0")/session_tree.py" check "$DIR" "$sid" "$surface" "$ag" "$tp" 2>/dev/null)" in
    stale) stale=1 ;;
    quiet) ;;
    *) if [ "$surface" = "HANDOVER.local.md" ]; then   # ignored by git: only its age says anything
         fresh="$(find -L "$DIR/$surface" -mmin -30 2>/dev/null)"
       else
         fresh="$(git -C "$DIR" status --porcelain -- "$surface" 2>/dev/null)"
       fi
       [ -n "$(git -C "$DIR" status --porcelain 2>/dev/null)" ] && [ -z "$fresh" ] && stale=1 ;;
  esac
  if [ "$stale" -eq 1 ]; then
    # DURABLE marker first: the systemMessage below dies with the context it warns, so an AUTO
    # compaction would otherwise leave NO record that this boundary was crossed without a handover
    # block (field case: a fix committed at 07:41, auto-compact at 07:43, its WHY reached disk at
    # 07:53 only because a ritual happened to run). The SessionStart hook reads this line back.
    trig=$(printf '%s' "$payload" | grep -o '"trigger"[[:space:]]*:[[:space:]]*"[a-z]*"' | grep -o '[a-z]*"$' | tr -d '"')
    # Only under a real invocation: a hand-piped probe must not leave a false debt in the live log.
    [ -n "${CLAUDE_PROJECT_DIR:-}" ] && \
      echo "$(date '+%F %T') compact ${trig:-?} STALE-DISK${ag:+ @$ag}: session changed the tree, ${surface} untouched" >> "${CLAUDE_PROJECT_DIR}/.claude/ritual-log" 2>/dev/null || true
    if [ "${surface#HANDOVER}" != "$surface" ]; then
      nxt="Next time run /keel-compact"
    else
      nxt="Next time write your board first — rituals are the orchestrator's (rules §10.42)"
    fi
    printf '{"systemMessage":"[keel] Compacting with a dirty tree but %s not updated — the WHY of this work may now exist only in the summary. A STALE-DISK line was written to .claude/ritual-log; the next session start asks you to settle it first. %s (snapshot saved to .claude/snapshots/)."}\n' "$surface" "$nxt"
  fi
fi
exit 0

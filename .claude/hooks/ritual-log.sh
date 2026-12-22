#!/usr/bin/env bash
# Multi-event telemetry hook — appends one line per interesting event to `.claude/ritual-log`
# (git-ignored, machine-local): skills invoked via the Skill tool, compact boundaries (manual/auto),
# session starts. Answers "which skills/hooks ran, how often, in which compact interval" — grep the
# file; compact/session lines are the interval boundaries. The blocking hooks (block-dangerous,
# compact-gate) also append their BLOCK events here. Past 1200 lines a
# session start trims it to the last 1000. Always exits 0 — telemetry must never break work (every write is best-effort).
# One script, five registrations: PreToolUse(matcher Skill) + UserPromptSubmit +
# UserPromptExpansion + PreCompact + SessionStart.
#
# THREE CONTRACTS THIS FILE KEEPS (all learned the hard way):
#  1. Telemetry is written ONLY when CLAUDE_PROJECT_DIR is set. Claude Code exports it to every
#     hook, so a real invocation always has it; an ad-hoc probe piping a payload by hand does not.
#     Defaulting to $(pwd) let test runs write into the LIVE log — the duplicate-line detector then
#     cried "hooks are double-firing, uninstall your plugin" for two days over a plugin that was
#     not installed. Measurement must never contaminate the thing it measures.
#  2. Every line carries the writing session's @agent when one is adopted, resolved from
#     .claude/agent-team-sessions (session_id -> agent, the same map the reground hook reads).
#     Without it an agent team's sessions all write to one log with no attribution: "which agent
#     compacted?" and "whose skill call was that?" become unanswerable exactly when a team makes
#     them matter. Absent map or unadopted session -> no tag, never a failure.
#  3. A trim does not lose the log. A team's windows start in the same second and every other hook appends
#     without a lock. The first version (`tail > LOG.tmp && mv`) shared one temp name: a second start
#     truncated it while the first moved it, and the whole log was gone (2026-12-22: 24 of 60 rounds with
#     4 parallel starts). Now one start trims, the others skip, and lines that land in the old file
#     within 0.2 s of the swap are carried over (after newer ones). Limits: a hook stalled longer than
#     that loses its line. On Windows nothing is carried over, and without flock two trims can overlap:
#     a few lines may be lost or repeated there.
set -u
DIR="${CLAUDE_PROJECT_DIR:-}"
[ -n "$DIR" ] || exit 0
LOG="$DIR/.claude/ritual-log"
payload="$(cat 2>/dev/null || true)"

agent_tag() { # -> "@name " when this session adopted an agent identity, else ""
  sid="$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
  [ -n "$sid" ] || return 0
  [ -f "$DIR/.claude/agent-team-sessions" ] || return 0
  ag="$(grep -m1 "^${sid} " "$DIR/.claude/agent-team-sessions" 2>/dev/null | awk '{print $2}')"
  [ -n "$ag" ] && printf '@%s ' "$ag"
  return 0
}
get() { printf '%s' "$payload" | python3 -c "import sys,json;d=json.load(sys.stdin);print($1)" 2>/dev/null || true; }

trim() { # -> the last 1000 lines, atomically; see contract 3
  python3 -I - "$LOG" 2>/dev/null <<'PY' || true
import glob, os, shutil, sys, time

log = os.path.realpath(sys.argv[1])
lock = open(log + ".lock", "a")
try:
    import fcntl
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except ImportError:
    pass                                        # no flock on this platform: the temp name is still our own
except OSError:
    sys.exit(0)                                 # another start is trimming
base = glob.escape(log)
for p in glob.glob(base + ".tmp") + glob.glob(base + ".tmp.[0-9]*"):    # left by a trim that was killed
    try:
        if time.time() - os.lstat(p).st_mtime > 3600:
            os.unlink(p)
    except OSError:
        pass                                    # never a reason not to trim
old = open(log, "rb")
lines = old.read().split(b"\n")
if len(lines) <= 1201:
    sys.exit(0)                                 # it already did
tmp = "%s.tmp.%d" % (log, os.getpid())
try:
    with open(tmp, "wb") as f:
        f.write(b"\n".join(lines[-1001:]))      # the last piece is what follows the final newline
    shutil.copymode(log, tmp)
    try:
        os.replace(tmp, log)
    except PermissionError:                     # Windows refuses while we hold the old file open
        old.close()
        os.replace(tmp, log)
        sys.exit(0)
finally:
    if os.path.exists(tmp):
        os.unlink(tmp)
for _ in range(10):                             # a hook that opened the old file just before the swap
    time.sleep(0.02)
    late = old.read()
    if late:
        with open(log, "ab") as f:
            f.write(late)
PY
}

ev="$(get "d.get('hook_event_name','')")"
case "$ev" in
  PreToolUse)   line="skill $(get "d.get('tool_input',{}).get('skill','?')")" ;;
  UserPromptExpansion)
                # a user-typed CUSTOM command expanding into its prompt (/keel-*, /code-review) —
                # the gap the Skill-tool matcher can't see (it only fires on agent-side calls).
                # Built-ins never reach this event; they are the UserPromptSubmit case below.
                line="command $(get "d.get('command_name', d.get('command','?'))")" ;;
  UserPromptSubmit)
                # the ONLY event that sees BUILT-IN commands the user types (/compact, /model,
                # /hooks…) — per docs UserPromptExpansion fires for custom commands only.
                # PRIVACY CONTRACT: a prompt that is not a slash command is NEVER logged, and of
                # a slash command only the FIRST token is kept — arguments may carry secrets.
                p="$(get "d.get('prompt','')")"
                case "$p" in
                  /*) line="typed ${p%%[[:space:]]*}" ;;
                  *)  exit 0 ;;
                esac ;;
  PreCompact)   line="compact $(get "d.get('trigger','?')")" ;;
  SessionStart) line="session-start $(get "d.get('source','?')")"
                if [ -f "$LOG" ] && [ "$(wc -l < "$LOG" 2>/dev/null || echo 0)" -gt 1200 ]; then trim; fi ;;
  *)            line="event ${ev:-unknown}" ;;
esac

mkdir -p "$DIR/.claude" 2>/dev/null || exit 0
printf '%s %s%s\n' "$(date '+%F %T')" "$(agent_tag)" "$line" >> "$LOG" 2>/dev/null || true
exit 0

#!/usr/bin/env bash
# PreToolUse(Bash) hook — blocks a few catastrophic / secret-leaking commands (rules.md §5,§6),
# plus one measured WASTE pattern: a foreground wait loop (rule 5).
# Contract: read the tool call as JSON on stdin; exit 2 = BLOCK the command, exit 0 = allow.
# Deliberately conservative (few, high-signal patterns) so it doesn't nag on normal work. Tune freely.

# Fail-open trade-off (documented): if python3 is missing or stdin isn't JSON, we allow with a stderr
# note rather than blocking every Bash call — this hook is belt-and-suspenders on top of rules.md, and
# a broken guard must not brick the session. The gitleaks pre-commit hook + CI are the backstops.
# HOW THE RULES READ A COMMAND. Rules 1-4 are decided by shell_read.py, which splits the command into
# words like a shell does and looks at what actually RUNS: quoted text, comments and a heredoc that is
# data are never commands, and a script handed to a shell (`bash -c`, `eval`, `$( )`) is judged like the
# command itself. The regexes further down are the FALLBACK, used only when shell_read.py is missing,
# raises or overruns 2 s — the hook is then exactly as good, and as noisy, as it was before 2026-12-22.
# Output lines of the parse: 1 = foreground wait loop (rule 5, bash_input.py) · 2 = the @agent tag ·
# 3 = why rules 1-4 forbid it, empty = allowed, "?" = not decided, use the fallback · rest = the command.
# Each helper has its own time budget and failure: one never switches the other off.
parsed="$(python3 -c 'import sys, json
d = json.load(sys.stdin)
t = d.get("tool_input", {})
ag = ""
try:  # the @agent of this session, for the telemetry tag: an EXACT first-column match, never a substring
    import os
    sid = d.get("session_id")
    m = os.path.join(os.environ.get("CLAUDE_PROJECT_DIR") or "", ".claude", "agent-team-sessions")
    if isinstance(sid, str) and sid and os.environ.get("CLAUDE_PROJECT_DIR") and os.path.isfile(m):
        with open(m, encoding="utf-8", errors="replace") as fh:  # isfile: a FIFO here would hang every call
            for ln in fh:
                f = ln.split()
                if len(f) > 1 and f[0] == sid:
                    ag = f[1]
                    break
except Exception:
    ag = ""
ag = ag.encode("ascii", "replace").decode()  # telemetry must never crash the parse (fail-open)
c = t.get("command", "") or ""
w, v = "0", "?"
import signal
armed = hasattr(signal, "SIGALRM")  # absent on Windows: the parse is linear, run it unarmed
try:
    if armed:
        signal.signal(signal.SIGALRM, lambda *a: (_ for _ in ()).throw(TimeoutError()))
        signal.alarm(2)
    sys.path.insert(0, sys.argv[1])
    import shell_read
    v = shell_read.danger(c)
except BaseException:
    v = "?"
finally:
    if armed:
        signal.alarm(0)
try:
    if armed:
        signal.alarm(2)
    import bash_input
    w = "1" if bash_input.wait_loop(c, bool(t.get("run_in_background"))) else "0"
except BaseException:
    w = "0"
finally:
    if armed:
        signal.alarm(0)
try:  # a character this locale cannot print must not switch the hook off
    sys.stdout.reconfigure(errors="backslashreplace")
except Exception:
    pass
print(w); print(ag); print(v); print(c)' "$(dirname "$0")" 2>/dev/null)" \
  || echo "block-dangerous.sh: could not parse hook input — allowing (check python3)" >&2
waitloop="${parsed%%$'\n'*}"
rest="${parsed#*$'\n'}"
[ "$rest" = "$parsed" ] && rest=""
ag="${rest%%$'\n'*}"
rest="${rest#*$'\n'}"
verdict="${rest%%$'\n'*}"
cmd="${rest#*$'\n'}"
[ "$cmd" = "$rest" ] && cmd=""
[ -z "$cmd" ] && exit 0

block() {
  # telemetry (best-effort): BLOCK events land in the ritual-log too
  # Telemetry only from a REAL invocation: Claude Code exports CLAUDE_PROJECT_DIR to every hook,
  # an ad-hoc probe does not. Defaulting to "." let probe runs pollute the live log (2026-08-19).
  # The BLOCK itself never depends on this — the guard is below, unconditional.
  # Tagged with the session's @agent (agent teams), so a BLOCK can be traced to the lane that tried it.
  if [ -n "${CLAUDE_PROJECT_DIR:-}" ]; then
    echo "$(date '+%F %T') block-dangerous BLOCK${ag:+ @$ag}: $1" >> "${CLAUDE_PROJECT_DIR}/.claude/ritual-log" 2>/dev/null || true
  fi
  echo "BLOCKED by .claude/hooks/block-dangerous.sh: $1" >&2; exit 2
}

[ -n "$verdict" ] && [ "$verdict" != "?" ] && block "$verdict"

if [ "$verdict" = "?" ]; then   # ---- FALLBACK for rules 1-4 (see the header); do not add patterns here
# 1) Recursive delete of root / home / cwd — including the whole-cwd GLOBS (rm -rf * / .* / .[!.]*).
#    Flags and TARGET are matched INDEPENDENTLY: the old pattern required them adjacent, which is
#    exactly what let `rm -rf -- /` and `rm -rf --no-preserve-root /` through (the separator/long
#    flag sits between them) while `rm -rf *` never matched a target at all — three shipped
#    bypasses, found 2026-08-18 (reports/2026-08-18-hook-audit.md).
#    Scoped per shell SEGMENT (split on |;&) and only to what follows the `rm` token, so a target
#    belonging to a DIFFERENT command is not attributed to rm: `rm -rf ./build && cd /` and
#    `find . -exec rm -rf {} +` stay allowed.
#    A catastrophic target is a STANDALONE token — / // /* ~ ~/ ~/* $HOME . ./ ./* * ** .* .[!.]*
#    — never a scoped path (./build, /srv/app, ~/proj/x) nor a filtered glob (*.log, build/*).
#    (No \b anywhere in this file — it is a GNU extension that silently never matches on
#    BSD/macOS grep, i.e. a guard that quietly stops guarding on someone else's laptop.)
#    Finally, `rm` must sit in COMMAND position — segment start, seeing through a wrapper and its
#    flags (sudo -u root rm … is NOT covered — a wrapper flag that takes a VALUE hides the
#    command; `xargs -0 rm …` and plain `sudo rm …` are). Stated rather than silently assumed.
#    Matching an `rm` token ANYWHERE fires on everyday commands that merely contain one —
#    `docker build --rm -f Dockerfile .` and `git rm -r --cached .` both tripped it during this
#    fix, and a guard that nags on normal work gets disabled, which costs more than it saves.
rm_flag='([[:space:]]-[a-zA-Z]*[rf][a-zA-Z]*([[:space:]]|$)|[[:space:]]--(recursive|force)([[:space:]]|$))'
rm_target='(^|[[:space:]])(/|~|\$HOME|\.|\*|\.\[!\.\]\*)[/*]*([[:space:]]|$)'
while IFS= read -r seg; do
  seg="$(printf '%s' "$seg" | sed -E 's/^[[:space:]]*//; s/^(sudo|command|time|nohup|xargs)([[:space:]]+-[^[:space:]]+)*[[:space:]]+//')"
  printf '%s' "$seg" | grep -Eq '^rm([[:space:]]|$)' || continue
  args="$(printf '%s' "$seg" | sed -E 's/^rm//')"
  printf '%s' "$args" | grep -Eq "$rm_flag" || continue
  if printf '%s' "$args" | grep -Eq "$rm_target"; then
    block "recursive delete of root/home/cwd (or a whole-cwd glob)"
  fi
done <<EOF
$(printf '%s' "$cmd" | tr '|;&' '\n')
EOF

# 2) Force push (allow the safer --force-with-lease). A leading '+' on a refspec (git push
#    origin +main) is git's OWN short form for --force and was slipping past both this rule and
#    owner-guard's main-branch wall — one blind spot in two independent walls (audit 2026-08-18).
#    Checked per SEGMENT like rule 1: scanning the whole command read `echo +done` in an
#    unrelated segment as a force refspec.
push_force='(--force([[:space:]]|=|$)|[[:space:]]-f([[:space:]]|$)|[[:space:]]\+[A-Za-z0-9_/.:^~-]+([[:space:]]|$))'
while IFS= read -r seg; do
  printf '%s' "$seg" | grep -Eq 'git[[:space:]]+push' || continue
  printf '%s' "$seg" | grep -Eq "$push_force" || continue
  printf '%s' "$seg" | grep -q 'force-with-lease' && continue
  block "git push --force — use --force-with-lease and get approval (rules.md §6)"
done <<EOF
$(printf '%s' "$cmd" | tr '|;&' '\n')
EOF

# 3) Staging a real .env — including variants (.env.production/.env.local/...) but not .env.example.
#    The allowed name is STRIPPED first, so `git add .env .env.example` can't ride along on the
#    exclusion, and the variant pattern catches `.env.<anything>`. The check is scoped to the
#    command SEGMENTS (split on |;&) that actually contain `git add` — a `.env` in an unrelated
#    segment (e.g. `git add -A && git diff | grep '\.env'`) is a grep pattern, not a staged file
#    (this false-positive bit two real projects). Trade-off: an exotic `echo .env | xargs git add`
#    now passes — the pre-commit no-tracked-dotenv hook + CI secret-file guard are the backstops.
if printf '%s' "$cmd" | grep -Eq 'git[[:space:]]+add'; then
  stripped="$(printf '%s' "$cmd" | sed 's/\.env\.example//g')"
  if printf '%s\n' "$stripped" | tr '|;&' '\n\n\n' | grep -E 'git[[:space:]]+add' \
     | grep -Eq '(^|[[:space:]"'\''=/])\.env(\.[A-Za-z0-9_-]+)?([[:space:]"'\''*]|$)'; then
    block "staging a .env file — secrets must never be committed (rules.md §5)"
  fi
fi

# 4) Piping remote content straight into a shell.
if printf '%s' "$cmd" | grep -Eq '(curl|wget)[^|]*\|[[:space:]]*(sudo[[:space:]]+)?(ba)?sh([[:space:]]|$)'; then
  block "piping remote content into a shell (supply-chain risk, docs/security.md)"
fi
fi   # ---- end of the fallback

# 5) A FOREGROUND wait loop — `until <cond>; do sleep 20; done`, `timeout 500 bash -c "while …;
#    sleep 30; done"`. Field (one team, 7 days): 14 such loops held their sessions ~66 min, waiting
#    for jobs the same agent had started (a background `make test`, a citation check) — the harness
#    already WAKES the agent when a background job ends. The fix is to start the JOB in the
#    background and stop, not to poll it. Scope (decided in bash_input.py, which documents it): an
#    until/while loop in COMMAND position whose OWN body sleeps >= 5 s, incl. one handed to a shell
#    (`bash -c '…'`, `bash <<EOF`). Allowed: a heredoc that is DATA (a false positive once blocked
#    this hook's own test edit), quoted text, a loop ended by `&`, a 1-4 s poll, a sleep outside
#    the loop, and every run_in_background call.
if [ "$waitloop" = "1" ]; then
  block "a foreground wait loop (until/while … sleep). Start the JOB itself with run_in_background: true
  and end your turn — its completion notification wakes you; do NOT re-run it in the foreground.
  To wait on something you did not start, use the Monitor tool (or a background loop)."
fi

exit 0

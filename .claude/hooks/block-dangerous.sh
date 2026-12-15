#!/usr/bin/env bash
# PreToolUse(Bash) hook — blocks a few catastrophic / secret-leaking commands (rules.md §5,§6),
# plus one measured WASTE pattern: a foreground wait loop (rule 5).
# Contract: read the tool call as JSON on stdin; exit 2 = BLOCK the command, exit 0 = allow.
# Deliberately conservative (few, high-signal patterns) so it doesn't nag on normal work. Tune freely.

# Fail-open trade-off (documented): if python3 is missing or stdin isn't JSON, we allow with a stderr
# note rather than blocking every Bash call — this hook is belt-and-suspenders on top of rules.md, and
# a broken guard must not brick the session. The gitleaks pre-commit hook + CI are the backstops.
# First line = 1 when the call is a FOREGROUND wait loop (rule 5, decided here: heredoc bodies need
# a real parser, not grep), the rest = the command.
parsed="$(python3 -c 'import sys, json, re
t = json.load(sys.stdin).get("tool_input", {})
c = t.get("command", "") or ""
# heredoc BODIES are data written somewhere (a script, a test table), not commands run now
body = re.sub(r"<<-?[ \t]*([\x27\"]?)([A-Za-z_]\w*)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?=\n|$)", "<<DATA", c, flags=re.S)
flat = body.replace("\n", ";")
loop = re.search(r"(^|[;&|({]|-c[ \t]+[\x27\"])[ \t]*(until|while)[ \t].*?;[ \t]*do([ \t;]|$)", flat)
nap = re.search(r"sleep[ \t]+(([5-9]|[1-9][0-9]+)(\.[0-9]+)?s?(?![0-9.])|[0-9.]+[mhd])", flat)
print("1" if loop and nap and not t.get("run_in_background") else "0"); print(c)' 2>/dev/null)" \
  || echo "block-dangerous.sh: could not parse hook input — allowing (check python3)" >&2
waitloop="${parsed%%$'\n'*}"
cmd="${parsed#*$'\n'}"
[ "$cmd" = "$parsed" ] && cmd=""
[ -z "$cmd" ] && exit 0

block() {
  # telemetry (best-effort): BLOCK events land in the ritual-log too
  # Telemetry only from a REAL invocation: Claude Code exports CLAUDE_PROJECT_DIR to every hook,
  # an ad-hoc probe does not. Defaulting to "." let probe runs pollute the live log (2026-08-19).
  # The BLOCK itself never depends on this — the guard is below, unconditional.
  [ -n "${CLAUDE_PROJECT_DIR:-}" ] && \
    echo "$(date '+%F %T') block-dangerous BLOCK: $1" >> "${CLAUDE_PROJECT_DIR}/.claude/ritual-log" 2>/dev/null || true
  echo "BLOCKED by .claude/hooks/block-dangerous.sh: $1" >&2; exit 2
}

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

# 5) A FOREGROUND wait loop — `until <cond>; do sleep 20; done`, `timeout 500 bash -c "while …;
#    sleep 30; done"`. Field (one team, 7 days): 14 such loops held their sessions ~66 min, waiting
#    for jobs the same agent had started (a background `make test`, a citation check) — the harness
#    already WAKES the agent when a background job ends. The fix is to start the JOB in the
#    background and stop, not to poll it. Scope: a `until`/`while` loop whose body sleeps >= 5 s
#    (or m/h/d), in a call NOT run in the background; the keyword must sit in COMMAND position
#    (`grep until notes` is not a loop), one-line or multi-line spelling. Heredoc BODIES are not
#    scanned: writing a file that holds such a loop is data (a false positive blocked this very
#    hook's own test edit). Decided in the python parse above. A short poll (a server's 1-2 s
#    boot) and every background call stay allowed.
if [ "$waitloop" = "1" ]; then
  block "a foreground wait loop (until/while … sleep). Start the JOB itself with run_in_background: true
  and end your turn — its completion notification wakes you; do NOT re-run it in the foreground.
  To wait on something you did not start, use the Monitor tool (or a background loop)."
fi

exit 0

#!/usr/bin/env bash
# PreToolUse(Bash) + PostToolUse(Bash) hook — pushes go out in ONE batch per boundary (rules.md §6.15).
#
# WHY. The rule was written, repeated in LESSONS and still the most-broken one on a field team: six
# recorded violations by one session, four pushes in one morning. Each time the agent had a reason
# ("the block is still open", "the owner said not to ask"). A reason is cheap; a counter is not.
#
# WHAT. PostToolUse logs every SUCCESSFUL push to .claude/ritual-log. PreToolUse HOLDS a push when this
# session already pushed since its last boundary: the call is refused ONCE with the reason, and the same
# push run again passes. So it warns the AGENT before the push, never prompts the human, and cannot
# deadlock a push the human really asked for. The next push after that one is held again.
#
# BOUNDARY = a manual compact, /keel-compact or /keel-phase-review by the same session's @agent (or, with
# no agent, by any untagged session: a stated miss). A new session has no earlier push, so it starts free.
# An AUTO-compact is not a boundary: nobody chose it.
#
# TUNE. `.claude/keel-caps`: PUSHES=<n> allows n pushes per boundary (default 1); PUSHES=0 turns this off,
# e.g. for a developer whose topic branch needs a push for every CI run.
#
# NOT counted: --dry-run, a push that failed or was "Everything up-to-date", a push of another repo
# (`git -C /elsewhere`), and the words "git push" inside quotes or a heredoc that is data.
# Fails OPEN throughout: no python3, no log, odd payload → the push is allowed.
set -u
DIR="${CLAUDE_PROJECT_DIR:-}"
[ -n "$DIR" ] || exit 0
payload="$(cat 2>/dev/null || true)"
case "$payload" in *push*) ;; *) exit 0 ;; esac   # nearly every Bash call ends here, without python

msg="$(KEEL_PAYLOAD="$payload" python3 - "$DIR" "$(dirname "$0")" <<'PY' 2>/dev/null
import json, os, re, sys, time

root, hooks = sys.argv[1], sys.argv[2]
d = json.loads(os.environ["KEEL_PAYLOAD"])
cmd = (d.get("tool_input") or {}).get("command") or ""
sid = str(d.get("session_id") or "")
if d.get("tool_name") != "Bash" or not sid:
    sys.exit(0)
sys.path.insert(0, hooks)
import bash_input

PUSH = re.compile(r"(?:^|[;&|({\n])[ \t]*(?:(?:sudo|time|command|env|[A-Za-z_]\w*=\S*)[ \t]+)*"
                  r"git((?:[ \t]+(?:-[cC][ \t]+\S+|--?[A-Za-z][\w=./-]*))*)[ \t]+push\b([^;&|\n]*)")


def pushes(command):
    for code in [command] + bash_input.shell_scripts(command):
        # Quoted text is data, but `git -C "/x y" push` must keep its shape: blank only the content.
        flat = bash_input._QUOTED.sub("Q", bash_input._strip_heredocs(code, []))
        for m in PUSH.finditer(flat):
            other = re.search(r"-C[ \t]+(/\S+)", m.group(1))
            if other and os.path.realpath(other.group(1)) != os.path.realpath(root):
                continue
            if not re.search(r"(?:^|[ \t])(?:--dry-run|-n)(?:[ \t]|$)", m.group(2)):
                return True
    return False


if not pushes(cmd):
    sys.exit(0)

allowed = 1
try:
    for line in open(os.path.join(root, ".claude", "keel-caps"), encoding="utf-8", errors="replace"):
        m = re.match(r"\s*PUSHES\s*=\s*(\d+)", line)
        if m:
            allowed = int(m.group(1))
except OSError:
    pass
if allowed == 0:
    sys.exit(0)

tag = ""
try:
    for line in open(os.path.join(root, ".claude", "agent-team-sessions"), encoding="utf-8", errors="replace"):
        f = line.split()
        if len(f) > 1 and f[0] == sid:
            tag = "@" + f[1]
            break
except OSError:
    pass
key = "push sid=" + re.sub(r"\W", "", sid)[:12]
log = os.path.join(root, ".claude", "ritual-log")


def record(what):
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("%s %s%s\n" % (time.strftime("%F %T"), tag + " " if tag else "", what))


if d.get("hook_event_name") == "PostToolUse":
    r = d.get("tool_response")
    out = " ".join(str(v) for v in r.values()) if isinstance(r, dict) else str(r or "")
    if not re.search(r"\[(?:remote )?rejected\]|error: failed to push|^fatal:|\nfatal:|Everything up-to-date", out):
        record(key)
    sys.exit(0)

done, held = 0, False
BOUNDARY = re.compile(r"(?:compact manual(?: STALE-DISK\b.*)?|(?:skill|command) keel-(?:compact|phase-review)"
                      r"|typed /keel-(?:compact|phase-review))$")
try:
    lines = open(log, encoding="utf-8", errors="replace").read().splitlines()
except OSError:
    lines = []
for line in lines:
    rest = line[20:]                                    # after "YYYY-MM-DD HH:MM:SS "
    who = rest.split(" ", 1)[0] if rest.startswith("@") else ""
    what = rest[len(who):].strip()
    if who == tag and BOUNDARY.match(what):
        done, held = 0, False
    elif what == key:
        done, held = done + 1, False
    elif what == key + " HELD":
        held = True
if done >= allowed and not held:
    record(key + " HELD")
    print("HOLD")
PY
)"
[ "$msg" = "HOLD" ] || exit 0
echo "HELD by .claude/hooks/push-batch.sh: this session already pushed since its last boundary. Pushes go out in ONE batch per boundary — /keel-compact, a phase end, or session end (rules.md §6.15). Keep committing locally and push at the next one. Being in the same work block is not a new boundary, and neither is 'the owner said not to ask'. ONLY if the human asked for THIS push now, or something is broken until it is out: run the same command again and it passes." >&2
exit 2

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
# NOT counted: --dry-run, a push that failed or was "Everything up-to-date", a push of another repo, a push
# over ssh, and the words "git push" inside quotes or a heredoc that is data (shell_read.py reads the
# command like a shell; `cd`, `-C` and the session's own directory are followed). Where the repo cannot be
# known from the text (`git -C "$X"`, --git-dir) the push is neither held nor counted.
# PreToolUse decides which repo it is and leaves a marker named after the call (`tool_use_id`, in
# <git-dir>/keel/push-try/); PostToolUse only looks for it, because its own `cwd` is the directory AFTER the command's `cd`.
# KNOWN LIMITS: with no writable git dir nothing is counted; pushes started in parallel can all pass; after a hold the next push passes even if it is a
# different one; the session's end is not visible here, so a last push then may need its second try.
# Fails OPEN throughout: no python3, no log, odd payload, over 2 s → the push is allowed.
set -u
DIR="${CLAUDE_PROJECT_DIR:-}"
[ -n "$DIR" ] || exit 0
payload="$(cat 2>/dev/null || true)"
case "$payload" in *push*) ;; *) exit 0 ;; esac   # nearly every Bash call ends here, without python

# The program goes in as an argument and the payload on stdin: an environment variable would drop any
# command over ~128 KB.
IFS= read -r -d '' prog <<'PY' || true
import hashlib, json, os, re, signal, subprocess, sys, time

root, hooks = sys.argv[1], sys.argv[2]
if hasattr(signal, "SIGALRM"):
    signal.alarm(2)                                     # default action: die silently = allow
d = json.load(sys.stdin)
cmd = (d.get("tool_input") or {}).get("command") or ""
sid = str(d.get("session_id") or "")
if d.get("tool_name") != "Bash" or not sid:
    sys.exit(0)
sys.path.insert(0, hooks)
import shell_read


def repo(path):
    """The repository a directory belongs to (a worktree counts as its main repo), or None."""
    p = subprocess.run(["git", "-C", path, "rev-parse", "--git-common-dir"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, universal_newlines=True)
    return os.path.realpath(os.path.join(path, p.stdout.strip())) if p.returncode == 0 else None


def is_ours(path):
    if path is None or not os.path.isdir(path):
        return False                                    # unknown or gone: not ours to judge
    ours = repo(root)
    return repo(path) == ours if ours else os.path.realpath(path) == os.path.realpath(root)


# PostToolUse gets the directory AFTER the command's own `cd`, so it cannot work out where the push ran.
# PreToolUse decides and leaves a marker named after the call; PostToolUse only looks for it.
post = d.get("hook_event_name") == "PostToolUse"
call = d.get("tool_use_id")
marks = os.path.join(repo(root) or os.path.join(root, ".claude"), "keel", "push-try")
mark = os.path.join(marks, hashlib.sha256(str(call).encode("utf-8", "replace")).hexdigest()[:32]) if call else ""
if post and mark:
    if not os.path.isfile(mark):
        sys.exit(0)
    os.unlink(mark)
elif not any(is_ours(p) for p in shell_read.push_dirs(cmd, d.get("cwd") or root)):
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


if post:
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
elif mark:
    os.makedirs(marks, exist_ok=True)
    open(mark, "w").close()
    for old in os.listdir(marks):                       # a push refused at the prompt never reaches Post
        path = os.path.join(marks, old)
        if re.match(r"[0-9a-f]{32}$", old) and time.time() - os.path.getmtime(path) > 86400:
            os.unlink(path)
PY
msg="$(printf '%s' "$payload" | python3 -c "$prog" "$DIR" "$(dirname "$0")" 2>/dev/null)"
[ "$msg" = "HOLD" ] || exit 0
echo "HELD by .claude/hooks/push-batch.sh: this session already pushed since its last boundary. NOTHING in this command ran (a \`git commit\` chained to the push did not either). Pushes go out in ONE batch per boundary — /keel-compact, a phase end, or session end (rules.md §6.15). Keep committing locally and push at the next one. Being in the same work block is not a new boundary, and neither is 'the owner said not to ask'. ONLY if the human asked for THIS push now, or something is broken until it is out: run it again and it passes (also right at the end of a session)." >&2
exit 2

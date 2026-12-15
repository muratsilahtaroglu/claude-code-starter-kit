#!/usr/bin/env python3
"""What changed in the working tree SINCE THIS SESSION STARTED — and was the role's surface touched?

Used by handover-reminder.sh (Stop) and compact-gate.sh (PreCompact, manual). Both used to ask
"is the tree dirty and HANDOVER untouched?" — on a team repo the tree is NEVER clean (field: 524
and 1074 entries that sit there for weeks), so the nudge fired on every turn (686 times in one
project's log, 60-190 a day) and the gate blocked sessions that had changed nothing. The question
that matters is per SESSION: did THIS session change anything, and did it write it down?

  baseline <dir> <session_id>          record HEAD + a size:mtime stamp of every `git status -uall`
                                       entry, once per session id (never overwritten: a compact or
                                       resume keeps the original start point)
  check <dir> <session_id> <surface> [agent]
                                       print ONE word:
                                         quiet   nothing changed since the baseline, or the surface
                                                 changed along with it
                                         stale   something changed, the surface did not
                                         nobase  no baseline for this session (it started before
                                                 the hook existed, or no session id) -> callers
                                                 fall back to the old dirty-tree test

What never counts as this session's work: another TEAM agent's folder `reports/team/<other>/**` (a
name from `.claude/agent-team-sessions` or a `team-<name>.md` charter — sessions share the main tree;
the orchestrator's real signal for those is the reground hook's "worker boards changed since TASKS.md
moved"), and — when the surface is HANDOVER — `scratch/**` (lane evidence, never a HANDOVER reason).

"Surface touched" = its CONTENT differs from the baseline's (a sha256 taken at session start for
HANDOVER.md and every `reports/team/*/board.md`). Not "dirty", not "in a commit": a HANDOVER committed
5 min before a manual compact read "untouched" to the dirty-tree test (field), and a commit range
cannot say WHOSE commit it was (an orchestrator committing a worker's OLD board made the worker's
new work look written down — review finding).

Paths are PROJECT-relative: a project in a subdirectory of its git repo (monorepo, adopt mode) is
read with git's prefix stripped and files stat'ed from the repo top. Stamps are size:mtime:ctime —
ctime cannot be restored by `touch -r`/`cp -p`, so a same-size edit is still seen.

The store lives under the git dir (`<git-dir>/keel/session-tree/`), so it never dirties the tree
and each worktree has its own. Commits count as work only when MADE in this worktree
during the session (HEAD reflog entries `commit*` added since the baseline) — a pull, merge, checkout
or reset moves HEAD without being this session's work. Falls back to `nobase` when: no baseline (or
an older-schema one) · HEAD moved with no new reflog entry (reflog off/expired) · more than MAX_ENTRIES status entries (a huge untracked tree would cost
seconds per turn — measured 1.1 s at 100k files).
Known limits — sessions sharing ONE worktree share its writes, BOTH ways: another session's edits
read as "changed" here (noise), and another session updating HANDOVER reads as "touched" here (a
false quiet); a `git pull` that changes HANDOVER also reads as touched (the old rule had the same
hole, for 30 min). Edits inside a submodule whose entry was already dirty are not seen.
Stdlib only; any failure prints `nobase` (the caller's old behaviour), never a traceback.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

# What the HOOKS themselves write never counts as "this session's work": telemetry, the regenerable
# stats report, pre-compact snapshots, and the session->agent map the reground hook re-stamps on
# every start (found by the first test run: it alone made an idle session look busy).
IGNORED = re.compile(r"^(\.claude/(ritual-log|snapshots/|agent-team-sessions|compact-force)"
                     r"|reports/ritual-stats\.md)")
KEEP_DAYS = 30
MAX_ENTRIES = int(os.environ.get("KEEL_SESSION_TREE_MAX", "20000"))
SURFACES = re.compile(r"^(HANDOVER\.md|reports/team/[^/]+/board\.md)$")
SAFE_SID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _git(root, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")  # read-only: never rewrite the index
    return subprocess.run(["git", "-C", root, *args], capture_output=True, env=env,
                          timeout=20).stdout


def _store(root):
    gd = _git(root, "rev-parse", "--absolute-git-dir").decode().strip()
    return os.path.join(gd, "keel", "session-tree") if gd else None


class _TooMany(Exception):
    pass


def _where(root):
    # rstrip("\n"), never strip(): a directory may start or end with a space (review finding).
    top = _git(root, "rev-parse", "--show-toplevel").decode().rstrip("\n")
    pre = _git(root, "rev-parse", "--show-prefix").decode().rstrip("\n")
    return top, pre


def _sha(fp):
    try:
        with open(fp, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return "absent"


def _entries(root):
    """Every project path `git status -uall` reports, stamped size:mtime:ctime (or 'gone')."""
    top, pre = _where(root)
    raw = _git(root, "-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "-uall", "--", ".")
    out, parts, i = {}, raw.split(b"\0"), 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if len(rec) < 4:
            continue
        xy, path = rec[:2], rec[3:].decode("utf-8", "surrogateescape")
        if xy[:1] in (b"R", b"C"):  # rename/copy: the next field is the source path
            i += 1
        if not path.startswith(pre):
            continue
        rel = path[len(pre):]
        if IGNORED.match(rel):
            continue
        if len(out) >= MAX_ENTRIES:
            raise _TooMany()
        try:
            st = os.lstat(os.path.join(top, path))
            out[rel] = "%d:%d:%d" % (st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        except OSError:
            out[rel] = "gone"
    return out


def _surfaces(root):
    """sha256 of every file that can be a role's surface (role is resolved later, at check time)."""
    out = {"HANDOVER.md": _sha(os.path.join(root, "HANDOVER.md"))}
    team = os.path.join(root, "reports", "team")
    for d in (os.listdir(team) if os.path.isdir(team) else []):
        rel = "reports/team/%s/board.md" % d
        if os.path.isfile(os.path.join(root, rel)):
            out[rel] = _sha(os.path.join(root, rel))
    return out


def _head(root):
    return _git(root, "rev-parse", "--verify", "-q", "HEAD").decode().strip()


def _path(root, sid):
    st = _store(root)
    if not st or not SAFE_SID.match(sid or ""):
        return None
    return os.path.join(st, hashlib.sha256(sid.encode()).hexdigest()[:24] + ".json")


def baseline(root, sid):
    p = _path(root, sid)
    if not p or os.path.exists(p):
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".%d.tmp" % os.getpid()
    try:
        rec = {"head": _head(root), "reflog_n": len(_reflog(root)), "at": time.time(),
               "entries": _entries(root),
               "surfaces": _surfaces(root)}
    except _TooMany:
        rec = {"too_many": True, "at": time.time()}
    with open(tmp, "w") as fh:
        json.dump(rec, fh)
    os.replace(tmp, p)
    cut = time.time() - KEEP_DAYS * 86400
    for f in os.listdir(os.path.dirname(p)):
        fp = os.path.join(os.path.dirname(p), f)
        try:
            if os.path.getmtime(fp) < cut:
                os.remove(fp)
        except OSError:
            pass


def _load(root, sid):
    p = _path(root, sid)
    if not p or not os.path.exists(p):
        return None
    with open(p) as fh:
        base = json.load(fh)
    # A baseline from an older schema cannot judge a surface or a commit -> nobase.
    return None if base.get("too_many") or "reflog_n" not in base else base


def changed(root, sid, base=None):
    """Project paths changed since this session's baseline, or None when it cannot be judged."""
    base = base or _load(root, sid)
    if base is None:
        return None
    try:
        now = _entries(root)
    except _TooMany:
        return None
    was = base.get("entries", {})
    out = {k for k in set(now) | set(was) if now.get(k) != was.get(k)}
    head = _head(root)
    if head != base.get("head", ""):
        mine = _own_commits(root, base.get("reflog_n", 0))
        if mine is None:
            return None
        out |= mine
    return {k for k in out if not IGNORED.match(k)}


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _reflog(root):
    return _git(root, "reflog", "--format=%H%x09%gs", "HEAD").decode(
        "utf-8", "replace").splitlines()


def _own_commits(root, base_n):
    """Paths in commits MADE in this worktree since the baseline — from the HEAD reflog, so a `git pull`,
    a merge, a checkout or a reset moves HEAD without counting as work (review finding: a session
    that only pulled teammates' commits was blocked). Edited AND committed inside the session is
    clean at both ends, so only these commits show it. None = cannot tell (no reflog entry at all)."""
    log = _reflog(root)
    new = len(log) - base_n                     # newest first: the first `new` lines are this session's
    if new <= 0:                                # HEAD moved yet no new entry (reflog off/expired)
        return None
    out = set()
    for ln in log[:new]:
        sha, _, subj = ln.partition("\t")
        if not subj.startswith("commit"):          # commit / (amend) / (merge) / (initial)
            continue
        parent = _git(root, "rev-parse", "-q", "--verify", sha + "^1").decode().strip() or EMPTY_TREE
        names = _git(root, "-c", "core.quotepath=off", "diff", "--name-only", "-z", "--relative",
                     parent, sha)
        out |= {n.decode("utf-8", "surrogateescape") for n in names.split(b"\0") if n}
    return out


TEAM_DIR = re.compile(r"^reports/team/([^/]+)/")


def _team_names(root):
    names = set()
    try:
        with open(os.path.join(root, ".claude", "agent-team-sessions")) as fh:
            names |= {ln.split()[1] for ln in fh if len(ln.split()) > 1}
    except OSError:
        pass
    agents = os.path.join(root, ".claude", "agents")
    for f in (os.listdir(agents) if os.path.isdir(agents) else []):
        if f.startswith("team-") and f.endswith(".md"):
            names.add(f[5:-3])
    return names


def _not_mine(path, agent, surface, team):
    m = TEAM_DIR.match(path)
    # memory.md in a worker's folder is the ORCHESTRATOR's to write (rules §10.42), so it stays work.
    if m and m.group(1) != agent and m.group(1) in team and not path.endswith("/memory.md"):
        return True
    return surface == "HANDOVER.md" and path.startswith("scratch/")


def check(root, sid, surface, agent=""):
    base = _load(root, sid)
    ch = changed(root, sid, base)
    if ch is None:
        return "nobase"
    team = _team_names(root)
    work = {k for k in ch if k != surface and not _not_mine(k, agent, surface, team)}
    if not work:
        return "quiet"
    was = base.get("surfaces", {}).get(surface, "absent")
    if _sha(os.path.join(root, surface)) != was:
        return "quiet"
    return "stale"


def main(argv):
    try:
        if len(argv) >= 3 and argv[0] == "baseline":
            baseline(argv[1], argv[2])
            return 0
        if len(argv) >= 4 and argv[0] == "check":
            print(check(argv[1], argv[2], argv[3], argv[4] if len(argv) > 4 else ""))
            return 0
    except Exception:
        pass
    if argv and argv[0] == "check":
        print("nobase")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

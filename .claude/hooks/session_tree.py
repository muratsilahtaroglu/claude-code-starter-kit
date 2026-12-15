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

What never counts as this session's work: another agent's folder `reports/team/<other>/**` (sessions
share the main tree; the orchestrator's real signal for those is the reground hook's "worker boards
changed since TASKS.md moved"), and — when the surface is HANDOVER — `scratch/**` (lane evidence, never
a HANDOVER reason). A surface COMMITTED since the baseline counts as touched (field: HANDOVER
committed 5 min before a manual compact was reported "untouched" by a dirty-tree test).

The store lives under the git dir (`<git-dir>/keel/session-tree/`), so it never dirties the tree
and each worktree has its own. Known limit: sessions sharing ONE worktree see each other's writes
as "changed since my start" — far less noise than the whole dirty tree, but not zero.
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
SAFE_SID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _git(root, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")  # read-only: never rewrite the index
    return subprocess.run(["git", "-C", root, *args], capture_output=True, env=env,
                          timeout=20).stdout


def _store(root):
    gd = _git(root, "rev-parse", "--absolute-git-dir").decode().strip()
    return os.path.join(gd, "keel", "session-tree") if gd else None


def _entries(root):
    """Every path `git status -uall` reports, stamped size:mtime (or 'gone')."""
    raw = _git(root, "-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "-uall")
    out, parts, i = {}, raw.split(b"\0"), 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if len(rec) < 4:
            continue
        xy, path = rec[:2], rec[3:].decode("utf-8", "surrogateescape")
        if xy[:1] in (b"R", b"C"):  # rename/copy: the next field is the source path
            i += 1
        if IGNORED.match(path):
            continue
        try:
            st = os.lstat(os.path.join(root, path))
            out[path] = "%d:%d" % (st.st_size, st.st_mtime_ns)
        except OSError:
            out[path] = "gone"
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
    with open(tmp, "w") as fh:
        json.dump({"head": _head(root), "at": time.time(), "entries": _entries(root)}, fh)
    os.replace(tmp, p)
    cut = time.time() - KEEP_DAYS * 86400
    for f in os.listdir(os.path.dirname(p)):
        fp = os.path.join(os.path.dirname(p), f)
        try:
            if os.path.getmtime(fp) < cut:
                os.remove(fp)
        except OSError:
            pass


def changed(root, sid):
    """Paths changed since this session's baseline, or None when there is none."""
    p = _path(root, sid)
    if not p or not os.path.exists(p):
        return None
    with open(p) as fh:
        base = json.load(fh)
    now, was = _entries(root), base.get("entries", {})
    out = {k for k in set(now) | set(was) if now.get(k) != was.get(k)}
    head = _head(root)
    if base.get("head") and head and head != base["head"]:
        # Edited AND committed inside the session: clean at both ends, so only the diff shows it.
        names = _git(root, "-c", "core.quotepath=off", "diff", "--name-only", "-z",
                     base["head"], head)
        out |= {n.decode("utf-8", "surrogateescape") for n in names.split(b"\0") if n}
    return {k for k in out if not IGNORED.match(k)}


TEAM_DIR = re.compile(r"^reports/team/([^/]+)/")


def _not_mine(path, agent, surface):
    m = TEAM_DIR.match(path)
    if m and m.group(1) != agent:
        return True
    return surface == "HANDOVER.md" and path.startswith("scratch/")


def check(root, sid, surface, agent=""):
    ch = changed(root, sid)
    if ch is None:
        return "nobase"
    ch = {k for k in ch if k == surface or not _not_mine(k, agent, surface)}
    if not ch or surface in ch:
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

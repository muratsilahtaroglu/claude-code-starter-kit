#!/usr/bin/env python3
"""What did THIS session change — and was the role's surface updated?

Used by handover-reminder.sh (Stop), compact-gate.sh (PreCompact, manual) and pre-compact-snapshot.sh
(STALE-DISK). They used to ask "is the tree dirty and HANDOVER not?" — a team tree is NEVER clean
(field: 524 and 1074 entries sitting for weeks), so the nudge fired on every turn (686 times in one
log, 60-190 a day), the gate blocked sessions that had changed nothing, and workers were told to run
rituals rules §10.42 forbids them.

  baseline <dir> <sid> [transcript]          once per session id, never overwritten (a compact or
                                             resume keeps the original start)
  check <dir> <sid> <surface> [agent] [transcript]
                                             prints ONE word:
                                               quiet   no work by this session, or its surface changed
                                               stale   work, and the surface did not change
                                               nobase  cannot judge -> callers use the old dirty-tree test

WORK = (a) project paths whose `git status -uall` stamp (size:mtime:ctime) differs from the baseline
— uncommitted writes, whoever's tool made them — plus (b) what THIS session's own transcript records:
files it wrote with Edit/Write/MultiEdit/NotebookEdit, and Bash calls that write git history here
(`git commit|revert|cherry-pick|am|rebase`). (b) is the authorship record: three review rounds tried
to infer "whose commit?" from git (commit range, then HEAD reflog) and each closed one hole and opened
another — a pull read as work, an expired reflog entry hid a commit, a branch round-trip, a revert
(rules §10.39: 3rd FAIL of a class reopens the approach). The transcript — and its subagents'
`<stem>/subagents/*.jsonl` — is read INCREMENTALLY from per-file byte offsets (a transcript reaches
tens of MB; at most READ_CAP per file per check). A fresh session's transcript does not exist yet
at SessionStart, so a missing file starts at offset 0. No transcript
(old CLI, unreadable file) -> any HEAD move counts as work: conservative, a pull then nudges.

Not counted: another TEAM agent's `reports/team/<other>/**` except its `memory.md` (the
orchestrator's to write); `scratch/**` when the surface is HANDOVER; what the hooks write.
SURFACE updated = its CONTENT differs from the sha256 taken at baseline (HANDOVER.md and every
`reports/team/*/board.md`): not "dirty", not "in a commit" — neither says whose change it was.

Paths are PROJECT-relative (a project in a repo subdirectory works). Store: `<git-dir>/keel/
session-tree/` — never dirties the tree, one per worktree. nobase when: no baseline or an older-schema
one · more than MAX_ENTRIES status entries (a huge untracked tree cost 1.1 s per turn).
Known limits: a commit made through a script, `make` or a git alias is invisible to the call
regex (Edit/Write paths and uncommitted writes are still seen); a `git commit` that failed still counts (annoying, never unsafe); sessions sharing ONE worktree see each
other's uncommitted writes as work, and another session's HANDOVER edit as this one's update; a pull
that changes HANDOVER reads as an update. Stdlib only; any failure prints `nobase`, never a traceback.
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
SAFE_SID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
WRITE_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
               "NotebookEdit": "notebook_path"}
# A Bash call that writes git HISTORY in a repo: global options (-C <dir>, -c k=v, --no-pager…) may sit
# between `git` and the verb. pull/merge/checkout/reset/stash are NOT work — they move HEAD to
# someone else's content.
_VAL = r"""(?:[^\s"']|"[^"]*"|'[^']*')+"""   # a shell word: quotes may sit inside (k="A B")
HISTORY = re.compile(r"""(?:^|[;&|(`\s"'/])git((?:\s+(?:-[Cc]\s+%s|--(?:git-dir|work-tree|namespace)\s+%s"""
                     r"""|--[\w-]+(?:=%s)?))*)\s+(commit|revert|cherry-pick|am|rebase)\b""" % (_VAL, _VAL, _VAL))
DASH_C = re.compile(r"""-C\s+(?:"([^"]*)"|'([^']*)'|(\S+))""")
READ_CAP = 64 << 20                    # bytes per file per check; the rest waits for the next check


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




def _inside(path, root):
    try:
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
    except ValueError:                       # another drive (Windows)
        return None
    return None if rel == ".." or rel.startswith(".." + os.sep) else rel.replace(os.sep, "/")


def _size(fp):
    try:
        return os.path.getsize(fp)
    except OSError:
        return None


def _elsewhere(cmd, m, cwd, root):
    """True only when the call PROVABLY targets another repo: an absolute `-C` outside the project
    and no `cd` in the command. Anything else counts — a false positive only nudges (review: the
    recorded cwd moves, and `cd <proj> && git commit` from elsewhere is this project's work)."""
    t = DASH_C.search(m.group(1) or "")
    if not t or re.search(r"(?:^|[;&|(\s])cd\s", cmd):
        return False
    where = next(g for g in t.groups() if g is not None)
    if not os.path.isabs(where):
        return False
    return _inside(where, root) is None and _inside(root, where) is None


def _scan(root, transcript, offset):
    """New tool calls after `offset`: (written project paths, wrote history?, new offset)."""
    paths, history = set(), False
    with open(transcript, "rb") as fh:
        fh.seek(offset)
        data = fh.read(READ_CAP)
    end = data.rfind(b"\n") + 1               # only complete lines; a half-written one waits
    for raw in data[:end].splitlines():
        if b'"tool_use"' not in raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        cwd = rec.get("cwd") or root
        content = (rec.get("message") or {}).get("content")
        for blk in content if isinstance(content, list) else ():
            if not isinstance(blk, dict) or blk.get("type") != "tool_use":
                continue
            inp = blk.get("input") or {}
            name = blk.get("name")
            if name in WRITE_TOOLS and isinstance(inp.get(WRITE_TOOLS[name]), str):
                rel = _inside(os.path.join(cwd, inp[WRITE_TOOLS[name]]), root)
                if rel is not None:
                    paths.add(rel)
            elif name == "Bash" and isinstance(inp.get("command"), str):
                cmd = inp["command"]
                if any(not _elsewhere(cmd, m, cwd, root) for m in HISTORY.finditer(cmd)):
                    history = True
    return paths, history, offset + end


def _files(transcript):
    """The session's transcript plus its subagents' (`<dir>/<stem>/subagents/*.jsonl`): a subagent
    that edits and commits leaves only an `Agent` call in the main file (review finding)."""
    out = [transcript]
    sub = os.path.join(os.path.splitext(transcript)[0], "subagents")
    if os.path.isdir(sub):
        out += sorted(os.path.join(sub, f) for f in os.listdir(sub) if f.endswith(".jsonl"))
    return out


def baseline(root, sid, transcript=""):
    p = _path(root, sid)
    if not p or os.path.exists(p):
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    try:
        # A fresh session's transcript does not EXIST yet at SessionStart (it is created lazily —
        # verified on a live CLI): a missing file starts at 0, since everything it will ever hold
        # is this session's. An existing one (resume) starts at its current end.
        offsets = {f: (_size(f) or 0) for f in _files(transcript)} if transcript else None
        rec = {"schema": 4, "head": _head(root), "at": time.time(), "entries": _entries(root),
               "surfaces": _surfaces(root), "transcript": transcript or "",
               "offsets": offsets, "paths": [], "history": False}
    except _TooMany:
        rec = {"schema": 4, "too_many": True, "at": time.time()}
    _save(p, rec)
    cut = time.time() - KEEP_DAYS * 86400
    for f in os.listdir(os.path.dirname(p)):
        fp = os.path.join(os.path.dirname(p), f)
        try:
            if os.path.getmtime(fp) < cut:
                os.remove(fp)
        except OSError:
            pass


def _save(p, rec):
    tmp = p + ".%d.tmp" % os.getpid()
    with open(tmp, "w") as fh:
        json.dump(rec, fh)
    os.replace(tmp, p)


def _work(root, sid, transcript):
    """This session's work as project paths (+ "<history>" for a commit-like call), or None."""
    p = _path(root, sid)
    if not p or not os.path.exists(p):
        return None
    with open(p) as fh:
        base = json.load(fh)
    if base.get("schema") != 4 or base.get("too_many"):
        return None
    try:
        now = _entries(root)
    except _TooMany:
        return None
    was = base.get("entries", {})
    out = {k for k in set(now) | set(was) if now.get(k) != was.get(k)}
    tr = transcript or base.get("transcript") or ""
    offsets = base.get("offsets")
    if tr and offsets is not None:
        if tr != base.get("transcript"):
            offsets = {}                    # a different file for the same session: read it whole
        new, history, moved = set(), False, False
        for f in _files(tr):
            size, off = _size(f), offsets.get(f, 0)
            if size is None:
                continue
            if size < off:
                off = 0                     # truncated or replaced: rescan, never skip
            if size > off:
                got, hist, end = _scan(root, f, off)
                new |= got
                history = history or hist
                if end != off:
                    offsets[f], moved = end, True
        if moved or new or history:
            base["paths"] = sorted(set(base.get("paths", [])) | new)
            base["history"] = base.get("history", False) or history
            base["offsets"], base["transcript"] = offsets, tr
            _save(p, base)
    elif _head(root) != base.get("head", ""):
        out.add("<history>")              # no transcript at all: any HEAD move is (maybe) work
    out |= set(base.get("paths", []))     # what earlier checks found is kept, whatever happens now
    if base.get("history"):
        out.add("<history>")
    return {k for k in out if not IGNORED.match(k)}


def check(root, sid, surface, agent="", transcript=""):
    p = _path(root, sid)
    base = None
    if p and os.path.exists(p):
        with open(p) as fh:
            base = json.load(fh)
    ch = _work(root, sid, transcript)
    if ch is None:
        return "nobase"
    team = _team_names(root)
    work = {k for k in ch if k != surface and not _not_mine(k, agent, surface, team)}
    if not work:
        return "quiet"
    if _sha(os.path.join(root, surface)) != base.get("surfaces", {}).get(surface, "absent"):
        return "quiet"
    return "stale"


def main(argv):
    try:
        if len(argv) >= 3 and argv[0] == "baseline":
            baseline(argv[1], argv[2], argv[3] if len(argv) > 3 else "")
            return 0
        if len(argv) >= 4 and argv[0] == "check":
            print(check(argv[1], argv[2], argv[3], argv[4] if len(argv) > 4 else "",
                        argv[5] if len(argv) > 5 else ""))
            return 0
    except Exception:
        pass
    if argv and argv[0] == "check":
        print("nobase")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

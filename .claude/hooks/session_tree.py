#!/usr/bin/env python3
"""What did THIS session change — and was the role's surface updated?

Used by handover-reminder.sh (Stop), compact-gate.sh (PreCompact, manual) and pre-compact-snapshot.sh
(STALE-DISK). They used to ask "is the tree dirty and HANDOVER not?" — a team tree is NEVER clean
(field: 524 and 1074 entries sitting for weeks), so the nudge fired on every turn (686 times in one
log, 60-190 a day), the gate blocked sessions that had changed nothing, and workers were told to run
rituals rules §10.42 forbids them.

  baseline <dir> <sid> [transcript]          once per session id; a compact or resume never
                                             re-creates it (only a surface CHECKPOINT moves it)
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
(old CLI, unreadable file) -> any HEAD move counts as work: conservative, a pull then nudges (after
a checkpoint: only the paths it committed that were not dirty at the checkpoint).

Not counted: another TEAM agent's `reports/team/<other>/**` except its `memory.md` (the
orchestrator's to write); `scratch/**` when the surface is HANDOVER; what the hooks write.
SURFACE updated = its CONTENT differs from the sha256 taken at baseline (HANDOVER.md, HANDOVER.local.md, every
`reports/team/*/board.md`): not "dirty", not "in a commit" — neither says whose change it was.
A surface update is a CHECKPOINT: the check that sees it re-stamps the surface, the tree and HEAD and
clears the recorded work, so work AFTER it nudges again until the next update (one update used to
silence a days-long team session for good). After a checkpoint: with a transcript, ONLY the session's
own record counts (the tree diff carries every other lane's writes in a shared worktree); without
one, a path that left the status list was committed, not written; and a commit counts only for paths
that were not already dirty AT the checkpoint — committing the handover just written is not new work.
For 4 h after a HANDOVER checkpoint, changes to RECORD files only (reports/**.md, TASKS, PLAN, LESSONS)
are not work either: they are on disk and say why themselves. Field: an orchestrator updated HANDOVER,
filed one worker report 90 s later, and its /compact was blocked for that commit. Past 4 h they count
again, so a session that only files reports for days is still asked for a handover.
Checks are serialised per session with flock (the PreCompact hooks run in parallel).

Paths are PROJECT-relative (a project in a repo subdirectory works). Store: `<git-dir>/keel/
session-tree/` — never dirties the tree, one per worktree. nobase when: no baseline or an older-schema
one · more than MAX_ENTRIES status entries (a huge untracked tree cost 1.1 s per turn).
Known limits: a commit made through a script, `make` or a git alias is invisible to the call
regex (Edit/Write paths and uncommitted writes are still seen); work done in the SAME turn after the
surface update is folded into that checkpoint; after a checkpoint (with a transcript), a file
written by ANY tool other than Edit/Write/MultiEdit/NotebookEdit — Bash, sed -i, a formatter, make,
an MCP file tool — counts only once committed, and a path dirty at the checkpoint re-written that way
and committed is not seen at all; an orchestrator committing a lane's new CODE after its checkpoint
is nudged for it, and without a transcript a path written then reverted keeps nudging until the
next update (both err toward a nudge); `git -C $(…) commit` with an
unquoted substitution and options longer than the 400-char window are missed; a transcript rewritten
IN PLACE (same inode) resumes at the old offset — transcripts are append-only as observed; a `git commit` that failed still counts (annoying, never unsafe); sessions sharing ONE worktree see each
other's uncommitted writes as work until the first checkpoint (always, without a transcript), and
another session's HANDOVER edit as this one's update; a pull
that changes HANDOVER reads as an update. Stdlib only; any failure prints `nobase`, never a traceback.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

# What the HOOKS themselves write never counts as "this session's work": telemetry, the regenerable
# stats report, pre-compact snapshots, and the session->agent map the reground hook re-stamps on
# every start (found by the first test run: it alone made an idle session look busy).
IGNORED = re.compile(r"^(\.claude/(ritual-log|snapshots/|agent-team-sessions|compact-force)"
                     r"|reports/ritual-stats\.md)")
KEEP_DAYS = 30
# Files that ARE the written record. For RECORD_GRACE after a HANDOVER checkpoint they are not work that
# still has to be written down (see the docstring).
RECORD = re.compile(r"^(?:reports/.*\.md|(?:TASKS|PLAN|LESSONS)\.md)$")
RECORD_GRACE = 4 * 3600
# The orchestrator's / a solo session's surface. The local one is git-ignored and, where it exists, replaces
# the first (a repo whose HANDOVER.md is a shipped template — docs/memory-files.md); the callers pick.
HANDOVERS = ("HANDOVER.md", "HANDOVER.local.md")
MAX_ENTRIES = int(os.environ.get("KEEL_SESSION_TREE_MAX", "20000"))
SAFE_SID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
WRITE_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
               "NotebookEdit": "notebook_path"}
# A Bash call that writes git HISTORY in a repo: global options (-C <dir>, -c k=v, --no-pager…) may sit
# between `git` and the verb. pull/merge/checkout/reset/stash are NOT work — they move HEAD to
# someone else's content.
# A shell word as an option VALUE: never starts with "-" (else `--git-dir --git-dir …` is ambiguous
# between flag and value and backtracks exponentially — review finding), quotes may sit inside (k="A B").
_VAL = r"""(?:[^\s"'-]|"[^"]*"|'[^']*')(?:[^\s"']|"[^"]*"|'[^']*')*"""
_OPTS = (r"""((?:\s+(?:-[Cc]\s+%s|--(?:git-dir|work-tree|namespace)(?:\s+|=)%s"""
         r"""|--(?!git-dir\b|work-tree\b|namespace\b)[\w-]+(?:=%s)?|-[A-Za-z]))*)""" % (_VAL, _VAL, _VAL))
# Matched AT each "git" occurrence over a bounded window (WINDOW chars), so a hostile line costs
# O(occurrences x window), never a full-line backtrack per occurrence.
HISTORY = re.compile(r"git" + _OPTS + r"\s+(commit|revert|cherry-pick|am|rebase)(?![\w-])")
GIT_AT = re.compile(r"git")
PRE = set(";&|(`\t\n \"'/")
WINDOW = 400  # chars from "git" to the verb: real option runs are far shorter
DASH_C = re.compile(r"""-C\s+(?:"([^"]*)"|'([^']*)'|(\S+))""")
READ_CAP = int(os.environ.get("KEEL_SESSION_TREE_READ_CAP", 64 << 20))  # bytes per file per check; the rest waits for the next check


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
    out = {f: _sha(os.path.join(root, f)) for f in HANDOVERS}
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
    return surface in HANDOVERS and path.startswith("scratch/")




def _inside(path, root):
    try:
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
    except ValueError:                       # another drive (Windows)
        return None
    return None if rel == ".." or rel.startswith(".." + os.sep) else rel.replace(os.sep, "/")


def _ino(fp):
    try:
        return os.stat(fp).st_ino
    except OSError:
        return None


def _size(fp):
    try:
        return os.path.getsize(fp)
    except OSError:
        return None


def _history_calls(cmd):
    cmd = cmd.replace("\\\r\n", " ").replace("\\\n", " ")   # line continuations are whitespace
    for g in GIT_AT.finditer(cmd):
        i = g.start()
        if i and cmd[i - 1] not in PRE:
            continue
        m = HISTORY.match(cmd, i, min(len(cmd), i + WINDOW))
        if m:
            yield cmd, m


def _elsewhere(cmd, m, cwd, root):
    """True only when the call PROVABLY targets another repo: an absolute `-C` outside the project
    and no `cd` in the command. Anything else counts — a false positive only nudges (review: the
    recorded cwd moves, and `cd <proj> && git commit` from elsewhere is this project's work)."""
    opts = m.group(1) or ""
    t = DASH_C.search(opts)
    if not t or "--git-dir" in opts or "--work-tree" in opts or re.search(r"(?:^|[;&|(\s])cd\s", cmd):
        return False
    where = next(g for g in t.groups() if g is not None)
    if not os.path.isabs(where):
        return False
    return _inside(where, root) is None and _inside(root, where) is None


SKEW = 5.0  # seconds of clock slack when comparing a record's timestamp with the baseline


def _stamp(rec):
    ts = rec.get("timestamp")
    if not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _scan(root, transcript, offset, since=0.0):
    """New tool calls after `offset`: (written project paths, wrote history?, new offset).
    Records stamped before `since` are skipped: a FORKED session's file starts with its parent's
    history copied in, restamped with the new session id but keeping the original timestamps
    (verified on a live CLI) — the parent's commits are not the fork's work."""
    paths, history = set(), False
    with open(transcript, "rb") as fh:
        fh.seek(offset)
        data = fh.read(READ_CAP)
    end = data.rfind(b"\n") + 1               # only complete lines; a half-written one waits
    if end == 0 and len(data) == READ_CAP:
        end = len(data)                        # one line longer than the cap: skip it, never pin
    for raw in data[:end].splitlines():
        if b'"tool_use"' not in raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        # ONLY the assistant record is the call. The CLI also logs each call as an `api-request-blob`
        # with NO timestamp and RE-EMITS old ones after a restart, so counting blobs would bring a
        # parent's or an earlier process's commits back past the fork filter (review: 71,933 such
        # lines on disk, every one a duplicate of an assistant record).
        if not isinstance(rec, dict) or rec.get("type") != "assistant":
            continue
        ts = _stamp(rec)
        if ts is not None and ts < since - SKEW:
            continue
        cwd = rec.get("cwd") or root
        msg = rec.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        for blk in content if isinstance(content, list) else ():
            if not isinstance(blk, dict) or blk.get("type") != "tool_use":
                continue
            inp = blk.get("input")
            if not isinstance(inp, dict):
                continue
            name = blk.get("name")
            if name in WRITE_TOOLS and isinstance(inp.get(WRITE_TOOLS[name]), str):
                rel = _inside(os.path.join(cwd, inp[WRITE_TOOLS[name]]), root)
                if rel is not None:
                    paths.add(rel)
            elif name == "Bash" and isinstance(inp.get("command"), str):
                if any(not _elsewhere(c, m, cwd, root) for c, m in _history_calls(inp["command"])):
                    history = True
    return paths, history, offset + end


def _files(transcript):
    """The session's transcript plus its subagents' (`<dir>/<stem>/subagents/*.jsonl`): a subagent
    that edits and commits leaves only an `Agent` call in the main file (review finding)."""
    out = [transcript]
    sub = os.path.join(os.path.splitext(transcript)[0], "subagents")
    # RECURSIVE: on-disk census — <sid>/subagents/agent-*.jsonl AND
    # <sid>/subagents/workflows/wf_*/agent-*.jsonl (a workflow agent's commit was missed).
    for d, _, fs in sorted(os.walk(sub)):
        out += sorted(os.path.join(d, f) for f in fs if f.endswith(".jsonl"))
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
        offsets = ({f: [_size(f) or 0, _ino(f)] for f in _files(transcript)}
                   if transcript else None)
        rec = {"schema": 5, "head": _head(root), "at": time.time(), "entries": _entries(root),
               "surfaces": _surfaces(root), "transcript": transcript or "",
               "offsets": offsets, "paths": [], "history": False}
    except _TooMany:
        rec = {"schema": 5, "too_many": True, "at": time.time()}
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


def _committed(root, ck):
    """Paths committed since the checkpoint that were not already dirty AT it: committing what was
    written down before the checkpoint (the handover itself, the work it describes) is not new work."""
    r = subprocess.run(["git", "-C", root, "-c", "core.quotepath=off", "diff", "--name-only", "-z",
                        "--relative", ck.get("head", ""), "HEAD", "--"], capture_output=True,
                       env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"), timeout=20)
    if r.returncode or not ck.get("head"):
        return {"<history>"}              # the checkpoint commit is gone (rebase, gc): conservative
    names = {n.decode("utf-8", "surrogateescape") for n in r.stdout.split(b"\0") if n}
    return names - set(ck.get("dirty", []))


def _work(root, sid, transcript):
    """This session's work as project paths (+ "<history>" for a commit-like call), or None."""
    p = _path(root, sid)
    if not p or not os.path.exists(p):
        return None
    with open(p) as fh:
        base = json.load(fh)
    if base.get("schema") != 5 or base.get("too_many"):
        return None
    try:
        now = _entries(root)
    except _TooMany:
        return None
    was, ck = base.get("entries", {}), base.get("ckpt")
    tr = transcript or base.get("transcript") or ""
    offsets = base.get("offsets")
    own = bool(tr) and offsets is not None and _size(tr) is not None
    if not ck:
        out = {k for k in set(now) | set(was) if now.get(k) != was.get(k)}
    elif own:
        # After a checkpoint the session's OWN record decides: the tree diff also carries every
        # other lane's writes in a shared worktree, and re-arming on those floods the nudge.
        out = set()
    else:
        # No record: new or rewritten paths only — one that LEFT the status list was committed or
        # reverted, not written (the approved handover commit right after the checkpoint). Kept in
        # `paths`, so committing a rewrite of a path dirty AT the checkpoint still counts (review).
        out = {k for k in now if now[k] != was.get(k)}
        if out - set(base.get("paths", [])):
            base["paths"] = sorted(set(base.get("paths", [])) | out)
            _save(p, base)
    head_moved = False
    if tr and offsets is not None:
        if tr != base.get("transcript"):
            offsets = {}                    # a different file for the same session: read it whole
        new, history, moved = set(), False, False
        if _size(tr) is None and _head(root) != base.get("head", ""):
            head_moved = True             # the transcript never appeared (no persistence, remote)
        for f in _files(tr):
            size, ino = _size(f), _ino(f)
            off, was_ino = (offsets.get(f) or [0, ino])
            if size is None:
                continue
            if size < off or ino != was_ino:
                off = 0                     # truncated or replaced: rescan, never skip
            if size > off:
                got, hist, end = _scan(root, f, off, base.get("at", 0.0))
                new |= got
                history = history or hist
                if end != off or ino != was_ino:
                    offsets[f], moved = [end, ino], True
        if moved or new or history:
            base["paths"] = sorted(set(base.get("paths", [])) | new)
            base["history"] = base.get("history", False) or history
            base["offsets"], base["transcript"] = offsets, tr
            _save(p, base)
    elif _head(root) != base.get("head", ""):
        head_moved = True                 # no transcript at all: any HEAD move is (maybe) work
    out |= set(base.get("paths", []))     # what earlier checks found is kept, whatever happens now
    if base.get("history") or head_moved:
        out |= _committed(root, ck) if ck else {"<history>"}
    return {k for k in out if not IGNORED.match(k)}


def _checkpoint(p, base, root, surface, sha):
    """The surface moved: what came before is written down, so the session starts counting again
    from HERE. Without it one update silenced a session for good — team sessions keep one id for
    days across dozens of compacts (field: a single HANDOVER/board update on day one, then zero
    nudges and no gate for six days while every lane kept working)."""
    try:
        entries = _entries(root)
    except _TooMany:
        return
    head = _head(root)
    base["surfaces"] = dict(base.get("surfaces", {}), **{surface: sha})
    base.update(entries=entries, head=head, paths=[], history=False,
                ckpt={"head": head, "dirty": sorted(entries), "at": time.time()})
    _save(p, base)


LOCK_WAIT = 10.0  # seconds: a queued hook must answer inside the CLI's hook timeout


def _lock(p):
    """One check at a time per session: the PreCompact hooks run in PARALLEL, and a checkpoint
    landing between another check's work scan and its surface read gave a false STALE-DISK (review
    finding). Bounded wait: past LOCK_WAIT the check runs unlocked rather than time out silently.
    POSIX only; elsewhere the window stays (rare, and only ever errs toward a nudge)."""
    try:
        import fcntl
        fd = os.open(p + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    except (ImportError, OSError):
        return None
    end = time.time() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.time() >= end:
                os.close(fd)
                return None
            time.sleep(0.05)
        except OSError:
            os.close(fd)
            return None
    try:
        os.utime(p + ".lock")       # a live session's lock is never swept as 30 days old
    except OSError:
        pass
    return fd


def check(root, sid, surface, agent="", transcript=""):
    p = _path(root, sid)
    if not p or not os.path.exists(p):
        return "nobase"
    fd = _lock(p)
    try:
        ch = _work(root, sid, transcript)
        if ch is None:
            return "nobase"
        with open(p) as fh:                 # re-read AFTER _work: it advances the offsets on disk
            base = json.load(fh)
        sha = _sha(os.path.join(root, surface))
        if surface in HANDOVERS and surface not in base.get("surfaces", {}):
            # A baseline from before this surface was tracked says nothing about it. "absent" would read an
            # old file as just written (one free pass); its mtime tells the two apart.
            fp = os.path.join(root, surface)
            if os.path.exists(fp) and os.path.getmtime(fp) <= base.get("at", 0):
                base["surfaces"] = dict(base.get("surfaces", {}), **{surface: sha})
                _save(p, base)
        if sha != base.get("surfaces", {}).get(surface, "absent"):
            _checkpoint(p, base, root, surface, sha)
            return "quiet"
        team = _team_names(root)
        work = {k for k in ch if k != surface and not _not_mine(k, agent, surface, team)}
        age = time.time() - (base.get("ckpt") or {}).get("at", 0)
        if surface in HANDOVERS and 0 <= age < RECORD_GRACE:
            work = {k for k in work if not RECORD.match(k)}
        return "stale" if work else "quiet"
    finally:
        if fd is not None:
            os.close(fd)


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

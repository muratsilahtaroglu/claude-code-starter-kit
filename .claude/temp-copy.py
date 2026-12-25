#!/usr/bin/env python3
"""temp-copy.py — a throwaway copy of the project that is deleted when the work in it ends.

Why: a check that REMOVES a fix (rules §10.39), a mutant run or a "does it work from a clean checkout"
test needs a second tree, and nobody owned deleting it. Field: five sessions held 712 GB of project
copies under /tmp, one of them wrote 69 GB in an hour, and another project's agent found it.

  temp-copy.py run [options] -- <command…>   copy → run the command inside → delete, also after an error,
                                             Ctrl-C or a kill. Exit code = the command's (125 = this tool failed)
  temp-copy.py new [options]                 a copy for several steps; prints its path
  temp-copy.py reset <copy>                  back to its starting state: one tree serves a whole round of
                                             "remove one change → show the break", no new copy per change
  temp-copy.py drop <copy>                   delete it (whoever made it)
  temp-copy.py list [--check] [--all]        every copy and temp folder of this project outside its own tree,
                                             hand-made ones too: size, last change, who made it, is that session
                                             alive; --check adds what exists only there
  temp-copy.py sweep                         delete the tool's own copies whose maker is gone (new/run do this first)
  temp-copy.py check <folder…>               before deleting a HAND-MADE copy: what exists only there? Prints
                                             nothing and exits 0 when every file is in a commit. Deletes nothing

Options of run/new: --base <commit> (default HEAD) · --with-changes (add the uncommitted edits and new files
of the live tree) · --link <path> (link one more git-ignored path) · --no-link (not even .venv/node_modules).

What a copy is: a `git clone --shared` with NO remote: own index, stash, branches and config, next to no
space for history, and a `git push` inside it goes nowhere. Do not commit work there that you want to keep.
  - .venv, venv and node_modules are LINKED: installing a package in the copy changes the live one. Other
    git-ignored files are absent. Secret files (.env, keys) are never copied, linked or opened; their names
    are printed when --with-changes leaves one out.
  - An editable install in the linked .venv points at the LIVE source: a test in the copy would then test the
    live code. The tool warns when it sees one.
  - Submodules are not filled in.

Where: <session scratchpad>/keel-copies/<id>/<project>; without a scratchpad (CI, another harness)
<system temp>/keel-copies-<uid>/<project>-<hash>/<id>/<project>. KEEL_COPY_DIR overrides both.

What `list` looks at, besides its own copies: (1) the temp folders of this project's sessions, (2) folders of this
user directly under the temp folder whose name holds the project's name, (3) git worktrees of this repo under the
temp folder, (4) folders beside the repo that hold the same first commit, or the same CLAUDE.md title and at least
half of the top-level names. Several projects can share one user: a folder whose maker is unknown is listed as such.

Who deletes what. `run` deletes its copy. If it is killed with -9, the next run/new/sweep deletes it. A `new`
copy whose session has ended goes a day after its last use, but only when it is unchanged; one with changes
stays and `list` names it. Nothing without this tool's marker is ever deleted here: a hand-made copy may hold
work that exists nowhere else (field: one agent kept six for that reason), so /keel-tidy lists, checks and
asks. Records: <git common dir>/keel/copies/<id>.json, plus the same marker next to the tree.

SessionStart (`--hook <session-id>`) prints one line above COPIES or COPY_GB (.claude/keel-caps, 0 = off). It
looks for at most ~1.5 s, so its numbers can be lower bounds ("at least"). A copy that holds less than half of the
project's top-level names is not recognised, and one single copy beside the repo stays under the limit: only `list`
(/keel-tidy step 5) names it, because a second clone is often intended.
Tests: tests/unit/test_keel_temp_copy.py.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid

MARKER = "keel-copy.json"
LINK_DIRS = (".venv", "venv", "node_modules")
CACHE_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
UNUSED_S = 24 * 3600
TOOL_FAILED = 125
CAPS = {"COPIES": 20, "COPY_GB": 10}
HOOK_SCAN_S, HOOK_SIZE_S, LIST_SIZE_S = 1.0, 0.5, 20.0
GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
           "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX", "GIT_NAMESPACE")
SECRET = re.compile(r"(^|/)(\.env([.-][^/]*)?|[^/]*\.env|[^/]*\.(key|pem|p12|pfx|keystore|jks)|"
                    r"id_(rsa|dsa|ecdsa|ed25519)[^/]*|\.netrc|\.pgpass|credentials(\.[^/]*)?|secrets/.*)$", re.I)


class Fail(Exception):
    pass


def say(text):
    print("temp-copy: " + text, file=sys.stderr, flush=True)


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in GIT_ENV}


def git(cwd, *args, check=True):
    """stdout (bytes) of a git call; None when it failed and check=False."""
    r = subprocess.run(["git", "-C", cwd] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       stdin=subprocess.DEVNULL, env=clean_env())
    if r.returncode:
        if check:
            raise Fail("git %s: %s" % (args[0], r.stderr.decode("utf-8", "replace").strip()[:300]))
        return None
    return r.stdout


def text(b):
    return os.fsdecode(b or b"").strip()


def zlist(b):
    return [os.fsdecode(x) for x in (b or b"").split(b"\0") if x]


def is_secret(rel):
    return bool(SECRET.search(rel)) and os.path.basename(rel) != ".env.example"


def repo_of(start):
    top = git(start, "rev-parse", "--show-toplevel", check=False)
    if not top:
        raise Fail("not inside a git repository")
    root = os.path.realpath(text(top))
    return root, os.path.realpath(os.path.join(root, text(git(root, "rev-parse", "--git-common-dir"))))


# ------------------------------------------------------------------ who made it, and is it still there?
def host():
    return os.uname().nodename if hasattr(os, "uname") else os.environ.get("COMPUTERNAME", "host")


def pid_start(pid):
    """Start time of a process: a recycled pid must not pass for the old one. "" = cannot tell."""
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8", errors="replace") as fh:
            return fh.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        pass
    try:
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C"))
        return " ".join(r.stdout.decode("ascii", "replace").split())
    except OSError:
        return ""


def pid_alive(pid, start):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass  # alive, but somebody else's
    now = pid_start(pid)
    return not (start and now and start != now)


def session_pid():
    """The Claude session's process, else the shell's parent: a `new` copy outlives this short call."""
    p = os.environ.get("CLAUDE_PID", "")
    return int(p) if p.isdigit() else os.getppid()


def maker_alive(m):
    return any(pid_alive(p.get("pid"), p.get("start")) for p in m.get("owners", []))


# ------------------------------------------------------------------ records
def registry(common):
    return os.path.join(common, "keel", "copies")


def write_record(common, m):
    os.makedirs(registry(common), exist_ok=True)
    for p in (os.path.join(m["dir"], MARKER), os.path.join(registry(common), m["id"] + ".json")):
        with open(p + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(m, fh, indent=1)
        os.replace(p + ".tmp", p)


def read_json(p):
    try:
        with open(p, encoding="utf-8") as fh:
            m = json.load(fh)
        return m if isinstance(m, dict) else None
    except (OSError, ValueError):
        return None


def records(common):
    """(record, problem) of every copy this repo knows. A record alone never authorises a delete: the
    folder it names must carry the same marker."""
    out = []
    for p in sorted(glob.glob(os.path.join(registry(common), "*.json"))):
        m, rid = read_json(p), os.path.basename(p)[:-5]
        if not m or m.get("id") != rid or not isinstance(m.get("dir"), str):
            out.append(({"id": rid, "dir": ""}, "unreadable record " + p))
            continue
        if m.get("host") != host():
            out.append((m, "made on another machine (%s)" % m.get("host")))
        elif not os.path.lexists(m["dir"]):
            os.remove(p)  # the folder is gone (a reboot emptied /tmp): the record is all that was left
        else:
            seen = read_json(os.path.join(m["dir"], MARKER)) or {}
            ok = (seen.get("id") == rid and os.path.basename(m["dir"]) == rid
                  and os.path.realpath(m["dir"]) == m["dir"] and seen.get("common") == common)
            out.append((m, None if ok else "its folder does not carry this tool's marker"))
    return out


def find(common, what):
    want = os.path.realpath(what)
    for m, problem in records(common):
        if m["id"] == what or (m["dir"] and (want + os.sep).startswith(m["dir"] + os.sep)):
            if problem:
                raise Fail("%s: %s" % (what, problem))
            return m
    raise Fail("%s is not a copy made by this tool; for a hand-made one: temp-copy.py check <folder>" % what)


# ------------------------------------------------------------------ delete
def rmtree(path):
    """Delete a tree without following links. Tests leave read-only and unreadable folders behind."""
    def retry(fn, p, _exc):
        for d in (os.path.dirname(p), p):
            try:
                if stat.S_ISDIR(os.lstat(d).st_mode):
                    os.chmod(d, 0o700)
            except OSError:
                pass
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.unlink(p)
        except OSError:
            pass
    for _ in range(3):  # a process the command left behind may still be writing
        shutil.rmtree(path, onerror=retry)
        if not os.path.lexists(path):
            return True
        time.sleep(0.3)
    return False


def delete(common, m):
    if not rmtree(m["tree"]) or not rmtree(m["dir"]):  # the marker goes last: a half-deleted copy stays known
        say("could not delete %s completely; it stays in `list`" % m["dir"])
        return False
    try:
        os.remove(os.path.join(registry(common), m["id"] + ".json"))
    except OSError:
        pass
    return True


def own_work(m):
    """What a `new` copy holds beyond its start, as text; "" = nothing."""
    tree = m["tree"]
    if not os.path.isdir(os.path.join(tree, ".git")):
        return ""  # never finished building
    st = git(tree, "--no-optional-locks", "status", "--porcelain", "-z", check=False)
    commits = git(tree, "rev-list", "--reflog", "--branches", "HEAD", "--not", "refs/keel/base", "refs/keel/live",
                  "--tags", "--remotes", check=False)
    if st is None or commits is None:
        return "git cannot read it"
    out = []
    if st:
        out.append("%d changed file(s)" % len(zlist(st)))
    if commits.split():
        out.append("%d commit(s) of its own" % len(commits.split()))
    return ", ".join(out)


def sweep(common):
    """Delete copies whose maker is gone. Returns (deleted, [(record, why it stays)])."""
    gone, kept = 0, []
    for m, problem in records(common):
        if problem:
            kept.append((m, problem))
        elif maker_alive(m):
            continue
        elif m["kind"] == "run":
            gone += delete(common, m)
        elif time.time() - m.get("used", 0) < UNUSED_S:
            continue  # a resumed session keeps its id but gets a new process
        else:
            work = own_work(m)
            if work:
                kept.append((m, work))
            else:
                gone += delete(common, m)
    return gone, kept


# ------------------------------------------------------------------ make
def claude_temp():
    base = os.path.realpath(os.environ.get("CLAUDE_CODE_TMPDIR") or "/tmp")
    return os.path.join(base, "claude-%s" % (os.getuid() if hasattr(os, "getuid") else ""))


def scratchpad():
    """This session's scratchpad folder, or ""."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not re.match(r"[A-Za-z0-9-]{8,}\Z", sid):
        return ""
    found = [d for d in glob.glob(os.path.join(claude_temp(), "*", sid, "scratchpad")) if os.path.isdir(d)]
    return os.path.realpath(found[0]) if len(found) == 1 else ""


def copies_root(root):
    """The session's scratchpad, else a private folder per project under the system temp folder (and not a link
    somebody else planted there)."""
    asked, pad = os.environ.get("KEEL_COPY_DIR"), scratchpad()
    if pad and not asked:
        top = os.path.join(pad, "keel-copies")
    else:
        top = os.path.join(os.path.realpath(asked or tempfile.gettempdir()),
                           "keel-copies-%s" % (os.getuid() if hasattr(os, "getuid") else "user"))
    if (top + os.sep).startswith(root + os.sep):
        raise Fail("the temp folder %s is inside the project: a copy there loads its old CLAUDE.md on top of the "
                   "real one (set KEEL_COPY_DIR to a folder outside)" % top)
    os.makedirs(top, mode=0o700, exist_ok=True)
    st = os.lstat(top)
    if not stat.S_ISDIR(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
        raise Fail("%s is not a folder of this user" % top)
    if pad and not asked:
        return top
    d = os.path.join(top, "%s-%s" % (os.path.basename(root), hashlib.sha256(os.fsencode(root)).hexdigest()[:8]))
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def link_targets(root, extra, no_link):
    out = []
    for rel in extra:
        rel = os.path.normpath(rel)
        if os.path.isabs(rel) or rel.split(os.sep)[0] == ".." or rel == ".":
            raise Fail("--link takes a path inside the project: %s" % rel)
        if is_secret(rel):
            raise Fail("--link %s: secret files are neither copied nor linked" % rel)
        if not os.path.lexists(os.path.join(root, rel)):
            raise Fail("--link %s: no such path" % rel)
        out.append(rel)
    if not no_link:
        for rel in zlist(git(root, "ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory")):
            rel = rel.rstrip("/")
            if os.path.basename(rel) in LINK_DIRS and rel not in out:
                out.append(rel)
    return out


def make_links(root, tree, links):
    for rel in links:
        dst = os.path.join(tree, rel)
        if os.path.lexists(dst):
            raise Fail("cannot link %s: the commit already has it" % rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(os.path.realpath(os.path.join(root, rel)), dst)


def copy_changes(root, tree):
    """The live tree's uncommitted edits and new files, committed in the copy so `reset` returns to them."""
    left = []
    for rel in sorted(set(zlist(git(root, "diff", "--name-only", "--no-renames", "-z", "HEAD"))
                          + zlist(git(root, "ls-files", "-z", "-o", "--exclude-standard")))):
        src, dst = os.path.join(root, rel), os.path.join(tree, rel)
        if rel.endswith("/") or (os.path.isdir(src) and not os.path.islink(src)):
            left.append(rel + " (a repository of its own)")
        elif is_secret(rel):
            left.append(rel + " (a secret file)")
        elif not os.path.lexists(src):
            if os.path.lexists(dst):
                os.remove(dst)
        else:
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst)  # a folder became a file
            elif os.path.lexists(dst):
                os.remove(dst)
            parent = os.path.dirname(dst)
            if os.path.islink(parent) or os.path.isfile(parent):
                os.remove(parent)  # a file or link became a folder
            os.makedirs(parent, exist_ok=True)
            shutil.copy2(src, dst, follow_symlinks=False)
    git(tree, "add", "-A")
    git(tree, "-c", "user.name=keel", "-c", "user.email=keel@localhost", "-c", "commit.gpgsign=false", "commit",
        "-q", "--no-verify", "--allow-empty", "-m", "temp-copy: uncommitted changes of the live tree")
    return left


def editable_install(root, tree, links):
    """A .pth of the linked venv that puts the LIVE source on sys.path, or ""."""
    for rel in links:
        for p in glob.glob(os.path.join(tree, rel, "lib*", "python*", "site-packages", "*.pth")) \
                + glob.glob(os.path.join(tree, rel, "lib*", "python*", "site-packages", "__editable__*.py")):
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    if root in fh.read():
                        return p
            except OSError:
                pass
    return ""


def make(root, common, a, kind):
    if a.with_changes and a.base != "HEAD":
        raise Fail("--with-changes describes the live tree, so it goes with HEAD only")
    base = text(git(root, "rev-parse", "--verify", "-q", a.base + "^{commit}", check=False))
    if not base:
        raise Fail("no such commit: %s" % a.base)
    links = link_targets(root, a.link, a.no_link)
    cid = "%s-%s" % (time.strftime("%m%d-%H%M%S"), uuid.uuid4().hex[:6])
    d = os.path.join(copies_root(root), cid)
    pid = os.getpid() if kind == "run" else session_pid()
    m = {"id": cid, "kind": kind, "dir": d, "tree": os.path.join(d, os.path.basename(root)), "root": root,
         "common": common, "base": base, "links": links, "host": host(), "made": time.time(), "used": time.time(),
         "session": os.environ.get("CLAUDE_CODE_SESSION_ID", ""), "owners": [{"pid": pid, "start": pid_start(pid)}]}
    os.mkdir(d, 0o700)
    try:
        write_record(common, m)  # before the clone: a kill in the middle leaves a KNOWN copy
        tree = m["tree"]
        git(root, "clone", "-q", "--shared", "--no-checkout", root, tree)
        git(tree, "remote", "remove", "origin", check=False)
        for key in ("user.name", "user.email"):
            v = text(git(root, "config", key, check=False))
            if v:
                git(tree, "config", key, v)
        git(tree, "update-ref", "refs/keel/live", text(git(root, "rev-parse", "HEAD")))
        git(tree, "checkout", "-q", "--detach", base)
        if a.with_changes:
            for rel in copy_changes(root, tree):
                say("left out: " + rel)
        git(tree, "update-ref", "refs/keel/base", "HEAD")
        if links:
            with open(os.path.join(tree, ".git", "info", "exclude"), "a", encoding="utf-8",
                      errors="surrogateescape") as fh:
                fh.write("".join("/%s\n" % re.sub(r"([\\*?\[ ])", r"\\\1", x) for x in links))
            make_links(root, tree, links)
            pth = editable_install(root, tree, links)
            if pth:
                say("WARNING: the linked environment holds an editable install of the LIVE source (%s): code imported "
                    "from it is not the copy's. Put the copy first on PYTHONPATH, or use --no-link." % pth)
    except BaseException:
        delete(common, m)
        raise
    return m


# ------------------------------------------------------------------ commands
def cmd_run(root, common, a):
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        raise Fail("nothing to run: temp-copy.py run -- <command>")
    got = {"sig": 0, "child": None}

    def on_signal(num, _frame):
        got["sig"] = num
        if got["child"] is None:
            raise KeyboardInterrupt  # still building: make() deletes what is there
        if num != signal.SIGINT:  # Ctrl-C reaches the command by itself
            got["child"].send_signal(num)

    for s in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, s):
            signal.signal(getattr(signal, s), on_signal)
    m = None
    try:
        m = make(root, common, a, "run")
        env = dict(clean_env(), KEEL_COPY=m["tree"], KEEL_SOURCE=root)
        if env.get("CLAUDE_PROJECT_DIR"):
            env["CLAUDE_PROJECT_DIR"] = m["tree"]
        if env.get("PYTHONPATH"):  # an absolute path into the live tree would import the live code
            env["PYTHONPATH"] = os.pathsep.join(
                m["tree"] + p[len(root):] if (p + os.sep).startswith(root + os.sep) else p
                for p in env["PYTHONPATH"].split(os.pathsep))
        try:
            child = subprocess.Popen(cmd, cwd=m["tree"], env=env)
        except OSError as e:
            raise Fail("cannot run %s: %s" % (cmd[0], e))
        got["child"] = child
        if got["sig"]:
            child.send_signal(got["sig"])
        # if this process dies alone (kill -9), the copy lives as long as the command
        m["owners"].append({"pid": child.pid, "start": pid_start(child.pid)})
        write_record(common, m)
        asked = None
        while True:
            try:
                rc = child.wait(timeout=0.2 if got["sig"] else None)
                break
            except subprocess.TimeoutExpired:
                asked = asked or time.time()
                if time.time() - asked > 5:
                    child.kill()
        return 128 - rc if rc < 0 else rc
    except KeyboardInterrupt:
        return 128 + (got["sig"] or signal.SIGINT)
    finally:
        for s in ("SIGINT", "SIGTERM", "SIGHUP"):  # the delete itself is not interrupted half way
            if hasattr(signal, s):
                signal.signal(getattr(signal, s), signal.SIG_IGN)
        if m:
            delete(common, m)


def cmd_new(root, common, a):
    print(make(root, common, a, "new")["tree"])
    return 0


def cmd_reset(root, common, a):
    m = find(common, a.copy)
    tree = m["tree"]
    git(tree, "reset", "-q", "--hard", "refs/keel/base")
    git(tree, "checkout", "-q", "-f", "--detach", "refs/keel/base")
    # -x: a .pyc written in the same second as the edit it came from would be believed after the reset
    git(tree, "clean", "-ffdxq")
    make_links(m["root"], tree, m["links"])
    m["used"] = time.time()
    write_record(common, m)
    return 0


def cmd_drop(root, common, a):
    m = find(common, a.copy)
    if (os.path.realpath(os.getcwd()) + os.sep).startswith(m["dir"] + os.sep):
        raise Fail("this shell stands inside the copy: cd out of it first")
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if m.get("session") and m["session"] != sid and maker_alive(m) and not a.force:
        raise Fail("made by another session that is still running (%s); --force to delete it anyway" % m["session"])
    return 0 if delete(common, m) else TOOL_FAILED


def cmd_sweep(root, common, a):
    gone, kept = sweep(common)
    print("deleted %d; kept %d" % (gone, len(kept)))
    for m, why in kept:
        print("  %s: %s" % (m["dir"] or m["id"], why))
    return 0


# ------------------------------------------------------------------ find and measure
def session_temp(root):
    """Claude Code's temp folder for this project: <tmp>/claude-<uid>/<path with - for every other sign>."""
    return os.path.join(claude_temp(), re.sub(r"[^A-Za-z0-9]", "-", root))


def subdirs(d):
    try:
        with os.scandir(d) as it:
            return sorted(e.path for e in it if e.is_dir(follow_symlinks=False))
    except OSError:
        return []


def first_line(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            return fh.readline().strip()
    except OSError:
        return ""


def in_sessions(root, names, end):
    """Copies in the temp folders of this project's sessions: at least half of the project's top-level names."""
    need, out, level = max(2, (len(names) + 1) // 2), [], [session_temp(root)]
    for depth in range(7):
        below = []
        for d in level:
            if time.monotonic() > end:
                return out, False
            try:
                with os.scandir(d) as it:
                    entries = list(it)
            except OSError:
                continue
            if depth and len(names.intersection(e.name for e in entries)) >= need:
                out.append(d)
                continue
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False) and e.name != ".git" and e.name not in LINK_DIRS:
                        below.append(e.path)
                except OSError:
                    pass
        level = below
    return out, True


def named_in_temp(root):
    """This user's folders directly under the temp folder whose NAME holds the project's name as whole words."""
    words = [w for w in re.split(r"[^a-z0-9]+", os.path.basename(root).lower()) if w]
    if sum(map(len, words)) < 4:
        return []  # "app" would match everybody
    pat = re.compile(r"(^|[^a-z0-9])" + r"[^a-z0-9]*".join(map(re.escape, words)) + r"([^a-z0-9]|$)")
    out = []
    for tmp in sorted({os.path.realpath(tempfile.gettempdir()), os.path.realpath("/tmp")}):
        for d in subdirs(tmp):
            try:
                mine = not hasattr(os, "getuid") or os.lstat(d).st_uid == os.getuid()
            except OSError:
                continue
            if mine and pat.search(os.path.basename(d).lower()) and not (root + os.sep).startswith(d + os.sep):
                out.append(d)
    return out


def worktrees_in_temp(root, common):
    tmp, out = os.path.realpath(tempfile.gettempdir()) + os.sep, []
    for p in glob.glob(os.path.join(common, "worktrees", "*", "gitdir")):
        d = os.path.realpath(os.path.dirname(first_line(p)))
        if d.startswith(tmp) and d != root and os.path.isdir(d):
            out.append(d)
    return out


def beside(root, common, names, end):
    """Copies in the folder that holds the repo. Projects made from one template share their file names, so names
    alone prove nothing here: the first commit does, or the title of CLAUDE.md on top of the names."""
    first = text(git(root, "rev-list", "--max-parents=0", "HEAD", check=False)).split()
    title, out = first_line(os.path.join(root, "CLAUDE.md")), []
    for d in subdirs(os.path.dirname(root)):
        if os.path.realpath(d) == root:
            continue
        if time.monotonic() > end:
            return out, False
        if os.path.lexists(os.path.join(d, ".git")):
            if first and git(d, "cat-file", "-e", first[-1], check=False) is not None:
                out.append(d)
        elif title and first_line(os.path.join(d, "CLAUDE.md")) == title \
                and 2 * len(names.intersection(os.listdir(d))) >= len(names):
            out.append(d)
    return out, True


def outside(root, common, budget):
    """([(folder, where it was found)], complete?) — folders of this project outside its tree and not ours."""
    names = set(zlist(git(root, "ls-tree", "-z", "--name-only", "HEAD", check=False)))
    end = time.monotonic() + budget
    ses, ok1 = in_sessions(root, names, end) if len(names) > 1 else ([], True)
    near, ok2 = beside(root, common, names, end)
    ours = {m["dir"] for m, _ in records(common) if m["dir"]}
    tool = os.path.join(os.path.realpath(tempfile.gettempdir()), "keel-copies-")
    out, known = [], set(ours)
    for where, ds in (("session temp folder", ses), ("temp folder, by name", named_in_temp(root)),
                      ("git worktree", worktrees_in_temp(root, common)), ("beside the repo", near)):
        for d in ds:
            up = d  # d or a folder above it already listed? (a set: thousands of copies are real)
            while up not in known and os.path.dirname(up) != up:
                up = os.path.dirname(up)
            if d.startswith(tool) or up in known:
                continue
            known.add(d)
            out.append((d, where))
    return out, ok1 and ok2


def live_sessions():
    """Session ids with a running process, from <config dir>/sessions/<pid>.json; None = cannot tell."""
    out, seen = set(), False
    for cfg in {os.environ.get("CLAUDE_CONFIG_DIR") or "", os.path.expanduser("~/.claude")} - {""}:
        for p in glob.glob(os.path.join(cfg, "sessions", "*.json")):
            j = read_json(p)
            if j and str(j.get("pid", "")).isdigit() and j.get("sessionId"):
                seen = True
                if pid_alive(int(j["pid"]), ""):
                    out.add(j["sessionId"])
    return out if seen else None


def maker(root, d, live, agents):
    """Who made a folder, from the session id in its path. Unknown stays unknown."""
    rel = os.path.relpath(d, session_temp(root)).split(os.sep)
    if rel[0] == ".." or len(rel) < 2:
        return "maker unknown"
    sid = rel[0]
    who = "session %s%s" % (sid[:8], " @" + agents[sid] if sid in agents else "")
    if sid == os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return who + " (this one)"
    # a session under another config folder leaves no record we can see: "not seen", not "ended"
    return who + (" (running)" if live and sid in live else " (no running process seen)")


def agent_names(root):
    out = {}
    try:
        with open(os.path.join(root, ".claude", "agent-team-sessions"), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                f = line.split()
                if len(f) > 1 and not line.startswith("#"):
                    out[f[0]] = f[1]
    except OSError:
        pass
    return out


def disk_use(paths, budget):
    """(bytes that deleting these folders frees, newest change, complete?). Links are not followed. A plain `git
    clone` on the same disk hard-links its objects to the live repo: those bytes stay in use after a delete, so a
    hard-linked file counts only when every one of its names lies in these folders. For the same reason `.git` says
    nothing about the newest change: git renews the time of a shared object from any of the clones."""
    end, total, new, links = time.monotonic() + budget, 0, 0.0, {}
    stack = [(p, False) for p in paths]
    while stack:
        if time.monotonic() > end:
            return total, new, False
        d, in_git = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not in_git and e.name != ".git":
                        new = max(new, st.st_mtime)
                    if stat.S_ISDIR(st.st_mode):
                        stack.append((e.path, in_git or e.name == ".git"))
                        continue
                    if st.st_nlink > 1:
                        k = (st.st_dev, st.st_ino)
                        links[k] = links.get(k, 0) + 1
                        if links[k] != st.st_nlink:
                            continue
                    total += st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size
        except OSError:
            continue
    return total, new, True


def size(n, complete):
    if not n and not complete:
        return "not measured"
    v = "%.1f GB" % (n / 1e9) if n >= 1e8 else "%d MB" % (n / 1e6)
    return v if complete else "at least " + v


def disk_full(path):
    try:
        u = shutil.disk_usage(path)
        return "disk %d%% full" % round(100.0 * u.used / (u.used + u.free))
    except OSError:
        return "disk use unknown"


def caps(root):
    out = dict(CAPS)
    try:
        with open(os.path.join(root, ".claude", "keel-caps"), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                k, _, v = line.split("#")[0].partition("=")
                if k.strip() in out and v.strip().isdigit():
                    out[k.strip()] = int(v)
    except OSError:
        pass
    return out


def cmd_list(root, common, a):
    recs = records(common)
    print("Made with this tool: %d" % len(recs))
    for m, problem in recs:
        state = problem or ("in use" if maker_alive(m) else "its maker is gone")
        work = "" if problem or m["kind"] == "run" else own_work(m)
        print("  %s · %s · %s%s" % (m.get("tree") or m["id"], m.get("kind", "?"), state, " · " + work if work else ""))
    found, all_seen = outside(root, common, 30.0)
    live, agents, end, rows = live_sessions(), agent_names(root), time.monotonic() + (600.0 if a.all else LIST_SIZE_S), []
    for d, where in found:
        n, new, ok = disk_use([d], max(0.0, end - time.monotonic()))
        rows.append((n, new, ok, d, where, maker(root, d, live, agents)))
    print("Not made with it (never deleted by it): %s%d" % ("" if all_seen else "at least ", len(rows)))
    groups = {}
    for x in rows:
        g = groups.setdefault((x[4], x[5]), [0, 0, True])
        g[0], g[1], g[2] = g[0] + 1, g[1] + x[0], g[2] and x[2]
    for (where, who), g in sorted(groups.items(), key=lambda kv: -kv[1][1]):
        print("  %d · %s · %s · %s" % (g[0], where, who, size(g[1], g[2])))
    shown = sorted(rows, key=lambda x: -x[0])[: None if a.all else 30]
    if shown:
        print("Largest first:")
    known, algo = known_objects(root) if a.check and shown else (set(), "")
    for n, new, ok, d, where, who in shown:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(new)) if new else "unknown"
        line = "  %s · %s · last change %s · %s" % (d, size(n, ok), when, who)
        if a.check:
            bad = check_one(root, d, known, algo)
            line += " · every file is in a commit" if not bad else " · KEEP OR LOOK: %d finding(s), e.g. %s" % (
                len(bad), bad[0].replace(d + os.sep, ""))
        print(line)
    if len(shown) < len(rows):
        print("  … %d more (--all)" % (len(rows) - len(shown)))
    print("Total: %s; %s" % (size(sum(x[0] for x in rows), all(x[2] for x in rows) and all_seen),
                             disk_full(tempfile.gettempdir())))
    return 0


def cmd_hook(root, common, sid):
    lim = caps(root)
    if not lim["COPIES"] and not lim["COPY_GB"]:
        return 0
    found, complete = outside(root, common, HOOK_SCAN_S)
    recs = [m for m, _ in records(common) if m["dir"] and os.path.isdir(m["dir"])]
    n = len(found) + len(recs)
    if not n:
        return 0
    mine = sum(1 for d, _ in found if sid and os.sep + sid + os.sep in d) \
        + sum(1 for m in recs if sid and m.get("session") == sid)
    used, _, sized = disk_use([d for d, _ in found] + [m["dir"] for m in recs], HOOK_SIZE_S)
    if not ((lim["COPIES"] and n > lim["COPIES"]) or (lim["COPY_GB"] and used > lim["COPY_GB"] * 1e9)):
        return 0
    least = "" if complete else "at least "
    print("[keel] %s%d copies or temp folders of this project lie outside its tree, %s (%s; %s%d from this session; "
          "limits COPIES=%d, COPY_GB=%d in .claude/keel-caps). Whoever makes a copy deletes it: make new ones with "
          "`python3 .claude/temp-copy.py run -- <command>`, which deletes its own, and clear the old ones with "
          "/keel-tidy step 5 (list, check, delete after approval; never another session's unasked)."
          % (least, n, size(used, sized and complete), disk_full(tempfile.gettempdir()), least, mine,
             lim["COPIES"], lim["COPY_GB"]))
    return 0


# ------------------------------------------------------------------ check a hand-made copy
def object_id(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        n = os.fstat(fh.fileno()).st_size
        h.update(b"blob %d\0" % n)
        for part in iter(lambda: fh.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def known_objects(root):
    """({every object reachable from a commit of the live repo}, hash name)."""
    known = {x.split(" ", 1)[0] for x in text(git(root, "rev-list", "--objects", "--all", "HEAD")).split("\n") if x}
    return known, "sha256" if known and len(next(iter(known))) == 64 else "sha1"


def check_one(root, d, known, algo):
    """Lines on everything that would be lost with this folder. "In git" means reachable from a commit of the
    live repo: a loose object without one is something `git gc` may remove."""
    out = []
    for cur, dirs, files in os.walk(d, onerror=lambda e: out.append("NOT READABLE %s" % e.filename)):
        for x in sorted(dirs):
            if x == ".git" and cur != d:
                out.append("NESTED REPOSITORY (look at its history by hand) " + cur)
        dirs[:] = sorted(x for x in dirs if x not in CACHE_DIRS and x not in LINK_DIRS and x != ".git")
        for f in sorted(files):
            p = os.path.join(cur, f)
            if f == ".git" or f.endswith((".pyc", ".pyo")):
                continue
            if is_secret(os.path.relpath(p, d).replace(os.sep, "/")):
                out.append("SECRET FILE (not opened) " + p)
                continue
            try:
                if stat.S_ISREG(os.lstat(p).st_mode) and object_id(p, algo) not in known:
                    out.append("IN NO COMMIT " + p)
            except OSError:
                out.append("NOT READABLE " + p)
    if os.path.lexists(os.path.join(d, ".git")):
        ids = git(d, "rev-list", "--all", "--reflog", "HEAD", check=False)
        staged = git(d, "ls-files", "-s", "-z", check=False)
        if ids is None and git(d, "rev-parse", "--verify", "-q", "HEAD", check=False) is None:
            ids = b""  # a repository without a commit
        if ids is None or staged is None:
            out.append("ITS GIT HISTORY CANNOT BE READ " + d)
        else:
            n = len({x for x in text(ids).split() if x not in known})
            if n:
                out.append("%d COMMIT(S) OR STASHES ONLY IN ITS OWN HISTORY %s" % (n, d))
            n = len([x for x in zlist(staged) if x.split()[0] != "160000" and x.split()[1] not in known])
            if n:
                out.append("%d STAGED FILE(S) IN NO COMMIT %s" % (n, d))
    cited = git(root, "grep", "-l", "-z", "-F", "-e", d, "--", "*.md", check=False)
    out += ["NAMED AS EVIDENCE in %s: %s" % (f, d) for f in zlist(cited)]
    return out


def cmd_check(root, common, a):
    known, algo = known_objects(root)
    bad = False
    for given in a.folder:
        d = os.path.realpath(given)
        if not os.path.isdir(d):
            raise Fail("not a folder: %s" % given)
        if (root + os.sep).startswith(d + os.sep):
            raise Fail("%s is the live project or holds it" % given)
        for line in check_one(root, d, known, algo):
            bad = True
            print(line)
    return 1 if bad else 0


def main(argv):
    if argv[:1] == ["--hook"]:
        try:
            root, common = repo_of(os.environ.get("CLAUDE_PROJECT_DIR") or ".")
            return cmd_hook(root, common, argv[1] if len(argv) > 1 else "")
        except Exception:  # noqa: BLE001 — a session start never fails over this
            return 0
    ap = argparse.ArgumentParser(prog="temp-copy.py", description=__doc__.split("\n\n")[0],
                                 epilog="Full text: the top of this file.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "new"):
        p = sub.add_parser(name)
        p.add_argument("--base", default="HEAD")
        p.add_argument("--with-changes", action="store_true")
        p.add_argument("--link", action="append", default=[])
        p.add_argument("--no-link", action="store_true")
        if name == "run":
            p.add_argument("command", nargs=argparse.REMAINDER)
    for name in ("reset", "drop"):
        p = sub.add_parser(name)
        p.add_argument("copy")
        if name == "drop":
            p.add_argument("--force", action="store_true")
    p = sub.add_parser("list")
    p.add_argument("--all", action="store_true")
    p.add_argument("--check", action="store_true")
    sub.add_parser("sweep")
    p = sub.add_parser("check")
    p.add_argument("folder", nargs="+")
    a = ap.parse_args(argv)
    try:
        root, common = repo_of(".")
        if a.cmd in ("run", "new"):
            sweep(common)
        return {"run": cmd_run, "new": cmd_new, "reset": cmd_reset, "drop": cmd_drop, "list": cmd_list,
                "sweep": cmd_sweep, "check": cmd_check}[a.cmd](root, common, a)
    except Fail as e:
        say(str(e))
        return TOOL_FAILED
    except OSError as e:
        say("%s: %s" % (type(e).__name__, e))
        return TOOL_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

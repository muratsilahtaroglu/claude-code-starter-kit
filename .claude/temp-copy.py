#!/usr/bin/env python3
"""temp-copy.py — a throwaway copy of the project that is deleted when the work in it ends.

Why: a check that REMOVES a fix (rules §10.39), a mutant run or a "does it work from a clean checkout"
test needs a second tree, and nobody owned deleting it. Field: five sessions held 712 GB of project
copies under /tmp, one of them wrote 69 GB in an hour, and another project's agent found it.

  temp-copy.py run [options] -- <command…>   copy → run the command inside → delete, also after an error,
                                             Ctrl-C or a kill. Exit code = the command's (125 = this tool failed,
                                             128+n = this tool was stopped by signal n)
  temp-copy.py new [options]                 a copy for several steps; prints its path. Whoever makes it drops it
  temp-copy.py reset <copy>                  back to its starting state, git settings and history included: one tree
                                             serves a whole round of "remove one change → show the break". Stop
                                             what you started in it first: a job of the same script is not noticed
  temp-copy.py drop <copy>                   delete it, with everything in it
  temp-copy.py list [--check] [--all]        every copy and temp folder of this project outside its own tree,
                                             hand-made ones too: size, last change, who made it, is that session
                                             alive; --check adds what exists only there
  temp-copy.py sweep                         delete `run` copies whose command is gone (run/new do this first)
  temp-copy.py check <folder…>               before deleting a copy by hand: what exists only there? Prints
                                             nothing and exits 0 when every file is in a commit. Deletes nothing

Options of run/new: --base <commit> (default HEAD) · --with-changes (add the uncommitted edits and new files
of the live tree) · --link <path> (link one more git-ignored path) · --no-link (not even .venv/node_modules).
Called from inside a copy, reset/drop/list/sweep/check work for the live project; run/new refuse, because a copy of a
copy would lose its history with the first one.

What a copy is: a `git clone --shared` with NO remote: own index, stash, branches and config, next to no
space for history, and a `git push` inside it goes nowhere. Do not commit work there that you want to keep.
  - .venv, venv and node_modules are LINKED: installing a package in the copy changes the live one. Other
    git-ignored files are absent. Files that look like secrets by NAME (.env, keys, credentials) are never
    opened, linked or taken over from the live tree; --with-changes prints their names. One that is committed to
    git comes with the commit, in its committed version. The list of names is a best effort: a secret in
    notes.txt is not recognised, and source code (credentials.py) and prose (secrets-policy.md) count as harmless,
    except in a secrets/ folder at the top.
  - An editable install in the linked .venv points at the LIVE source: a test in the copy would then test the
    live code. The tool warns when it sees one.
  - Submodules are not filled in; git settings of the repo (filters, hooks) are not taken over.

Where: <session scratchpad>/keel-copies/<id>/<project>; without a scratchpad (CI, another harness)
<system temp>/keel-copies-<uid>/<project>-<hash>/<id>/<project>. KEEL_COPY_DIR overrides both.

Who deletes what. `run` deletes its copy. Killed with -9, it leaves one that the next run/new/sweep deletes: the
command holds a lock on the copy, and the system frees it only when the last process that has it is gone (true across
containers and sandboxes too, where process numbers mean nothing). A program that closes inherited files (Python does
for what it starts) hands no lock on, so on Linux a process of this user that stands in the copy, runs a program from
it or has a file of it open counts as well; one that does neither is not seen. While something uses the copy it
stays. A `new` copy is NEVER deleted on its own, however old: whether it holds work is not this tool's guess. Nor is a
folder without this tool's marker. /keel-tidy step 5 lists, checks and asks.
Records: <git common dir>/keel/copies/<id>.json says where a copy lies; what may be deleted is decided only by the
marker inside that folder. Beside the marker lies the copy's git folder as it was at the start: `reset` builds the
tree from that and believes nothing the copy's own .git says.

What `list` looks at, besides its own copies: (1) the temp folders of this project's sessions, (2) folders of this
user directly under the temp folder whose name holds the project's name, (3) git worktrees of this repo under the
temp folder, (4) folders beside the repo that hold the same first commit, or the same CLAUDE.md title and at least
half of the top-level names. Several projects can share one user: a folder whose maker is unknown is listed as such,
and loose folders in Claude Code's own temp folder that name no project are only counted.

What `check` does NOT look at: *.pyc, *.pyo and tool caches, what is inside .venv/venv/node_modules, pipes and
sockets, empty folders, changed file modes, in .git the settings and the names of branches and tags. "Named as
evidence" means by its full path, in a .md/.txt/.json/.html/.csv file or anywhere in reports/ and docs/ (not in files
with a secret name). A file with a secret name is always reported, also when it came with the commit: nobody looked
whether it was changed. A clone made with --shared FROM the copy is known only when `list` finds that clone.

SessionStart (`--hook <session-id>`) prints one line above COPIES or COPY_GB (.claude/keel-caps, 0 = off). It
looks for about 2 s and is cut off at 4 s, so its numbers can be lower bounds ("at least") or missing. In a repo
whose history takes git longer than that, clones beside the repo are found only after one `list`. A copy that
holds less than half of the project's top-level names is not recognised. A single small copy beside the repo stays
under both limits: only `list` (/keel-tidy step 5) names it, because a second clone is often intended.
POSIX only (file locks). Tests: tests/unit/test_keel_temp_copy.py.
"""
import argparse
import glob
import hashlib
import json
import mmap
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

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

MARKER, LOCK, BASE = "keel-copy.json", "keel-copy.lock", "keel-copy.git"
LINK_DIRS = (".venv", "venv", "node_modules")
CACHE_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
TOOL_FAILED = 125
CAPS = {"COPIES": 20.0, "COPY_GB": 10.0}
HOOK_SCAN_S, HOOK_SIZE_S, HOOK_CUT_S, LIST_SIZE_S, STOP_S = 1.0, 0.5, 4.0, 20.0, 5.0
GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
           "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX", "GIT_NAMESPACE")
# Secret whatever its suffix says …
SECRET = re.compile(r"(^secrets/.|(^|/)(\.(ssh|gnupg)/.|\.aws/(config|credentials)|\.kube/config|"
                    r"\.docker/config\.json$|"
                    r"\.env[^/]*(/|$)|(env\.[^/]+|secrets?|credentials?)\.(sh|bash|zsh|ps1|php)$|"
                    r"secrets/.*\.(sh|bash|zsh|ps1|sql|tf)$))", re.I)
# … and by name, unless the suffix says source code, a picture or prose (env.test.ts, credentials.py, secrets-policy.md)
SECRET_NAME = re.compile(
    r"(^|/)([^/]*\.env(\.[^/]*)?|env\.(prod|dev|stag|local|test)[^/]*|(credentials|secrets)/.*|"
    r"id_(rsa|dsa|ecdsa|ed25519)[^/]*|"
    r"[^/]*\.(key|pem|p12|pfx|ppk|pk8|keystore|jks|kdbx)([.~_-][^/]*)?|"
    r"\.(netrc|pgpass|npmrc|pypirc|htpasswd|git-credentials|my\.cnf|dockercfg|vault[-_]?pass|boto|s3cfg)[^/]*|"
    r"([^/]*[._-])?(credentials?|secrets?|service[-_]?account|kubeconfig|passwords?|passwd|"
    r"(api|private|access)[._-]?keys?)([._-][^/]*)?|"
    r"[^/]*(credentials?|secrets?|apikeys?)\.(json|ya?ml|toml|ini|cfg|conf|txt|csv|xml|properties)|"
    r"[^/]*passwords?\.(txt|csv)|[^/]*\.tfvars(\.json)?|"
    r"(token|(access|refresh|auth|api|bot)[._-]tokens?)\.(json|txt|ya?ml))$", re.I)
CODE = re.compile(
    r"\.(py|pyi|ipynb|[cm]?[jt]sx?|go|rs|java|kts?|rb|php|c|h|cc|cpp|hpp|cs|m|mm|swift|scala|dart|lua|hs|exs?|erl|clj|"
    r"jl|r|pl|nix|sh|bash|zsh|ps1|sql|tf|proto|graphql|md|mdx|rst|adoc|html?|s?css|less|vue|svelte|astro|erb|ejs|hbs|"
    r"pug|twig|j2|jinja|snap|svg|png|jpe?g|gif|webp)\Z", re.I)
NOT_SECRET = {".env.example", ".env.sample", ".env.template", ".env.dist", ".secrets.baseline"}
# in a .git folder: judged elsewhere, or nothing of its own
GIT_USUAL = {"objects", "hooks", "modules", "worktrees", "refs", "logs", "index", "HEAD", "ORIG_HEAD", "FETCH_HEAD",
             "config", "description", "packed-refs", "COMMIT_EDITMSG", "shallow", "branches", "gc.log", "commondir",
             "gitdir", "locked"}
STOP = {"signal": 0}


class Fail(Exception):
    pass


class Stopped(Exception):
    pass


def say(msg):
    print("temp-copy: " + msg, file=sys.stderr, flush=True)


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in GIT_ENV}


def git(cwd, *args, check=True, feed=None):
    """stdout (bytes) of a git call; None when it failed and check=False. Never writes the index as a side effect."""
    r = subprocess.run(["git", "--no-optional-locks", "-c", "core.hooksPath=/dev/null", "-C", cwd] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, input=feed or b"", env=clean_env())
    if STOP["signal"]:
        raise Stopped()
    if r.returncode:
        if check:
            raise Fail("git %s: %s" % (args[0], r.stderr.decode("utf-8", "replace").strip()[:300]))
        return None
    return r.stdout


def git_in(d, *args, **kw):
    """git on exactly the repository and the files in `d`: with a broken .git, plain git would climb to a repo ABOVE
    it, and a `core.worktree` in its settings would send a write to any other folder."""
    return git(d, "--git-dir", os.path.join(d, ".git"), "--work-tree", d, *args, **kw)


def text(b):
    return os.fsdecode(b or b"").rstrip("\n")


def zlist(b):
    return [os.fsdecode(x) for x in (b or b"").split(b"\0") if x]


def zfeed(paths):
    return b"".join(os.fsencode(p) + b"\0" for p in paths)


def inside(p, d):
    return (p + os.sep).startswith(d.rstrip(os.sep) + os.sep)


def is_secret(path):
    p = path.replace(os.sep, "/")
    if os.path.basename(p) in NOT_SECRET:
        return False
    return bool(SECRET.search(p) or (SECRET_NAME.search(p) and not CODE.search(p)))


def secret_entry(path, rel):
    """Judged by name only: its own, or what a link points at, directly or at the end of a chain of links."""
    if is_secret(rel) or not os.path.islink(path):
        return is_secret(rel)
    return is_secret(os.readlink(path)) or is_secret(os.sep.join(os.path.realpath(path).split(os.sep)[-2:]))


def walk(top, onerror=None, follow=False):
    """os.walk without its recursion (a very deep tree ends that one). Links to folders count as files, unless
    `follow`; then every folder is seen once. The caller may shorten `dirs`."""
    stack, seen = [top], set()
    while stack:
        d = stack.pop()
        dirs, files = [], []
        try:
            if follow:
                st = os.stat(d)
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
            with os.scandir(d) as it:
                for e in it:
                    (dirs if e.is_dir(follow_symlinks=follow) else files).append(e.name)
        except OSError as e:
            if onerror:
                onerror(e)
            continue
        yield d, dirs, files
        stack.extend(os.path.join(d, x) for x in dirs)


def read_json(p):
    if not os.path.isfile(p):  # a pipe would block the reader
        return {}
    try:
        with open(p, encoding="utf-8") as fh:
            m = json.load(fh)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def repo_of(start):
    top = git(start, "rev-parse", "--show-toplevel", check=False)
    if not top:
        raise Fail("not inside a git repository")
    root = os.path.realpath(text(top))
    return root, os.path.realpath(os.path.join(root, text(git(root, "rev-parse", "--git-common-dir"))))


def host():
    return os.uname().nodename if hasattr(os, "uname") else os.environ.get("COMPUTERNAME", "host")


# ------------------------------------------------------------------ records
def registry(common):
    return os.path.join(common, "keel", "copies")


def write_json(p, m):
    with open(p + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(m, fh, indent=1)
    os.replace(p + ".tmp", p)


def plain(rel):
    """A path that stays below the folder it is joined to."""
    return isinstance(rel, str) and rel not in ("", ".") and os.path.normpath(rel) == rel \
        and not os.path.isabs(rel) and rel.split(os.sep)[0] != ".."


def marked(d, rid, common):
    """The marker's content when `d` is a copy this tool made for this repo, else {}. Every delete rests on this
    alone; nothing a record says is believed, since a damaged record must not point the delete elsewhere."""
    up = os.path.dirname(d)
    m = read_json(os.path.join(d, MARKER))
    name = m.get("name")
    ok = (re.match(r"\d{4}-\d{6}-[0-9a-f]{6}\Z", rid) and os.path.basename(d) == rid and os.path.realpath(d) == d
          and (os.path.basename(up) == "keel-copies"
               or os.path.basename(os.path.dirname(up)).startswith("keel-copies-"))
          and m.get("id") == rid and m.get("common") == common and m.get("kind") in ("run", "new")
          and isinstance(m.get("root"), str) and isinstance(m.get("links"), list) and all(map(plain, m["links"]))
          and isinstance(name, str) and name and os.path.basename(name) == name and name not in (".", "..")
          and not inside(common, d) and not inside(m["root"], d))
    return dict(m, dir=d, tree=os.path.join(d, name)) if ok else {}


def records(common, prune=False):
    """[(copy, problem or "")] of every copy this repo knows. Only `prune` removes records without a folder: a
    sandbox with a /tmp of its own sees none of them, and just looking must not make the tool forget its copies."""
    out = []
    for p in sorted(glob.glob(os.path.join(glob.escape(registry(common)), "*.json"))):
        rec, rid = read_json(p), os.path.basename(p)[:-5]
        d = rec.get("dir")
        bare = {"id": rid, "dir": d if isinstance(d, str) else "", "tree": d if isinstance(d, str) else p, "kind": "?"}
        if not bare["dir"]:
            out.append((bare, "unreadable record"))
        elif rec.get("host") != host():
            out.append((bare, "made on another machine (%s)" % rec.get("host")))
        elif not os.path.lexists(d):  # /tmp was emptied, or this is a container with a /tmp of its own
            try:
                # a `new` copy may lie in another sandbox's /tmp and still hold work
                if prune and time.time() - os.path.getmtime(p) > (1 if rec.get("kind") == "run" else 30) * 86400:
                    os.remove(p)
            except OSError:
                pass
        else:
            m = marked(d, rid, common)
            out.append((m or bare, "" if m else "its folder does not carry this tool's marker"))
    return out


def lost(root, common):
    """Copies with a sound marker in this session's folder for them, but without a record."""
    have = {m["dir"] for m, _ in records(common)}
    found = (marked(d, os.path.basename(d), common) for d in subdirs(copies_root(root)) if d not in have)
    return [(m, "") for m in found if m]


def copy_of(p, common):
    """The tool's copy that holds the path `p`, told by the marker alone, or {}."""
    while os.path.dirname(p) != p:
        m = marked(p, os.path.basename(p), common)
        if m:
            return m
        p = os.path.dirname(p)
    return {}


def find(root, common, what):
    """The copy named by its id, its folder or its tree. A path deeper in it is refused: `drop <copy>/file` would
    delete far more than it says."""
    want = os.path.realpath(what)
    for m, problem in records(common) + lost(root, common):
        if m["id"] == what or want in (m["dir"], m["tree"]):
            if problem:
                raise Fail("%s: %s" % (what, problem))
            return m
    m = copy_of(want, common)
    if m and want in (m["dir"], m["tree"]):
        return m
    raise Fail("%s is not a copy made by this tool; for a hand-made one: temp-copy.py check <folder>" % what)


# ------------------------------------------------------------------ in use? delete
def grab(d):
    """The lock of a copy as an open file, or None while a process of its command still has it."""
    if fcntl is None:
        raise Fail("needs a POSIX system (file locks)")
    fd = os.open(os.path.join(d, LOCK), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def callers():
    """This process, the ones it was started from, and its process group: `reset . | tail` runs `tail` beside it."""
    out, pid = set(), os.getpid()
    for p in glob.glob("/proc/[0-9]*"):
        try:
            if os.getpgid(int(os.path.basename(p))) == os.getpgrp():
                out.add(int(os.path.basename(p)))
        except OSError:
            pass
    seen = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            with open("/proc/%d/stat" % pid, "rb") as fh:
                pid = int(fh.read().rsplit(b")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return out | seen


def users(d, but=()):
    """Does a process of this user stand in `d`, run a program from it or have a file of it open? Linux only;
    elsewhere: not seen. `but`: process ids that do not count."""
    for p in glob.glob("/proc/[0-9]*"):
        pid = int(os.path.basename(p))
        try:
            if pid in but or os.stat(p).st_uid != os.getuid():
                continue
            if inside(os.readlink(p + "/cwd"), d) or inside(os.readlink(p + "/exe"), d):
                return True
            fds = [] if pid == os.getpid() else os.listdir(p + "/fd")
        except OSError:
            continue
        for n in fds:
            try:
                f = os.readlink("%s/fd/%s" % (p, n))
            except OSError:
                continue
            if inside(f, d) and os.path.basename(f) != LOCK:  # the lock: another run is just looking at it
                return True
    return False


def in_use(m):
    fd = grab(m["dir"])
    if fd is None:
        return True
    os.close(fd)
    return users(m["dir"])


def rmtree(path):
    """Delete a tree without following links. Tests leave read-only and unreadable folders behind: open them first."""
    for _ in range(3):  # a process the command left behind may still be writing
        stack = [path]
        while stack:
            d = stack.pop()
            try:
                st = os.lstat(d)
                if not stat.S_ISDIR(st.st_mode):
                    continue
                if st.st_mode & 0o700 != 0o700:
                    os.chmod(d, 0o700)
                with os.scandir(d) as it:
                    stack.extend(e.path for e in it if e.is_dir(follow_symlinks=False))
            except OSError:
                pass
        # rm and not shutil.rmtree: that one recurses and gives up on a very deep tree
        subprocess.run(["rm", "-rf", "--", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       start_new_session=True)
        if not os.path.lexists(path):
            return True
        time.sleep(0.3)
    return False


def delete(common, m):
    """The only way a copy goes. The marker is read again right here: since `m` was read, a command may have put a
    link or a folder of its own in the copy's place. The marker goes last, so a half-deleted copy stays known."""
    d = m["dir"]
    if not marked(d, m["id"], common):
        say("not deleted: %s does not carry this tool's marker any more" % d)
        return False
    ok = all([rmtree(os.path.join(d, n)) for n in os.listdir(d) if n not in (MARKER, LOCK)])
    if not ok or not rmtree(d):
        say("could not delete %s completely; it stays in `list`" % d)
        return False
    try:
        os.remove(os.path.join(registry(common), m["id"] + ".json"))
    except OSError:
        pass
    return True


def sweep(root, common):
    """Delete `run` copies whose command is gone. Returns (deleted, [(copy, why it stays)])."""
    gone, kept = 0, []
    for m, problem in records(common, prune=True) + lost(root, common):
        if problem or m["kind"] != "run":
            kept.append((m, problem or "made with `new`: whoever made it drops it"))
            continue
        try:
            fd = grab(m["dir"])
            try:
                if fd is None or users(m["dir"]):
                    kept.append((m, "in use"))
                else:
                    gone += delete(common, m)
            finally:
                if fd is not None:
                    os.close(fd)
        except FileNotFoundError:
            pass  # its own run or another sweep was faster
        except Exception as e:  # noqa: BLE001 — one odd copy must not stop every run of the project
            kept.append((m, "%s: %s" % (type(e).__name__, e)))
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
    found = [d for d in glob.glob(os.path.join(glob.escape(claude_temp()), "*", sid, "scratchpad")) if os.path.isdir(d)]
    return os.path.realpath(found[0]) if len(found) == 1 else ""


def copies_root(root):
    """The folder that holds this project's copies (not made here)."""
    asked, pad = os.environ.get("KEEL_COPY_DIR"), scratchpad()
    if pad and not asked:
        return os.path.join(pad, "keel-copies")
    top = os.path.join(os.path.realpath(asked or tempfile.gettempdir()),
                       "keel-copies-%s" % (os.getuid() if hasattr(os, "getuid") else "user"))
    return os.path.join(top, "%s-%s" % (re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(root)),
                                        hashlib.sha256(os.fsencode(root)).hexdigest()[:8]))


def make_root(root, common):
    """copies_root, made: private, outside the project, and not a link somebody else planted in /tmp."""
    d = copies_root(root)
    for live in (root, os.path.dirname(common) if os.path.basename(common) == ".git" else common):
        if inside(d, live):
            raise Fail("%s is inside the project: a copy there loads its old CLAUDE.md on top of the real one (set "
                       "KEEL_COPY_DIR to a folder outside)" % d)
    top = d if os.path.basename(d) == "keel-copies" else os.path.dirname(d)
    os.makedirs(top, mode=0o700, exist_ok=True)
    st = os.lstat(top)
    if not stat.S_ISDIR(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
        raise Fail("%s is not a folder of this user" % top)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def link_targets(root, extra, no_link):
    out = []
    for rel in extra:
        rel = os.path.normpath(rel)
        src = os.path.join(root, rel)
        if not plain(rel):
            raise Fail("--link takes a path inside the project: %s" % rel)
        if not os.path.lexists(src):
            raise Fail("--link %s: no such path" % rel)
        real = os.path.realpath(src)
        name = os.path.relpath(real, root) if inside(real, root) else real
        bad = is_secret(rel) or is_secret(name) or (os.path.isdir(real) and is_secret(name + "/x"))
        for cur, dirs, files in walk(real, follow=True):  # behind inner links too: the command could go there
            bad = bad or any(secret_entry(os.path.join(cur, n), n) for n in dirs + files) \
                or any(is_secret(n + "/x") for n in dirs)
            if bad:
                break
            if STOP["signal"]:
                raise Stopped()
        if bad:
            raise Fail("--link %s: it is or holds a secret file, and those are neither copied nor linked" % rel)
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
            say("not linked, the commit has its own: " + rel)
            continue
        up = os.path.dirname(dst)
        while not os.path.lexists(up):
            up = os.path.dirname(up)
        if not os.path.isdir(up) or os.path.realpath(up) != up:
            say("not linked, %s is a link or a file in this commit: %s" % (os.path.relpath(up, tree), rel))
            continue  # through that link the new one would land outside the copy
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(os.path.realpath(os.path.join(root, rel)), dst)


def snapshot_changes(root, common, tree):
    """The live tree's uncommitted edits, new files and deletions as a commit of the COPY; prints what stays out.
    git reads the live files into the copy's own index and object store, then checks the commit out: this code never
    writes a path itself, so a folder that became a link (or the reverse) cannot lead a write out of the copy."""
    hide = text(git(root, "config", "--path", "core.excludesFile", check=False))
    extra = ["-c", "core.excludesFile=" + hide] if hide else []

    def live(*args, **kw):
        return git(root, *extra, "--git-dir", os.path.join(tree, ".git"), "--work-tree", root, *args, **kw)

    try:
        with open(os.path.join(common, "info", "exclude"), "rb") as fh:
            rules = fh.read()
    except OSError:
        rules = b""
    with open(os.path.join(tree, ".git", "info", "exclude"), "ab") as fh:
        fh.write(rules + b"\n")
    live("read-tree", "HEAD")
    held = [f for f in zlist(live("ls-files", "-z")) if is_secret(f)]
    live("update-index", "--assume-unchanged", "-z", "--stdin", feed=zfeed(held))  # never opened to compare
    for rel in held:
        say("committed version used: %s (a secret name, so the live file was not looked at%s)" % (
            rel, "" if os.path.lexists(os.path.join(root, rel)) else "; it is deleted there"))
    live("update-index", "-q", "--refresh", check=False)
    f = zlist(live("diff-files", "--no-renames", "--name-status", "-z"))
    state = dict(zip(f[1::2], f[0::2]))
    new = zlist(live("ls-files", "-z", "-o", "--exclude-standard"))
    new += [x for x in zlist(git(root, "diff-index", "--cached", "--name-only", "--no-renames", "--diff-filter=A", "-z",
                                 "HEAD")) if x not in state and os.path.lexists(os.path.join(root, x))]
    take, drop = [], [x for x, s in state.items() if s == "D"]
    for rel in sorted({x for x, s in state.items() if s != "D"} | set(new)):
        src = os.path.join(root, rel)
        if rel.endswith("/") or (os.path.isdir(src) and not os.path.islink(src)):
            say("left out: %s (a repository of its own)" % rel)
        elif secret_entry(src, rel):
            say("left out: %s (a secret file)" % rel)
        else:
            take.append(rel)
    n = len(held) + len(set(state) | set(new)) - len(take) - len(drop)
    if n:
        say("the copy has %d file(s) NOT as they are in the live tree, named above" % n)
    live("update-index", "-z", "--force-remove", "--stdin", feed=zfeed(drop))
    live("update-index", "-z", "--add", "--replace", "--stdin", feed=zfeed(take))
    return text(git_in(tree, "-c", "user.name=keel", "-c", "user.email=keel@localhost", "commit-tree", "-p", "HEAD",
                       "-m", "temp-copy: uncommitted changes of the live tree", text(live("write-tree"))))


def editable_install(root, tree, links):
    """A file of the linked venv that puts the LIVE source on sys.path, or ""."""
    for rel in links:
        site = os.path.join(glob.escape(os.path.join(tree, rel)), "lib*", "python*", "site-packages")
        for p in glob.glob(os.path.join(site, "*.pth")) + glob.glob(os.path.join(site, "__editable__*.py")):
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    if root in fh.read():
                        return p
            except OSError:
                pass
    return ""


def make(root, common, a, kind):
    """(copy, its lock)."""
    if a.with_changes and a.base != "HEAD":
        raise Fail("--with-changes describes the live tree, so it goes with HEAD only")
    base = text(git(root, "rev-parse", "--verify", "-q", a.base + "^{commit}", check=False))
    if not base:
        raise Fail("no such commit: %s" % a.base)
    if os.path.basename(root) in (MARKER, LOCK, BASE):
        raise Fail("a project folder cannot be called %s: this tool uses that name" % os.path.basename(root))
    links = link_targets(root, a.link, a.no_link)
    rid = "%s-%s" % (time.strftime("%m%d-%H%M%S"), uuid.uuid4().hex[:6])
    d = os.path.join(make_root(root, common), rid)
    os.mkdir(d, 0o700)
    lock = grab(d)
    m = {"id": rid, "kind": kind, "name": os.path.basename(root), "root": root, "common": common, "base": base,
         "links": links, "made": time.strftime("%Y-%m-%d %H:%M:%S"),
         "session": os.environ.get("CLAUDE_CODE_SESSION_ID", "")}
    try:
        write_json(os.path.join(d, MARKER), m)  # before the clone: a kill in the middle leaves a KNOWN copy
        os.makedirs(registry(common), exist_ok=True)
        write_json(os.path.join(registry(common), rid + ".json"), {"id": rid, "dir": d, "host": host(),
                                                                       "kind": kind})
        m = marked(d, rid, common)
        if not m:
            raise Fail("the copy's own marker cannot be read back: " + d)
        tree = m["tree"]
        git(root, "clone", "-q", "--shared", "--no-checkout", "--template=", root, tree)
        os.makedirs(os.path.join(tree, ".git", "info"), exist_ok=True)
        git_in(tree, "remote", "remove", "origin", check=False)
        for key in ("user.name", "user.email", "core.autocrlf", "core.filemode", "core.symlinks"):
            v = text(git(root, "config", key, check=False))
            if v:
                git_in(tree, "config", key, v)
        git_in(tree, "update-ref", "--no-deref", "HEAD", base)
        if a.with_changes:
            git_in(tree, "update-ref", "--no-deref", "HEAD", snapshot_changes(root, common, tree))
        with open(os.path.join(tree, ".git", "info", "exclude"), "a", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write("".join("\n/%s" % re.sub(r"([\\*?\[ ])", r"\\\1", x) for x in links) + "\n")
        os.rename(os.path.join(tree, ".git"), os.path.join(d, BASE))
        restore(m)
        pth = editable_install(root, tree, links)
        if pth:
            say("WARNING: the linked environment holds an editable install of the LIVE source (%s): code imported "
                "from it is not the copy's. Put the copy first on PYTHONPATH, or use --no-link." % pth)
    except BaseException:
        STOP["signal"], was = 0, STOP["signal"]
        if marked(d, rid, common):
            delete(common, marked(d, rid, common))
        STOP["signal"] = was
        raise
    return m, lock


def restore(m):
    """The copy's tree as it was at the start. Nothing of the old one is read, its .git included: settings, links and
    index marks in there could lead a write to another folder. The tree's own folder stays, a shell may stand in it."""
    tree, base = m["tree"], os.path.join(m["dir"], BASE)
    if os.path.islink(base) or not os.path.isdir(base):
        raise Fail("%s: its starting state is gone; drop it and make a new one" % m["dir"])
    if any(os.path.islink(os.path.join(cur, f)) for cur, _, files in walk(base) for f in files):
        raise Fail("%s holds a link, which git would write through; drop the copy and make a new one" % base)
    if os.path.islink(tree) or not os.path.isdir(tree):
        rmtree(tree)
        os.mkdir(tree)
    os.chmod(tree, 0o755)
    if not all([rmtree(os.path.join(tree, n)) for n in os.listdir(tree)]):
        raise Fail("could not empty %s" % tree)
    shutil.copytree(base, os.path.join(tree, ".git"), symlinks=True)
    git_in(tree, "reset", "-q", "--hard", "HEAD")
    make_links(m["root"], tree, m["links"])


# ------------------------------------------------------------------ commands
def cmd_run(root, common, a):
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        raise Fail("nothing to run: temp-copy.py run -- <command>")
    m, lock = make(root, common, a, "run")
    try:
        env = dict(clean_env(), KEEL_COPY=m["tree"], KEEL_SOURCE=root, PWD=m["tree"])
        env.pop("OLDPWD", None)  # $PWD in a Makefile or a script would be the live tree
        if env.get("CLAUDE_PROJECT_DIR"):
            env["CLAUDE_PROJECT_DIR"] = m["tree"]
        if env.get("PYTHONPATH"):  # an absolute path into the live tree would import the live code
            env["PYTHONPATH"] = os.pathsep.join(m["tree"] + p[len(root):] if inside(p, root) else p
                                                for p in env["PYTHONPATH"].split(os.pathsep))
        try:
            child = subprocess.Popen(cmd, cwd=m["tree"], env=env, pass_fds=(lock,))
        except (OSError, ValueError) as e:
            raise Fail("cannot run %s: %s" % (cmd[0], e))
        since = sent = 0.0
        while True:
            try:
                rc = child.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if not STOP["signal"]:
                    continue
                now = time.monotonic()
                since = since or now
                # Ctrl-C in a terminal reaches the command by itself: a second one at once would cut its cleanup
                if not sent and (STOP["signal"] != signal.SIGINT or now - since > 1):
                    child.send_signal(STOP["signal"])
                    sent = now
                if now - since > STOP_S:
                    child.kill()
        return 128 + STOP["signal"] if STOP["signal"] else 128 - rc if rc < 0 else rc
    finally:
        STOP["signal"] = 0
        os.close(lock)
        try:
            finish(common, m)
        except Exception as e:  # noqa: BLE001 — the command's exit code is what the caller asked for
            say("could not delete %s: %s: %s" % (m["dir"], type(e).__name__, e))


def finish(common, m):
    """Delete the copy of a command that has ended; what it left running gets 2 s to end too."""
    end = time.monotonic() + 2
    while True:
        if os.path.lexists(m["dir"]) and not marked(m["dir"], m["id"], common):
            say("nothing deleted, the marker is gone or the folder is another one: %s" % m["dir"])
            return
        try:
            fd = grab(m["dir"])
        except FileNotFoundError:
            break  # the command deleted it, or the sweep of another run was faster
        try:
            if fd is not None and not users(m["dir"]):
                delete(common, m)
                return
        finally:
            if fd is not None:
                os.close(fd)
        if time.monotonic() > end:
            say("a process the command started still uses %s: the copy stays until it ends, then the next run or "
                "`sweep` deletes it" % m["dir"])
            return
        time.sleep(0.1)
    try:
        os.remove(os.path.join(registry(common), m["id"] + ".json"))
    except OSError:
        pass


def cmd_new(root, common, a):
    m, lock = make(root, common, a, "new")
    os.close(lock)
    print(m["tree"])
    return 0


def owned(root, common, a):
    m = find(root, common, a.copy)
    if not a.force:
        if m.get("session") != os.environ.get("CLAUDE_CODE_SESSION_ID", ""):
            raise Fail("made by another session (%s); --force only when its owner agrees"
                       % (m.get("session") or "none"))
        fd = grab(m["dir"])
        if fd is None:
            raise Fail("a command still runs in it (--force to go on)")
        os.close(fd)
    return m


def cmd_reset(root, common, a):
    m = owned(root, common, a)
    if users(m["dir"], but=callers()) and not a.force:  # the shell that calls this may well stand in it
        raise Fail("a process still stands in it or has a file of it open (--force to go on)")
    os.chdir(m["dir"])  # the caller may stand in a folder that goes away now
    restore(m)
    return 0


def cmd_drop(root, common, a):
    if inside(os.path.realpath(os.getcwd()), find(root, common, a.copy)["dir"]):
        raise Fail("this shell stands inside the copy: cd out of it first")
    m = owned(root, common, a)
    if users(m["dir"]) and not a.force:
        raise Fail("a process still stands in it or has a file of it open (--force to go on)")
    readers = [who for p, who in borrowed(root, common, 2.0).items()
               if inside(p, m["dir"]) and not inside(who, m["dir"])]
    if readers and not a.force:
        raise Fail("%s reads its git history and breaks without it (--force to go on)" % readers[0])
    return 0 if delete(common, m) else TOOL_FAILED


def cmd_sweep(root, common, a):
    gone, kept = sweep(root, common)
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
        if not os.path.isfile(p):  # a pipe would block the reader
            return ""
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


def temp_roots():
    return sorted({os.path.realpath(tempfile.gettempdir()), os.path.realpath("/tmp")})


def named_in_temp(root):
    """This user's folders directly under the temp folder whose NAME holds the project's name as whole words."""
    words = [w for w in re.split(r"[^a-z0-9]+", os.path.basename(root).lower()) if w]
    if sum(map(len, words)) < 4:
        return []  # "app" would match everybody
    pat = re.compile(r"(^|[^a-z0-9])" + r"[^a-z0-9]*".join(map(re.escape, words)) + r"([^a-z0-9]|$)")
    out = []
    for tmp in temp_roots():
        for d in subdirs(tmp):
            try:
                mine = not hasattr(os, "getuid") or os.lstat(d).st_uid == os.getuid()
            except OSError:
                continue
            if mine and pat.search(os.path.basename(d).lower()) and not inside(root, d) \
                    and os.path.basename(d) != os.path.basename(claude_temp()):
                out.append(d)
    return out


def worktrees_in_temp(root, common):
    out = []
    for p in glob.glob(os.path.join(common, "worktrees", "*", "gitdir")):
        d = os.path.realpath(os.path.dirname(first_line(p)))
        if any(inside(d, t) for t in temp_roots()) and d != root and os.path.isdir(d):
            out.append(d)
    return out


def first_commit(root, common, fresh):
    """The repo's first commit, kept in a file: git walks the whole history for it, seconds in a big repo."""
    p = os.path.join(common, "keel", "first-commit")
    have = "" if fresh else first_line(p)
    if have == "slow":
        return have
    if re.match(r"[0-9a-f]{40,64}\Z", have) and git(root, "cat-file", "-e", have, check=False) is not None:
        return have

    def keep(what):
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="ascii") as fh:
                fh.write(what + "\n")
        except OSError:
            pass

    if not fresh:
        keep("slow")  # a session start may be cut off in the next line; the ones after it then go without
    have = (text(git(root, "rev-list", "--max-parents=0", "HEAD", check=False)).split() or [""])[-1]
    keep(have)
    return have


def beside(root, common, names, end, fresh):
    """Copies in the folder that holds the repo. Projects made from one template share their file names, so names
    alone prove nothing here: the first commit does, or the title of CLAUDE.md on top of the names."""
    first = first_commit(root, common, fresh)
    if not first or not names:
        return [], True  # nothing committed yet, so nothing can be a copy of it
    title, out = first_line(os.path.join(root, "CLAUDE.md")), []
    for d in subdirs(os.path.dirname(root)):
        if inside(root, os.path.realpath(d)) or inside(common, os.path.realpath(d)):
            continue  # seen from a linked worktree, the main repo lies beside it
        if time.monotonic() > end:
            return out, False
        if os.path.lexists(os.path.join(d, ".git")):
            if first != "slow" and git_in(d, "cat-file", "-e", first, check=False) is not None:
                out.append(d)
        elif title and first_line(os.path.join(d, "CLAUDE.md")) == title \
                and 2 * len(names.intersection(os.listdir(d))) >= len(names):
            out.append(d)
    return out, first != "slow"


def outside(root, common, budget, fresh=False):
    """([(folder, where it was found)], complete?) — folders of this project outside its tree and not ours."""
    names = set(zlist(git(root, "ls-tree", "-z", "--name-only", "HEAD", check=False)))
    end = time.monotonic() + budget
    ses, ok1 = in_sessions(root, names, end) if len(names) > 1 else ([], True)
    near, ok2 = beside(root, common, names, end, fresh)
    ours = {m["dir"] for m, _ in records(common) if m["dir"]}
    ours |= {m["dir"] for m, _ in lost(root, common)}
    tool = os.path.join(os.path.realpath(tempfile.gettempdir()), "keel-copies-")
    odd = [d for d in subdirs(copies_root(root)) if d not in ours]  # a late write after the delete, a lost marker
    out, known = [], set(ours)
    for where, ds in (("session temp folder", ses), ("temp folder, by name", named_in_temp(root)),
                      ("git worktree", worktrees_in_temp(root, common)), ("beside the repo", near),
                      ("made with this tool, marker lost", odd)):
        for d in ds:
            up = d  # d or a folder above it already listed? (a set: thousands of copies are real)
            while up not in known and os.path.dirname(up) != up:
                up = os.path.dirname(up)
            if up in known or inside(common, d) or (d.startswith(tool) and d not in odd):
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
                try:
                    os.kill(int(j["pid"]), 0)
                except ProcessLookupError:
                    continue
                except OSError:
                    pass  # alive, but somebody else's
                out.add(j["sessionId"])
    return out if seen else None


def maker(root, d, live, agents):
    """Who made a folder, from the session id in its path. Unknown stays unknown."""
    rel = os.path.relpath(d, session_temp(root)).split(os.sep)
    if rel[0] == ".." or len(rel) < 2 or not re.match(r"[0-9a-f]{8}-", rel[0]):
        return "maker unknown"
    return session_name(rel[0], live, agents)


def session_name(sid, live, agents):
    if not sid:
        return "maker unknown"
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
                if k.strip() in out and re.match(r"\d+(\.\d+)?\Z", v.strip()):
                    out[k.strip()] = float(v)
    except OSError:
        pass
    return out


def cmd_list(root, common, a):
    known = Known(root, common) if a.check else None
    live, agents, rows = live_sessions(), agent_names(root), []
    end = time.monotonic() + (600.0 if a.all else LIST_SIZE_S)

    def when(new):
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(new)) if new else "unknown"

    found, all_seen = outside(root, common, 30.0, fresh=True)
    recs, total, exact = records(common) + lost(root, common), 0, True
    have = {m["dir"] for m, _ in recs}
    stray = {m["dir"]: m for m in (copy_of(d, common) for d, _ in found) if m}  # no record, in another session's folder
    recs += [(m, "") for d, m in sorted(stray.items()) if d not in have]
    found = [(d, where) for d, where in found if not copy_of(d, common)]
    print("Made with this tool: %d" % len(recs))
    for m, problem in recs:
        if problem:
            print("  %s · %s" % (m["tree"], problem))
            continue
        n, new, ok = disk_use([m["dir"]], max(0.0, end - time.monotonic()))
        try:
            busy = in_use(m)
        except FileNotFoundError:
            print("  %s · deleted a moment ago" % m["tree"])
            continue
        total, exact = total + n, exact and ok
        print("  %s · %s · %s · made %s, last change %s · %s · %s%s" % (
            m["tree"], m["kind"], size(n, ok), m.get("made"), when(new),
            session_name(m.get("session") or "", live, agents), "in use" if busy else "nothing uses it",
            " · " + verdict(check_copy(m, known), m["dir"]) if a.check else ""))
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
    for n, new, ok, d, where, who in shown:
        print("  %s · %s · last change %s · %s%s" % (d, size(n, ok), when(new), who,
                                                      " · " + verdict(check_one(d, known), d) if a.check else ""))
    if len(shown) < len(rows):
        print("  … %d more (--all)" % (len(rows) - len(shown)))
    loose = [d for d in subdirs(claude_temp()) if not os.path.basename(d).startswith("-")]
    if loose:
        n, _, ok = disk_use(loose, 5.0)
        print("In %s: %d folder(s) that name no project, %s — maker unknown, never delete them from here" % (
            claude_temp(), len(loose), size(n, ok)))
    print("Total: %s; %s" % (size(total + sum(x[0] for x in rows), exact and all_seen and all(x[2] for x in rows)),
                             disk_full(tempfile.gettempdir())))
    return 0


def verdict(bad, d):
    if not bad:
        return "every file is in a commit"
    return "KEEP OR LOOK: %d finding(s), e.g. %s" % (len(bad), bad[0].replace(d + os.sep, ""))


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
          "limits COPIES=%g, COPY_GB=%g in .claude/keel-caps). Whoever makes a copy deletes it: make new ones with "
          "`python3 .claude/temp-copy.py run -- <command>`, which deletes its own, and clear the old ones with "
          "/keel-tidy step 5 (list, check, delete after approval; never another session's unasked)."
          % (least, n, size(used, sized and complete), disk_full(tempfile.gettempdir()), least, mine,
             lim["COPIES"], lim["COPY_GB"]))
    return 0


# ------------------------------------------------------------------ check a copy before it is deleted
def own_objects(git_dir):
    """Ids in this repository's OWN object store: neither refs nor a broken HEAD decide what is looked at, and what
    it borrows from another store is not counted. None = cannot be read."""
    out, store = set(), os.path.join(git_dir, "objects")
    if not os.path.isdir(store):
        return None
    for d in subdirs(store):
        x = os.path.basename(d)
        if re.match(r"[0-9a-f]{2}\Z", x):
            out.update(x + n for n in os.listdir(d) if re.match(r"[0-9a-f]{38,62}\Z", n))
    for idx in glob.glob(os.path.join(glob.escape(store), "pack", "*.idx")):
        with open(idx, "rb") as fh:
            r = subprocess.run(["git", "show-index"], stdin=fh, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               env=clean_env())
        if r.returncode:
            return None
        out.update(line.split()[1] for line in r.stdout.decode("ascii").splitlines())
    return out


def borrows(git_dir):
    """Folders whose object store this repository needs."""
    try:
        with open(os.path.join(git_dir, "objects", "info", "alternates"), encoding="utf-8",
                  errors="surrogateescape") as fh:
            return [os.path.realpath(os.path.join(git_dir, "objects", x)) for x in fh.read().split("\n") if x]
    except OSError:
        return []


def borrowed(root, common, budget):
    """{folder whose object store is read by somebody: who}, as far as `list` knows the readers."""
    out = {p: "THE LIVE REPO" for p in borrows(common)}
    # all folders beside the repo, and beside the main one when this is a worktree: a reader need not be a copy
    near = subdirs(os.path.dirname(root)) + subdirs(os.path.dirname(os.path.dirname(common)))
    for d in near + [x for x, _ in outside(root, common, budget)[0]] \
            + [m["tree"] for m, bad in records(common) if not bad]:
        for p in borrows(os.path.join(d, ".git")):
            out.setdefault(p, d)
    return out


class Known:
    """What the live repo keeps. "In git" means reachable from one of its refs or its HEAD: a loose object without a
    commit is something `git gc` may remove, and another worktree's HEAD goes away with that worktree."""

    def __init__(self, root, common):
        self.root, self.common = root, common
        out = git(root, "rev-list", "--objects", "--single-worktree", "--all", "HEAD")
        self.ids = {x[:x.find(b" ")] if b" " in x else x for x in out.split(b"\n") if x}
        self.ids = {x.decode("ascii") for x in self.ids}
        self.algo = "sha256" if self.ids and len(next(iter(self.ids))) == 64 else "sha1"
        self.store = own_objects(common) or set()
        self.needed = borrowed(root, common, 10.0)
        self.named = {}


def mentions(root, start):
    """[(file, text)] for every place in the live tree's reports and prose where the path `start` begins; the text
    runs to the end of the line or the next quote. Files with a secret name are not opened."""
    def files(*args):
        return zlist(git(root, "ls-files", "-z", "-c", "-o", *args, check=False))

    out = set()
    prose = [f for f in files("--exclude-standard") if f.lower().endswith((".md", ".txt", ".json", ".html", ".csv"))]
    for f in sorted(set(prose + files("--", "reports", "docs"))):
        p = os.path.join(root, f)
        if secret_entry(p, f) or not os.path.isfile(p):
            continue
        try:
            with open(p, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as body:
                at = body.find(start)
                while at >= 0:
                    out.add((f, re.split(rb"[\n\"]", body[at:at + 1024], 1)[0]))
                    at = body.find(start, at + 1)
        except (OSError, ValueError):  # ValueError: an empty file
            pass
    return out


def object_id(path, algo):
    h = hashlib.new(algo)
    if os.path.islink(path):
        body = os.fsencode(os.readlink(path))
        h.update(b"blob %d\0" % len(body) + body)
        return h.hexdigest()
    with open(path, "rb") as fh:
        h.update(b"blob %d\0" % os.fstat(fh.fileno()).st_size)
        for part in iter(lambda: fh.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def same_file(a, b):
    try:
        if not os.path.isfile(a) or not os.path.isfile(b) or os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as x, open(b, "rb") as y:
            return x.read() == y.read()
    except OSError:
        return False


def git_extras(g, compare):
    """Files in a .git folder that git does not make in everyday work: LFS objects, notes, rules, an unfinished
    rebase or merge. One that also lies in a folder of `compare` with the same content is not lost."""
    out = []
    for cur, dirs, files in walk(g):
        if cur == g:
            dirs[:] = [x for x in dirs if x not in GIT_USUAL]
            files = [x for x in files if x not in GIT_USUAL]
        for f in files:
            p = os.path.join(cur, f)
            rel = os.path.relpath(p, g)
            if rel == os.path.join("info", "refs") or any(same_file(p, os.path.join(c, rel)) for c in compare):
                continue
            if rel == os.path.join("info", "exclude"):
                with open(p, "rb") as fh:
                    if not [x for x in fh.read().split(b"\n") if x.strip() and not x.startswith(b"#")]:
                        continue  # git's own template
            out.append(p)
    return out


def check_git(d, known, base=""):
    """What only this folder's own .git holds."""
    g, out = os.path.join(d, ".git"), []
    linked = os.path.isfile(g)
    if linked:
        # a worktree: its files are looked at above; its HEAD and the HEAD's log vanish with it
        head = git_in(d, "rev-parse", "--verify", "-q", "HEAD", check=False)
        log = git_in(d, "log", "-g", "--format=%H", "HEAD", check=False)
        if head is None:
            out.append("ITS GIT HISTORY CANNOT BE READ " + d)
        n = len({x for x in text(head).split() + text(log).split() if x not in known.ids})
    else:
        refs = git_in(d, "rev-list", "--all", "--reflog", check=False)
        own = own_objects(g)
        if refs is None or own is None:
            out.append("ITS GIT HISTORY CANNOT BE READ " + d)
        only = {x for x in own or () if x not in known.ids and x not in known.store}
        n = len(only | {x for x in text(refs).split() if x not in known.ids})
        if subdirs(os.path.join(g, "worktrees")):
            out.append("GIT WORKTREES HANG ON IT " + d)
        for h in sorted(glob.glob(os.path.join(glob.escape(g), "hooks", "*"))):
            if not h.endswith(".sample") and not same_file(h, os.path.join(known.common, "hooks", os.path.basename(h))):
                out.append("A GIT HOOK OF ITS OWN " + h)
    own_dir = text(git_in(d, "rev-parse", "--absolute-git-dir", check=False)) if linked else g
    if own_dir and subdirs(os.path.join(own_dir, "modules")):
        out.append("SUBMODULE HISTORY (look at it by hand) " + os.path.join(own_dir, "modules"))
    more = git_extras(own_dir, [known.common] + [base] * bool(base)) if own_dir else []
    if more:
        out.append("%d FILE(S) OF ITS OWN IN .git (rules, LFS, an unfinished rebase …), e.g. %s" % (len(more), more[0]))
    if n:
        out.append("%d COMMIT(S) OR OBJECT(S) ONLY IN ITS OWN HISTORY %s" % (n, d))
    staged = git_in(d, "ls-files", "-s", "-z", check=False)
    if staged is None:
        out.append("ITS INDEX CANNOT BE READ " + d)
    n = len([x for x in zlist(staged) if x.split()[0] != "160000" and x.split()[1] not in known.ids])
    if n:
        out.append("%d STAGED FILE(S) IN NO COMMIT %s" % (n, d))
    return out


def check_files(d, known, skip=()):
    """Files below `d` that no commit of the live repo holds. `skip`: names at the top."""
    out = []
    for cur, dirs, files in walk(d, onerror=lambda e: out.append("NOT READABLE %s" % e.filename)):
        if cur == d:
            dirs[:], files = [x for x in dirs if x not in skip], [x for x in files if x not in skip]
        elif os.path.lexists(os.path.join(cur, ".git")):
            out.append("NESTED REPOSITORY (look at its history by hand) " + cur)
        dirs[:] = sorted((x for x in dirs if x not in CACHE_DIRS and x not in LINK_DIRS and x != ".git"), reverse=True)
        for f in sorted(files):
            p = os.path.join(cur, f)
            if f == ".git" or f.endswith((".pyc", ".pyo")) or (f in LINK_DIRS and os.path.islink(p)):
                continue
            if is_secret(os.path.relpath(p, d)):
                out.append("SECRET FILE (not opened) " + p)
                continue
            try:
                mode = os.lstat(p).st_mode
                if (stat.S_ISREG(mode) or stat.S_ISLNK(mode)) and object_id(p, known.algo) not in known.ids:
                    out.append("IN NO COMMIT " + p)
            except OSError:
                out.append("NOT READABLE " + p)
    return out


def cited_in(d, known):
    """Files of the live tree that name `d`. They are read once for all folders with the same beginning."""
    want = os.fsencode(d)
    start = b"/".join(want.split(b"/")[:3])
    if start not in known.named:
        known.named[start] = mentions(known.root, start)
    return sorted({f for f, line in known.named[start]
                   if line.startswith(want) and not re.match(rb"[A-Za-z0-9_-]", line[len(want):])})


def check_one(d, known, base=""):
    """Lines on everything that would be lost with this folder."""
    if inside(known.root, d) or inside(known.common, d):
        return ["IT IS OR HOLDS THE LIVE PROJECT " + d]
    out = ["%s NEEDS ITS GIT HISTORY %s" % (who, d) for p, who in sorted(known.needed.items())
           if inside(p, d) and not inside(who, d)]
    out += check_files(d, known)
    if os.path.lexists(os.path.join(d, ".git")):
        out += check_git(d, known, base)
    return out + ["NAMED AS EVIDENCE in %s: %s" % (f, d) for f in cited_in(d, known)]


def check_copy(m, known):
    """The same for a copy of this tool: `drop` deletes its whole folder, so what lies beside the tree counts too."""
    own = os.path.join(m["dir"], ".git")
    beside = ["A REPOSITORY BESIDE ITS TREE (look at its history by hand) " + own] if os.path.lexists(own) else []
    if os.path.islink(m["tree"]) or not os.path.isdir(m["tree"]):
        return beside + ["ITS TREE IS GONE OR A LINK " + m["tree"]] + check_files(m["dir"], known, (MARKER, LOCK, BASE))
    named = set(cited_in(m["dir"], known)) - set(cited_in(m["tree"], known))
    beside += ["NAMED AS EVIDENCE in %s: %s" % (f, m["dir"]) for f in sorted(named)]
    return beside + check_one(m["tree"], known, os.path.join(m["dir"], BASE)) \
        + check_files(m["dir"], known, (MARKER, LOCK, BASE, m["name"]))


def cmd_check(root, common, a):
    folders = [os.path.realpath(x) for x in a.folder]
    for given, d in zip(a.folder, folders):
        if not os.path.isdir(d):
            raise Fail("not a folder: %s" % given)
    known, bad = Known(root, common), False
    for d in folders:
        m = copy_of(d, common)
        for line in check_copy(m, known) if m else check_one(d, known):
            bad = True
            print(line)
    return 1 if bad else 0


class Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse would exit with 2, which reads like a test runner's verdict
        self.print_usage(sys.stderr)
        raise Fail(message)


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="surrogateescape")  # file names need not be UTF-8
    if argv[:1] == ["--hook"]:
        if hasattr(signal, "setitimer"):  # whatever blocks or crawls: a session start does not wait for it
            signal.signal(signal.SIGALRM, lambda _num, _frame: os._exit(0))
            signal.setitimer(signal.ITIMER_REAL, HOOK_CUT_S)
        try:
            root, common = repo_of(os.environ.get("CLAUDE_PROJECT_DIR") or ".")
            return cmd_hook(root, common, argv[1] if len(argv) > 1 else "")
        except Exception:  # noqa: BLE001 — a session start never fails over this
            return 0
    ap = Parser(prog="temp-copy.py", description=__doc__.split("\n\n")[0], epilog="Full text: the top of this file.")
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
        p.add_argument("--force", action="store_true")
    p = sub.add_parser("list")
    p.add_argument("--all", action="store_true")
    p.add_argument("--check", action="store_true")
    sub.add_parser("sweep")
    p = sub.add_parser("check")
    p.add_argument("folder", nargs="+")
    try:
        a = ap.parse_args(argv)
        root, common = repo_of(".")
        up = os.path.dirname(root)
        here = marked(up, os.path.basename(up), read_json(os.path.join(up, MARKER)).get("common") or "")
        if here:  # called from inside a copy
            if a.cmd in ("run", "new"):
                raise Fail("this is a temporary copy itself; make another one from the live project: %s" % here["root"])
            root, common = here["root"], here["common"]
            if not os.path.isdir(common):
                raise Fail("the project this copy was made from is gone: %s" % root)
        if a.cmd in ("run", "new"):
            # The handler only notes the signal. git() and the wait in cmd_run look at it: none falls between two steps
            for s in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):
                if signal.getsignal(getattr(signal, s)) != signal.SIG_IGN:  # nohup
                    signal.signal(getattr(signal, s), lambda num, _frame: STOP.update(signal=num))
            sweep(root, common)
        return {"run": cmd_run, "new": cmd_new, "reset": cmd_reset, "drop": cmd_drop, "list": cmd_list,
                "sweep": cmd_sweep, "check": cmd_check}[a.cmd](root, common, a)
    except Stopped:  # while the copy was being made; it is deleted again
        return 128 + STOP["signal"]
    except Fail as e:
        say(str(e))
    except Exception as e:  # noqa: BLE001 — a crash must not look like the command's own exit code
        say("%s: %s" % (type(e).__name__, e))
    return TOOL_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

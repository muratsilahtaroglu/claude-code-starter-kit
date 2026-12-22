#!/usr/bin/env python3
"""test-receipt.py — run a test selection ONCE; let review READ that run instead of repeating it.

Measured on two field projects: re-running the deliverer's own suite at review/GO caught 0
defects, while it was the dominant cost (one item ran its suite 3-5x, ~2.5 h). The defects were
caught by independent PROBES on unseen inputs and by the full suite at the gate. A written "run it
once" rule had already drifted back to 3-5x, so this is a mechanism, not a rule.

  run    Run pytest FRESH (always — this is also the gate). Log to reports/tests/<date>/<time>-pytest.log
         with a trailer the WRAPPER writes (rc · counts from junit · duration — never parsed from
         pytest's own output, so `-q`/`-qq` can't blank it), and write a receipt keyed by
         INPUT fingerprint + ENV fingerprint + the full pytest command + network mode. The DEFAULT
         selection skips the kit's own tests (test_keel_*) while the tooling they test is unchanged
         since their green run (`--kit always` / `make test KIT=1` forces them — see "kit tests").
  check  RECOMPUTE both fingerprints from the tree in front of you and print REUSE (exit 0: names the
         green receipt + its log) or RUN (exit 1: says what differs). The receipt's verdict is only
         believed when the log it names still ends with the wrapper's GREEN trailer for that receipt.
  waive  Record an owner waiver ("ship without tests"); check/status show it until a fresh green run
         of the gate selection settles it.
  status Open waivers + the newest receipts.

WHAT A RECEIPT IS KEYED BY — three layers:
  1. INPUT fingerprint: content of every file `git ls-files -c -o --exclude-standard` lists under the
     test-relevant paths (tracked AND untracked-not-ignored, so uncommitted edits — and NEW test
     files — count), plus the paths the command names. Default: src/ tests/ +config/ requirements/
     pyproject.toml setup.cfg pytest.ini tox.ini conftest.py .env.example; a project lists its own in
     `.claude/keel-test-inputs` (one git pathspec per line; `!path` excludes; `+path` ALSO takes
     git-IGNORED files under it, e.g. config/local.yaml). Scratch, reports and data stay OUT here.
  2. READ SET: what the run actually read, recorded by the `keel_readset` plugin (an audit hook on
     `open` + every imported module's source + folders listed while tests ran). `check` re-hashes
     exactly those files. This is the layer that covers the OPEN class — flat layouts, `pythonpath`
     settings, editable installs, helpers one package up, data read by path — which no input list
     can enumerate (three adversarial rounds kept finding the next unlisted path). Not seen: reads
     by subprocesses, stdlib/site-packages (covered by 3).
  3. ENV fingerprint (secret-less): keys in .env.example + ENV + pytest/python knobs
     (PYTEST_ADDOPTS, PYTHONPATH, …) + $KEEL_TEST_ENV_KEYS — secret-named keys as unset/empty/set,
     others as a short hash with any `user:pass@` stripped; `.env` and secret-named files as a
     salted HMAC of their content (read in memory; the value is never stored or printed; the
     salt is a random 0600 key in git-common-dir/keel, shared by the repo's worktrees, so an
     identical .env copy in another worktree keys alike); the full pytest command; the interpreter (venv path kept, the
     worktree root written as `<root>` so worktrees LINKING one venv key alike; the venv's real
     location stays in, so trees each holding their own prefix key apart) and its
     installed distributions incl. the user site. An interpreter hidden behind a wrapper
     (poetry/uv run, a `#!/bin/sh` script) cannot be identified → `check` refuses to reuse.

Trust model: a receipt is evidence written by the wrapper, cross-checked against its log — not a
signature. A deliberate forgery of both is out of scope (that is misconduct, not drift).
Tests that read data OUTSIDE everything above (via a subprocess, a remote store) cannot be covered:
mark them `@pytest.mark.external_input`; `check` names them and the command — the reviewer runs them.
Receipts live in the git COMMON dir (shared by every worktree of the repo), never in the tree.
So a review reads a lane's receipt only from a tree of the SAME repo: build lane/review trees with
`git worktree add` — a `git archive` + `git init` copy is another repo with an empty store (RUN).
The env layer is keyed as the gate saw it: a key set EMPTY (`CH_API_KEY=`) is not an UNSET one —
run `check` through the same Makefile/env as the gate, or it says "environment differs".

FROZEN runs (`run --frozen`, `KEEL_TEST_FROZEN=1`, `make test FROZEN=1`) — for team repos, where
other sessions edit the tree during a long gate run and every receipt came out "INPUTS CHANGED
DURING THE RUN" (field: 13k tests, 19 min, never reusable). The run happens in a throwaway git
worktree at HEAD with the working tree's uncommitted edits + untracked files copied in; git-IGNORED
entries (.venv, .env, data) are symlinked to the live ones, except `+` input paths, which are copied.
An untracked NESTED repo (git lists it as one `dir/` entry) is linked too — a real dir of links,
`.git` included — never copied (field: ~20 such trees of ~13k files each); it keys as the live repo
(so a mid-run edit THERE still marks the run changed — no isolation for nested repos), and what a
run creates at its top level (__pycache__, a new file) lands in the throwaway mirror.
The receipt is keyed by what that frozen copy held, so `check` in the live tree says REUSE exactly
when the live tree still equals it. The frozen tree holds the live BYTES (copied, not checked out —
eol/LFS filters and assume-unchanged edits would differ) and the live INDEX (staged rm/mv/add).
Limits: absolute paths into the live tree (an editable install's .pth, an absolute selection) are
read LIVE — mid-run edits there still mark the receipt changed, they never make it wrong; a
SUBMODULE is copied without its git link, so its fingerprint differs and a frozen receipt of a
repo with submodules is never reused (fails closed — run those without --frozen); a tracked
RELATIVE symlink pointing outside the repo dangles in the frozen tree (the run goes red — fails
closed); an UNREADABLE tracked file or ignored dir stops --frozen before anything runs; empty
untracked dirs are not carried over (git lists none) — a test listing one sees it absent, and the
read set records that, so the live dir never reuses that run. Not throwaway: git-IGNORED entries
and nested repos' contents are LINKS to the live ones, so a test writing there writes the live tree, as without --frozen.
Python 3.8 compatible, stdlib only.
"""
import argparse
import datetime as _dt
import fnmatch
import glob
import hashlib
import hmac
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET  # noqa: S405 — parses the junit file pytest just wrote, locally

VERSION = 2
DEFAULT_INPUTS = ["src", "tests", "+config", "requirements", "pyproject.toml", "setup.cfg",
                  "pytest.ini", "tox.ini", "conftest.py", ".env.example"]
DEFAULT_SELECTION = ["tests"]
BUILTIN_ENV = ["ENV", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
               "PYTHONPATH", "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE", "PYTHONWARNINGS",
               "PYTHONSAFEPATH", "PYTHONUTF8", "VIRTUAL_ENV", "CONDA_PREFIX", "TZ", "LANG", "LC_ALL"]
SECRET_TOKENS = {"KEY", "APIKEY", "SECRETKEY", "ACCESSKEY", "PRIVATEKEY", "TOKEN", "SECRET",
                 "SECRETS", "PASSWORD", "PASSWD", "PASS", "PWD", "PW", "CREDENTIAL", "CREDENTIALS",
                 "PRIVATE", "COOKIE", "DSN", "SALT", "PASSPHRASE"}
SECRET_FILE = re.compile(r"(^|[._-])(env|secrets?|credentials?|passw(or)?d|token|private)([._-]|$)"
                         r"|\.(key|pem|p12|pfx)$", re.I)
NOISE_ARG = re.compile(r"^(-q+|-v+|-s|--tb=.*|--color=.*|--durations(=.*)?|--durations-min=.*|"
                       r"-r[a-zA-Z]*|--no-header|--capture=.*|-x|--exitfirst)$")
USERINFO = re.compile(r"(//)[^/@\s]*@")
CACHE_DIRS = ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis", ".keel")
KEEP_RECEIPTS = 300
KEEP_READSETS = 50  # a read set can be MBs on a big repo; older receipts simply stop being reusable
EXTERNAL_MARK = "external_input"
TRAILER = "# keel-receipt:"


def say(text=""):
    """Write UTF-8 bytes whatever the terminal's encoding — an ASCII stdout must not turn a green
    gate into exit 1 (field: PYTHONIOENCODING=ascii + a `·` in the trailer)."""
    buf = getattr(sys.stdout, "buffer", None)
    if buf is None:
        sys.stdout.write(text + "\n")
    else:
        buf.write((text + "\n").encode("utf-8", "replace"))
        buf.flush()


# ---------------------------------------------------------------- git + paths
_GIT_ENV = {k: v for k, v in os.environ.items()  # a git HOOK exports these: they would pin every
            if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}  # `-C dir` to one repo


def _git_bytes(root, *args):
    try:
        out = subprocess.run(["git", "-C", root] + list(args), stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, check=True, env=_GIT_ENV)
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout


def _git(root, *args):
    out = _git_bytes(root, *args)
    return None if out is None else out.decode("utf-8", "replace")


def repo_root(start="."):
    top = _git(start, "rev-parse", "--show-toplevel")
    return top.strip() if top else os.path.abspath(start)


def store_dir(root):
    common = _git(root, "rev-parse", "--git-common-dir")
    if common:
        common = common.strip()
        if not os.path.isabs(common):
            common = os.path.join(root, common)
        return os.path.join(common, "keel", "test-receipts")
    return os.path.join(root, ".keel", "test-receipts")


_SALTS = {}
SALT_GRACE_S = 5  # a short salt younger than this may still be being written by a concurrent run
SALT_LOCK_S = 5
_EPHEMERAL = os.urandom(32)  # stand-in when no salt is usable: consistent within ONE process only


def _salt_lock(p):
    """An exclusive lock beside the salt (released by closing the fd). None = go on without it: no fcntl,
    a filesystem that cannot lock, or a holder that did not let go within SALT_LOCK_S."""
    try:
        import fcntl
        fd = os.open(p + ".lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except (ImportError, OSError):
        return None
    end = time.time() + SALT_LOCK_S
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.time() < end:
                time.sleep(0.02)
                continue
        except OSError:
            pass
        os.close(fd)
        return None


def _salt(root):
    """A random per-repo key, 0600, in the shared store's parent (git-common-dir/keel): every
    worktree of the repo uses the same one, nothing outside this machine ever sees it. Created
    only by O_EXCL (never through a link); a salt left short by a crash is moved aside by ONE
    rename (a single racer wins) so the next creator is again the only one. When no salt is
    usable, a per-process key: run-internal comparisons hold, nothing matches across runs → RUN.
    The check and the rename happen under one lock: without it a racer whose check was already done
    moved the FRESH salt aside (seen once in ~25 loaded runs, 2026-12-22). Without the lock (Windows,
    a filesystem that cannot lock, a holder stuck for SALT_LOCK_S) that window stays — the cost is one spurious RUN, never a false REUSE (tokens under different
    keys never match)."""
    d = os.path.dirname(store_dir(root))
    p = os.path.join(d, "secret-salt")
    if p in _SALTS:
        return _SALTS[p]
    k, why = None, ""
    try:
        for _ in range(60):
            try:
                fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
            except FileNotFoundError:
                os.makedirs(d, exist_ok=True)
                try:
                    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                except FileExistsError:
                    continue  # another run created it a moment ago — read theirs
                with os.fdopen(fd, "wb") as fh:
                    k = os.urandom(32)
                    fh.write(k)
                break
            with os.fdopen(fd, "rb") as fh:
                got = fh.read(64)
                st = os.fstat(fh.fileno())
            if len(got) == 32:
                k = got
                break
            if time.time() - st.st_mtime > SALT_GRACE_S:  # left short by a crash / a full disk
                lock = _salt_lock(p)
                try:
                    cur = os.stat(p)
                    # still THAT short file: inode AND size AND mtime — a freed inode number is
                    # handed straight to the next creator, whose file is young
                    ident = lambda x: (x.st_ino, x.st_dev, x.st_size, x.st_mtime_ns)
                    if ident(cur) == ident(st):
                        os.rename(p, "%s.stale.%d" % (p, os.getpid()))
                        try:
                            os.remove("%s.stale.%d" % (p, os.getpid()))
                        except OSError:
                            pass  # a leftover aside-file is never read
                except FileNotFoundError:
                    pass  # another run moved it first
                finally:
                    if lock is not None:
                        os.close(lock)
                continue
            time.sleep(0.05)  # a concurrent run is still writing it
        else:
            why = "still short after waiting"
    except OSError as e:
        why = e.strerror or type(e).__name__
    if k is None:
        print("test-receipt: secret salt %s unusable (%s) — secret files key only within this "
              "process, so no receipt is reused until it is fixed (delete it to regenerate)"
              % (p, why or "unknown"), file=sys.stderr)
        k = _EPHEMERAL
    _SALTS[p] = k
    return k


def secret_token(root, path):
    """A secret-named file (.env, *.key, …): its CONTENT keys the receipt, as a salted HMAC read in
    memory in chunks — the value is never stored or printed, and the salt makes the token useless
    off this machine. (It used to be size+mtime: every worktree's own copy of an identical .env
    differed.) Only a REGULAR file is read — a named pipe (a secret manager's .env) is never
    opened, it would block or consume the stream."""
    if not os.path.isfile(path):
        return "secret:not-a-file" if os.path.lexists(path) else "missing"
    h = hmac.new(_salt(root), digestmod=hashlib.sha256)
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return "secret:unreadable"
    return "secret-hmac:" + h.hexdigest()[:24]


def input_specs(root):
    p = os.path.join(root, ".claude", "keel-test-inputs")
    if not os.path.isfile(p):
        return list(DEFAULT_INPUTS)
    specs = []
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if line:
                specs.append(line)
    return specs


def _is_cache(rel):
    """Caches the run itself writes are never inputs — even where .gitignore forgot them,
    or every run would poison its own receipt ("inputs changed during the run")."""
    parts = rel.replace(os.sep, "/").split("/")
    return any(p in CACHE_DIRS for p in parts) or rel.endswith((".pyc", ".pyo"))


def _excluded(rel, exc):
    r = rel.replace(os.sep, "/")
    return any(r == e.rstrip("/") or r.startswith(e.rstrip("/") + "/") for e in exc)


def _walk(root, spec, exc):
    base = os.path.join(root, spec)
    if os.path.isfile(base) or os.path.islink(base):
        cands = [base]
    else:
        cands = []
        seen = set()
        for dp, dns, fns in os.walk(base, followlinks=True):
            real = os.path.realpath(dp)
            if real in seen:  # a symlink loop (`tests/loop -> ..`)
                dns[:] = []
                continue
            seen.add(real)
            dns[:] = [d for d in dns if d not in CACHE_DIRS + (".git",)]
            cands += [os.path.join(dp, f) for f in fns]
    out = []
    for c in cands:
        rel = os.path.relpath(c, root)
        if not _is_cache(rel) and not _excluded(rel, exc):
            out.append(rel)
    return out


def _outside(root, spec):
    full = os.path.normpath(os.path.join(root, spec))
    return not (full + os.sep).startswith(os.path.normpath(root) + os.sep)


def list_inputs(root, specs, walked=None):
    """Relative paths (str, surrogate-escaped for non-UTF-8 names) + a note when git was unusable.
    `walked` (a set, optional) receives the files git did NOT vouch for — ignored files under `+`
    paths and anything outside the repo (the secret-name salted HMAC covers every secret-named
    file, listed or walked)."""
    walked = set() if walked is None else walked
    inc = [s.lstrip("+") for s in specs if not s.startswith("!")]
    ignored_too = [s[1:] for s in specs if s.startswith("+")]
    exc = [s[1:] for s in specs if s.startswith("!")]
    if not inc:
        return [], ""
    present = [s for s in inc if os.path.lexists(os.path.join(root, s))]
    outside = [s for s in present if _outside(root, s)]
    present = [s for s in present if s not in outside]
    files = set()
    note = ""
    for s in outside:  # a config/test named outside the repo (`--config-file=/abs/x.ini`)
        got = _walk(root, s, [])
        files.update(got)
        walked.update(got)
    if present:
        pathspec = present + [":(exclude)" + e for e in exc]
        out = _git_bytes(root, "ls-files", "-z", "-c", "-o", "--exclude-standard", "--", *pathspec)
        if out is None:
            note = "git unusable here — walked the files instead (ignored files included)"
            for s in present:
                got = _walk(root, s, exc)
                files.update(got)
                walked.update(got)
        else:
            files.update(os.fsdecode(f) for f in out.split(b"\0") if f)
    tracked = set(files) - walked
    for s in ignored_too:  # `+path`: ignored files too — walk the filesystem
        if os.path.lexists(os.path.join(root, s)):
            got = _walk(root, s, exc)
            files.update(got)
            walked.update(g for g in got if g not in tracked)
    return sorted(f for f in files if not _is_cache(f)), note


def _file_digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_MIRRORS = {}  # abs path of a frozen run's nested-repo mirror -> the live repo it links to


def _linked_repo(p):
    """The live repo a frozen mirror stands for, else None. Known by REGISTRATION (freeze_tree),
    never by shape: a run writes real entries into the mirror (__pycache__, new files), and a
    live dir that merely LOOKS like a mirror must still key as itself."""
    return _MIRRORS.get(os.path.abspath(p).rstrip(os.sep))


def _entry_digest(root, rel, depth=0, walked=()):
    p = os.path.join(root, rel)
    name = os.path.basename(rel)
    if SECRET_FILE.search(name) and os.path.isfile(p) and name != ".env.example":
        return secret_token(root, p)  # a secret-named file: a salted HMAC, never the value
    prefix = ""
    if os.path.islink(p):
        prefix = "link:" + os.readlink(p) + ":"
    if os.path.isfile(p):
        try:
            return prefix + _file_digest(p)
        except OSError:
            return prefix + "unreadable"
    if os.path.isdir(p) and depth < 3:  # a submodule (gitlink) or a symlinked directory
        p = _linked_repo(p) or p  # a frozen run's mirror of a nested repo keys as the repo itself
        # HEAD only of a repo whose ROOT this dir is (a submodule / nested repo): a plain dir — a
        # symlinked .venv into another checkout — would report the ENCLOSING repo's HEAD, so every
        # commit there voided every receipt here (field: lane trees linking the main repo's .venv)
        top = (_git(p, "rev-parse", "--show-toplevel") or "").strip()
        same = bool(top) and os.path.realpath(top) == os.path.realpath(p)
        head = (_git(p, "rev-parse", "HEAD") or "").strip() if same else ""
        files, _ = list_inputs(p, ["."])
        h = hashlib.sha256(head.encode())
        for f in files:
            h.update(os.fsencode(f) + b"\0" + _entry_digest(p, f, depth + 1).encode() + b"\n")
        return prefix + "dir:" + h.hexdigest()
    return prefix + "missing"


def fingerprint_inputs(root, specs=None):
    walked = set()
    files, note = list_inputs(root, specs if specs is not None else input_specs(root), walked)
    h = hashlib.sha256()
    external = False
    entries = {}
    for rel in files:
        digest = _entry_digest(root, rel, walked=walked)
        entries[rel] = digest
        h.update(os.fsencode(rel) + b"\0" + digest.encode() + b"\n")
        if not external and rel.endswith((".py", ".ini", ".toml", ".cfg")):
            try:
                with open(os.path.join(root, rel), "rb") as fh:
                    external = EXTERNAL_MARK.encode() in fh.read()
            except OSError:
                pass
    return {"fp": h.hexdigest(), "files": len(files), "note": note, "external": external,
            "entries": entries}


def input_diff(before, after):
    """Input paths that appeared, vanished or changed between two fingerprints — so an
    "inputs changed" verdict always NAMES its file (a nameless one cannot be fixed)."""
    a, b = before.get("entries"), after.get("entries")
    a, b = (a if isinstance(a, dict) else {}), (b if isinstance(b, dict) else {})
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def input_fingerprint(root, specs=None):
    r = fingerprint_inputs(root, specs)
    return r["fp"], r["files"]


# ---------------------------------------------------------------- environment
def is_secret_key(key):
    toks = [t for t in re.split(r"[^A-Za-z0-9]+", key.upper()) if t]
    return any(t in SECRET_TOKENS for t in toks)


def env_keys(root, environ):
    keys = set(BUILTIN_ENV)
    p = os.path.join(root, ".env.example")
    if os.path.isfile(p):
        with open(p, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
                if m:
                    keys.add(m.group(1))
    keys.update(k for k in re.split(r"[\s,]+", environ.get("KEEL_TEST_ENV_KEYS", "")) if k)
    return sorted(keys)


def python_of(pytest_cmd):
    """The interpreter that will run pytest — path NOT realpath'd (a venv's bin/python resolves
    to the base interpreter and every venv would look the same)."""
    if not pytest_cmd:
        return None
    if os.path.basename(pytest_cmd[0]) == "env":
        rest = [a for a in pytest_cmd[1:] if not a.startswith("-") and "=" not in a]
        return python_of(rest)
    exe = shutil.which(pytest_cmd[0])
    if not exe:
        return None
    exe = os.path.abspath(exe)
    if os.path.basename(exe).startswith("python"):
        return exe
    try:
        with open(exe, "rb") as fh:
            head = fh.read(256)
    except OSError:
        return None
    if not head.startswith(b"#!"):
        return None
    parts = head[2:].split(b"\n", 1)[0].decode("utf-8", "replace").split()
    if parts and os.path.basename(parts[0]) == "env":
        parts = [p for p in parts[1:] if not p.startswith("-")]
        parts = [shutil.which(parts[0]) or parts[0]] if parts else []
    # only a PYTHON shebang names the interpreter; `#!/bin/sh` wrappers hide it → unresolved
    if parts and os.path.basename(parts[0]).startswith("python"):
        return parts[0]
    return None


_PROBE = ("import sys, site\ntry:\n    import importlib.metadata as m\nexcept ImportError:\n    m = None\n"
          "print(sys.version.split()[0], sys.prefix, site.ENABLE_USER_SITE, sys.path)\n"
          "ds = sorted(set('%s==%s' % ((d.metadata['Name'] or '?').lower(), d.version)"
          " for d in m.distributions())) if m else []\nprint(' '.join(ds))\n")


def _tree_relative(text, root):
    """`root` (as given and realpath'd) → `<root>`: two worktrees of one repo, each linking its own
    `.venv` to the same venv, must key alike (field: every reviewer tree said "environment differs").
    The venv's identity stays in the key — its packages and the path INSIDE the tree."""
    if not root or text is None:
        return text
    for r in sorted({os.path.abspath(root), os.path.realpath(root)}, key=len, reverse=True):
        if isinstance(text, bytes):
            text = re.sub(re.escape(os.fsencode(r)) + rb"(?=[/'\\\s,\]]|$)", b"<root>", text)
        else:
            text = re.sub(re.escape(r) + r"(?=[/\s]|$)", "<root>", text)
    return text


def packages_fingerprint(py, cwd=None, root=None):
    if not py:
        return "unresolved"
    try:
        # NOT -I: isolated mode hides the user site (~/.local), where pytest itself often lives;
        # a NEUTRAL cwd, so a repo-root email.py/csv.py cannot shadow the stdlib in the probe
        out = subprocess.run([py, "-c", _PROBE], cwd=cwd, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=60, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return "unprobed"
    return hashlib.sha256(_tree_relative(out, root)).hexdigest()[:16]


def env_fingerprint(root, environ, pytest_cmd, probe_packages=True):
    detail = {}
    for k in env_keys(root, environ):
        v = environ.get(k)
        if v is None:
            detail[k] = "unset"
        elif is_secret_key(k):
            detail[k] = "set" if v else "empty"
        else:
            clean = USERINFO.sub(r"\1<userinfo>@", v)
            detail[k] = "sha:" + hashlib.sha256(clean.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    dotenv = os.path.join(root, ".env")
    if os.path.exists(dotenv):
        detail[".env"] = secret_token(root, dotenv)  # salted HMAC of the content, never the value
    py = python_of(pytest_cmd)
    detail["<pytest-command>"] = _tree_relative(" ".join(pytest_cmd), root)
    detail["<python>"] = _tree_relative(py, root) or "unresolved"
    if py:  # the interpreter prefix's REAL location, NOT tree-relative — venv, conda or legacy
        # prefix alike: trees LINKING one key alike, trees each holding their own key apart
        detail["<prefix>"] = os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(py))))
    if probe_packages:
        detail["<packages>"] = packages_fingerprint(py, tempfile.gettempdir(), root)
    blob = json.dumps(detail, sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest(), detail


# ---------------------------------------------------------------- selection
def normalize_selection(root, args):
    out = []
    for a in args:
        if NOISE_ARG.match(a):
            continue
        if not a.startswith("-") and os.path.exists(os.path.join(root, a.split("::", 1)[0])):
            head, sep, tail = a.partition("::")
            a = os.path.normpath(head) + sep + tail
        out.append(a)
    return out or list(DEFAULT_SELECTION)


def _paths_named(root, args):
    """Paths the command names: bare positional paths INSIDE the repo (files or test dirs — a new
    test file in a selected dir must count), and FILES given as option values (`--config-file=x`,
    `-c x`, in or outside the repo). Option-valued DIRECTORIES (`--rootdir`, `--basetemp`) are never
    walked. Everything a test imports or reads is covered by the run's recorded read set instead."""
    found = []
    prev_opt = False
    for a in args:
        if a.startswith("-"):
            if "=" in a:
                cand = a.split("=", 1)[1]
                full = os.path.normpath(os.path.join(root, cand))
                if cand and os.path.isfile(full):
                    found.append(os.path.relpath(full, root))
            prev_opt = "=" not in a
            continue
        cand = a.split("::", 1)[0]
        full = os.path.normpath(os.path.join(root, cand))
        inside = (full + os.sep).startswith(os.path.normpath(root) + os.sep)
        if os.path.isfile(full) and (inside or prev_opt):
            found.append(os.path.relpath(full, root))
        elif os.path.isdir(full) and inside and not prev_opt and full != os.path.normpath(root):
            found.append(os.path.relpath(full, root))
        prev_opt = False
    return found


def selection_specs(root, args):
    """The configured inputs PLUS the paths the command names (see _paths_named)."""
    return input_specs(root) + _paths_named(root, args)


# ---------------------------------------------------------------- read set
def _key_path(root, p):
    r = os.path.realpath(root)
    rp = os.path.abspath(p)
    return os.path.relpath(rp, r) if (rp + os.sep).startswith(r + os.sep) else rp


def _abs(root, key):
    return key if os.path.isabs(key) else os.path.join(os.path.realpath(root), key)


def file_state(path, root):
    name = os.path.basename(path)
    try:
        if SECRET_FILE.search(name) and name != ".env.example":
            return secret_token(root, path)  # e.g. a test that loads .env: never the value
        return _file_digest(path)
    except OSError:
        return "missing"


def dir_state(path):
    try:
        names = sorted(n for n in os.listdir(path)  # caches the run itself creates don't count
                       if n not in CACHE_DIRS and not n.endswith((".pyc", ".pyo")))
    except FileNotFoundError:
        return "missing"
    except NotADirectoryError:
        return "notdir"  # keel_readset's listing_token says the same
    except OSError:
        return "missing"
    return hashlib.sha256("\0".join(names).encode("utf-8", "surrogateescape")).hexdigest()


def _merge_token(out, key, tok):
    """Every process's first-access token is kept (xdist workers read at different times): the
    run counts as changed-mid-run if ANY of them differs from the state after the run."""
    out.setdefault(key, set())
    if tok:
        out[key].add(tok)


def read_channel(chan):
    files, dirs, hits, seen_reads, early = {}, {}, [], False, set()
    for p in glob.glob(os.path.join(chan, "reads-*.txt")):
        seen_reads = True
        with open(p, encoding="utf-8", errors="surrogateescape") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if parts[0] == "P" and len(parts) >= 2:  # project code loaded before arming
                    early.add(parts[1])
                elif parts[0] in ("F", "D") and len(parts) >= 2:
                    _merge_token(files if parts[0] == "F" else dirs, parts[1],
                                 parts[2] if len(parts) > 2 else "")
    for p in glob.glob(os.path.join(chan, "hits-*.txt")):
        with open(p, encoding="utf-8", errors="replace") as fh:
            hits += [ln.strip() for ln in fh if ln.strip()]
    return (files, dirs) if seen_reads else None, hits, sorted(early)


def _stat_now(p):
    try:
        st = os.stat(p)
    except OSError:
        return "missing"
    return "%d:%d" % (st.st_size, st.st_mtime_ns)


def changed_during_run(files, dirs=None, kept_dirs=None):
    """Read-set entries whose state differs from what the run saw AT FIRST ACCESS — hashing after
    the run would otherwise record content the tests never saw (another agent edits a file or
    drops a case file into a listed dir mid-run). files/dirs: path → set of first-access tokens;
    kept_dirs: the listings the receipt keeps (covered-by-inputs dirs are the input fp's job)."""
    out = [p for p, toks in files.items() if any(_stat_now(p) != t for t in toks)]
    for d, toks in (dirs or {}).items():
        if kept_dirs is not None and d not in kept_dirs:
            continue
        now = dir_state(d)
        if any(now != t for t in toks):
            out.append(d)
    return sorted(out)


def _covered_by_inputs(root, d, specs):
    """A directory whose listing the configured inputs already cover (new files there change the
    input fingerprint) — e.g. the rootdir and test dirs pytest lists while collecting."""
    rel = _key_path(root, d)
    if os.path.isabs(rel):
        return False
    if rel == ".":
        return True
    rel = rel.replace(os.sep, "/")
    inc = [x.lstrip("+").rstrip("/") for x in specs if not x.startswith("!")]
    exc = [x[1:].rstrip("/") for x in specs if x.startswith("!")]
    under = lambda base: base in (".", "") or rel == base or rel.startswith(base + "/")  # noqa: E731
    return any(under(b) for b in inc) and not any(under(e) for e in exc)


def read_set_state(root, files, dirs, skip_prefixes=(), specs=()):
    out_f, out_d = {}, {}
    for p in sorted(files):
        if any(os.path.abspath(p).startswith(s) for s in skip_prefixes):
            continue
        out_f[_key_path(root, p)] = file_state(p, root)
    for d in sorted(dirs):
        if any(os.path.abspath(d).startswith(s) for s in skip_prefixes):
            continue
        if _covered_by_inputs(root, d, specs):
            continue
        out_d[_key_path(root, d)] = dir_state(d)
    return out_f, out_d


def load_read_set(rec):
    side = rec.get("_file", "")[:-5] + ".reads.json"
    try:
        with open(side, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def read_set_drift(root, rec):
    """Paths the recorded run read whose content (or listing) differs now; None = no read set."""
    side = load_read_set(rec)
    # a sidecar of the wrong SHAPE (hand-edited, truncated) proves nothing: treat as no read set
    if not isinstance(side, dict) or not isinstance(side.get("reads"), dict) \
            or not isinstance(side.get("read_dirs"), dict) or not side["reads"]:
        return None
    rec = side
    changed = []
    for key, st in sorted((rec.get("reads") or {}).items()):
        if file_state(_abs(root, key), root) != st:
            changed.append(key)
    for key, st in sorted((rec.get("read_dirs") or {}).items()):
        if dir_state(_abs(root, key)) != st:
            changed.append(key + "/")
    return changed


# ---------------------------------------------------------------- frozen tree
def _frozen_base(root):
    return os.path.join(os.path.dirname(store_dir(root)), "frozen")


_HOST = re.sub(r"[^A-Za-z0-9]", "", os.uname().nodename if hasattr(os, "uname") else "") or "host"
STALE_FROZEN_S = 24 * 3600
FROZEN_SKIP = ("__pycache__", ".pytest_cache", ".keel")
_CHILD = {}


def _sweep_frozen(root, base):
    """Remove frozen trees left by runs that died. A pid is only meaningful on THIS host (and
    pid namespace): another host's/container's tree goes only once it is a day old."""
    for d in glob.glob(os.path.join(base, "run-*")):
        parts = os.path.basename(d).split("-")
        try:
            host, pid = parts[1], int(parts[2])
        except (IndexError, ValueError):
            host, pid = "", 0
        if host == _HOST and pid:
            try:
                os.kill(pid, 0)
                continue  # still running
            except ProcessLookupError:
                pass
            except PermissionError:
                continue  # someone else's live process
        else:
            try:
                if time.time() - os.path.getmtime(d) < STALE_FROZEN_S:
                    continue
            except OSError:
                continue
        _git(root, "worktree", "remove", "--force", d)
        shutil.rmtree(d, ignore_errors=True)
    _git(root, "worktree", "prune")


def _zlist(root, *args):
    out = _git_bytes(root, *args)
    return None if out is None else [os.fsdecode(f) for f in out.split(b"\0") if f]


def _clear(dst):
    if os.path.islink(dst) or os.path.isfile(dst):
        os.remove(dst)
    elif os.path.isdir(dst):
        shutil.rmtree(dst)


def _mirror(src, dst, copy):
    """Make dst what src is now: a copy (copy=True) or a symlink to the live entry."""
    _clear(dst)
    if not os.path.lexists(src):
        return  # deleted in the live tree → deleted in the frozen one
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst)
    elif not copy and os.path.isdir(src):
        # a REAL dir of links: git's `name/` ignore rules match directories, not a symlink to one
        os.makedirs(dst)
        for n in os.listdir(src):
            if n not in CACHE_DIRS:
                os.symlink(os.path.join(os.path.abspath(src), n), os.path.join(dst, n))
    elif not copy:
        os.symlink(os.path.abspath(src), dst)
    elif os.path.isdir(src):
        shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns(*CACHE_DIRS))
    else:
        shutil.copy2(src, dst)


def freeze_tree(root, specs):
    """A throwaway worktree holding the live tree's current state; (path, None) or (None, why)."""
    if not (_git(root, "rev-parse", "--verify", "-q", "HEAD") or "").strip():
        return None, "no commit to build the frozen tree from"
    base = _frozen_base(root)
    os.makedirs(base, exist_ok=True)
    _sweep_frozen(root, base)
    snap = os.path.join(base, "run-%s-%d-%s" % (_HOST, os.getpid(), time.strftime("%H%M%S")))
    # NO checkout: a checkout re-renders files (eol=crlf, LFS/smudge filters) and skips
    # assume-unchanged edits — the frozen tree must hold the live BYTES, so they are copied
    if _git(root, "worktree", "add", "--detach", "--no-checkout", "--quiet", snap, "HEAD") is None:
        return None, "git worktree add failed"
    try:
        index_tree = (_git(root, "write-tree") or "").strip()  # the live INDEX (staged rm/mv/add)
        if not index_tree or _git(snap, "read-tree", index_tree) is None:
            raise OSError("could not copy the live index (unmerged paths?)")
        listed = _zlist(root, "ls-files", "-z", "-c", "-o", "--exclude-standard")
        ignored = _zlist(root, "ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory")
        if listed is None or ignored is None:
            raise OSError("git could not list the tree")
        nests = []
        for rel in sorted(set(listed)):
            # `dir/` = an untracked nested repo: LINKED (a real dir of links, `.git` included, so
            # git still sees a nested repo) — copying would duplicate its whole tree every run
            nested = rel.endswith("/")
            rel = rel.rstrip("/")
            _mirror(os.path.join(root, rel), os.path.join(snap, rel), copy=not nested)
            if nested:
                nests.append(rel)
                _MIRRORS[os.path.abspath(os.path.join(snap, rel))] = os.path.abspath(os.path.join(root, rel))
        plus = [x[1:].strip("/") for x in specs if x.startswith("+")]
        for rel in ignored:
            rel = rel.rstrip("/")
            # only the caches a run REWRITES stay out (pyc, pytest's own); other cache-named dirs
            # are linked like any ignored entry, so a test listing one sees the live listing
            if not rel or any(x in FROZEN_SKIP for x in rel.split("/")) or rel.endswith((".pyc", ".pyo")):
                continue
            if any(rel.startswith(n + "/") for n in nests):
                continue  # below a linked nested repo: mirroring it would write THROUGH the links
            copy = any(rel == q or rel.startswith(q + "/") or q.startswith(rel + "/") for q in plus)
            _mirror(os.path.join(root, rel), os.path.join(snap, rel), copy=copy)
    except (OSError, shutil.Error) as e:
        drop_frozen(root, snap)
        return None, "could not build the frozen tree: %s" % e
    return snap, None


def drop_frozen(root, snap):
    if _git(root, "worktree", "remove", "--force", snap) is None:
        shutil.rmtree(snap, ignore_errors=True)
        _git(root, "worktree", "prune")


# ---------------------------------------------------------------- receipts
def parse_junit(path):
    try:
        tree = ET.parse(path)  # noqa: S314 — our own pytest output, not untrusted input
    except (OSError, ET.ParseError):
        return None
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    c = {"tests": 0, "failed": 0, "errors": 0, "skipped": 0}
    for s in suites:
        c["tests"] += int(s.get("tests", 0))
        c["failed"] += int(s.get("failures", 0))
        c["errors"] += int(s.get("errors", 0))
        c["skipped"] += int(s.get("skipped", 0))
    c["passed"] = c["tests"] - c["failed"] - c["errors"] - c["skipped"]
    return c


def is_green(r):
    return (r.get("kind") == "run" and r.get("rc") == 0 and not r.get("inputs_changed_during_run")
            and not r.get("network_attempts_outside_tests")
            and r.get("passed", 0) > 0 and r.get("failed", 1) == 0 and r.get("errors", 1) == 0)


def log_vouches(r):
    """The receipt's verdict counts only if the log it names ends with the wrapper's GREEN trailer
    naming THIS receipt file — a hand-written receipt pointing at nothing is not evidence."""
    log = r.get("log_abs") or ""
    if not os.path.isfile(log):
        return False
    try:
        with open(log, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 4096))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return False
    lines = [ln for ln in tail.splitlines() if ln.startswith(TRAILER)]
    return bool(lines) and lines[-1].startswith(TRAILER + " GREEN ") and os.path.basename(r.get("_file", "?")) in lines[-1]


def load_records(store):
    recs = []
    for p in glob.glob(os.path.join(store, "*.json")):
        if p.endswith(".reads.json"):
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                r = json.load(fh)
        except (OSError, ValueError):
            continue
        r["_file"] = p
        recs.append(r)
    recs.sort(key=lambda r: (r.get("created", ""), r["_file"]))
    return recs


def _write_record(store, rec, stem):
    os.makedirs(store, exist_ok=True)
    n = 0
    while True:
        path = os.path.join(store, stem + ("" if n == 0 else "-%d" % n) + ".json")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            break
        except FileExistsError:
            n += 1
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(rec, fh, indent=1, sort_keys=True)
    runs = sorted(p for p in glob.glob(os.path.join(store, "run-*.json")) if not p.endswith(".reads.json"))
    for old in runs[:-KEEP_RECEIPTS]:
        try:
            os.remove(old)
        except OSError:
            pass
    return path


def open_waivers(recs, is_gate):
    last_gate = max((r.get("created", "") for r in recs
                     if is_green(r) and is_gate(r)), default="")
    return [r for r in recs if r.get("kind") == "waiver" and r.get("created", "") > last_gate]


def _now():
    return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")


def _key(sel):
    return json.dumps(sel)


# ---------------------------------------------------------------- kit tests
# The kit's own tests (tests/**/test_keel_*.py) test the TOOLING under .claude/, which a project
# changes only on /keel-update or a local tooling edit — yet they ran in every full gate (field:
# test_keel_test_receipt.py alone ~5 min, more than most of the project's own suite). So a run of the
# DEFAULT selection skips them while the files they test are byte-identical to their last green run
# (`<store>/kit-green.json`), and includes them otherwise. `--kit always` (`make test KIT=1`) forces
# them: the phase/merge gate. An explicit selection is never altered.
KIT_TEST_GLOB = "test_keel_*.py"
KIT_IGNORE = "--ignore-glob=*/" + KIT_TEST_GLOB
KIT_SCOPE = (".claude", ".gitignore", "Makefile", "pyproject.toml", "pytest.ini", "setup.cfg",
             "tox.ini", "conftest.py", "tests")
# ritual STATE under .claude/ (no kit test reads the live copy) — a change there is not a tooling change
KIT_STATE = {".claude/last-audit", ".claude/lessons-backlog", ".claude/tasks-backlog",
             ".claude/citation-debt"}


def _kit_kind(rel):
    """How a listed path enters the kit fingerprint: "content", "name" (presence only) or None.
    Under tests/: the kit tests, conftest and every folder README by CONTENT, every other
    test_*.py by NAME — a kit test checks each test file has a why-line in its README."""
    r = rel.replace(os.sep, "/")
    if _is_cache(r) or r in KIT_STATE:
        return None
    if r.startswith("tests/"):
        base = r.rsplit("/", 1)[-1]
        if base in ("conftest.py", "README.md") or fnmatch.fnmatch(base, KIT_TEST_GLOB):
            return "content"
        return "name" if fnmatch.fnmatch(base, "test_*.py") else None
    return "content"


def kit_fingerprint(root, env_fp):
    """-> (sha256, {rel: token}) over every non-ignored kit-tooling path + the env key; (None, {})
    when git cannot list the tree — or when a kit path is a SYMLINK (its target's content is
    outside what git lists): then the kit tests always run."""
    listed = _zlist(root, "ls-files", "-z", "-c", "-o", "--exclude-standard", "--", *KIT_SCOPE)
    if listed is None:
        return None, {}
    entries = {"<env>": env_fp}
    linked = False
    for rel in sorted(set(listed)):
        kind = _kit_kind(rel)
        if kind is None:
            continue
        p = os.path.join(root, rel)
        if os.path.islink(p):
            linked, tok = True, "link:" + os.readlink(p)
        elif kind == "name":
            tok = "present" if os.path.lexists(p) else "missing"
        elif (SECRET_FILE.search(os.path.basename(rel)) and os.path.isfile(p)
              and os.path.basename(rel) != ".env.example"):
            tok = secret_token(root, p)  # the stamp is a file on disk: never a plain hash of a secret
        elif os.path.isfile(p):
            try:
                tok = _file_digest(p)
            except OSError:
                tok = "unreadable"
        else:
            tok = "missing"
        entries[rel] = tok
    h = hashlib.sha256()
    for rel in sorted(entries):
        h.update(("%s\0%s\n" % (rel, entries[rel])).encode("utf-8", "surrogateescape"))
    return (None if linked else h.hexdigest()), entries


def kit_tests_present(entries):
    return any(f.startswith("tests/") and fnmatch.fnmatch(f.rsplit("/", 1)[-1], KIT_TEST_GLOB)
               for f in entries or ())


def _kit_stamp_path(root):
    return os.path.join(store_dir(root), "kit-green.json")


def _changed(old, new):
    if not isinstance(old, dict):
        return []
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))


def kit_plan(root, raw, mode, env_fp, fp_root=None):
    """-> (raw selection to run, kit dict). Only the DEFAULT selection is ever narrowed. The
    fingerprint is taken in `fp_root` (a frozen run's snapshot — what will actually be tested);
    the stamp lives in `root`'s store."""
    kit = {"state": "n/a", "fp": None, "why": "", "entries": {}}
    if normalize_selection(root, raw) != list(DEFAULT_SELECTION):
        return raw, kit
    fp, entries = kit_fingerprint(fp_root or root, env_fp)
    kit.update(fp=fp, entries=entries)
    if not kit_tests_present(entries):
        return raw, kit
    if mode == "always":
        kit.update(state="included", why="forced (KIT=1)")
        return raw, kit
    try:
        with open(_kit_stamp_path(root), encoding="utf-8") as fh:
            stamp = json.load(fh)
    except (OSError, ValueError):
        stamp = None
    if fp is None:
        kit.update(state="included", why="a kit path is a symlink (or git cannot list the tree) — "
                   "its content cannot be proven unchanged")
    elif not isinstance(stamp, dict):
        kit.update(state="included", why="no green kit-test run recorded on this repo yet")
    elif stamp.get("fp") != fp:
        moved = _changed(stamp.get("entries"), entries)
        kit.update(state="included", why="changed since their green run %s: %s" % (
            str(stamp.get("at", "?"))[:16].replace("T", " "),
            (", ".join(moved[:3]) + (" +%d more" % (len(moved) - 3) if len(moved) > 3 else ""))
            if moved else "the kit tooling"))
    else:
        kit.update(state="skipped", why="the kit tooling they test is unchanged since their green "
                   "run %s (%s)" % (str(stamp.get("at", "?"))[:16].replace("T", " "), stamp.get("log", "?")))
        return list(raw) + [KIT_IGNORE], kit
    return raw, kit


def kit_say(kit):
    if kit["state"] == "skipped":
        say("test-receipt: kit tests (%s) SKIPPED — %s; `make test KIT=1` runs them"
            % (KIT_TEST_GLOB, kit["why"]))
    elif kit["state"] == "included":
        say("test-receipt: kit tests (%s) included — %s" % (KIT_TEST_GLOB, kit["why"]))


def _gate_run(root):
    """Is a receipt a gate run? The default selection — or its kit-narrowed form, but only when the
    tool itself narrowed it (an auto-skip), never a hand-written --ignore-glob."""
    base = normalize_selection(root, DEFAULT_SELECTION)
    full, narrowed = _key(base), _key(base + [KIT_IGNORE])
    return lambda r: r.get("selection_key") == full or (
        r.get("selection_key") == narrowed and r.get("kit") == "skipped")


def _context(args, snap=None):
    root = repo_root(args.root)
    pytest_cmd = shlex.split(args.pytest)
    env_fp, env_detail = env_fingerprint(root, os.environ, pytest_cmd)
    raw, kit = kit_plan(root, list(args.selection or DEFAULT_SELECTION),
                        getattr(args, "kit", "auto"), env_fp, fp_root=snap)
    sel = normalize_selection(root, raw)
    specs = selection_specs(root, raw + pytest_cmd[1:])
    inputs = fingerprint_inputs(root, specs)
    return root, pytest_cmd, raw, sel, specs, inputs, env_fp, env_detail, kit


def count_external(root, pytest_cmd, raw):
    """How many selected tests carry the external_input mark — asked of pytest itself (a text
    match alone also fires on files that merely MENTION the marker). -1 = could not tell."""
    cmd = list(pytest_cmd) + raw + ["--collect-only", "-q", "-m", EXTERNAL_MARK, "-p", "no:cacheprovider"]
    try:
        out = subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=600, check=False)
    except (OSError, subprocess.SubprocessError):
        return -1
    if out.returncode not in (0, 5):  # 5 = nothing selected
        return -1
    return sum(1 for ln in out.stdout.decode("utf-8", "replace").splitlines() if "::" in ln)


def _open_log(logdir):
    stamp = time.strftime("%H%M%S")
    n = 0
    while True:
        log = os.path.join(logdir, stamp + ("" if n == 0 else "-%d" % n) + "-pytest.log")
        try:
            return log, os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644),
                                  "w", encoding="utf-8")
        except FileExistsError:
            n += 1


# ---------------------------------------------------------------- commands
def cmd_run(args):
    root = repo_root(args.root)
    snap = None
    if args.frozen:
        snap, why = freeze_tree(root, selection_specs(root, list(args.selection or DEFAULT_SELECTION)
                                                       + shlex.split(args.pytest)[1:]))
        if snap is None:
            say("test-receipt: --frozen: %s — nothing ran (drop --frozen to run in the live tree)" % why)
            return 2
    old_term = None
    if snap:  # a killed wrapper must still remove its tree (and not orphan pytest inside it)
        def _term(signum, frame):
            raise SystemExit(128 + signum)
        old_term = signal.signal(signal.SIGTERM, _term)
    try:
        return _run(args, snap)
    finally:
        if snap:
            child = _CHILD.get("proc")
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    child.kill()
            drop_frozen(root, snap)
            signal.signal(signal.SIGTERM, old_term)


def _run(args, snap):
    root, pytest_cmd, raw, sel, specs, inputs, env_fp, env_detail, kit = _context(args, snap)
    kit_say(kit)
    run_root = snap or root
    live_fp = inputs["fp"]
    if snap:  # the receipt vouches for what the FROZEN tree held — that is what was tested
        inputs = fingerprint_inputs(snap, specs)
    network = "allowed" if args.allow_network else "blocked"
    logdir = os.path.join(root, "reports", "tests", _dt.date.today().isoformat())
    os.makedirs(logdir, exist_ok=True)
    log, lf = _open_log(logdir)
    store = store_dir(root)
    os.makedirs(store, exist_ok=True)
    junit = os.path.join(store, ".junit-%d-%s.xml" % (os.getpid(), time.strftime("%H%M%S")))
    commit = (_git(root, "rev-parse", "--short", "HEAD") or "none").strip()
    branch = (_git(root, "branch", "--show-current") or "").strip() or "none"
    cmd = list(pytest_cmd) + raw + ["--junitxml", junit]
    env = dict(os.environ)
    chan = junit[:-4] + ".chan"
    plugdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pytest_plugins")
    env["PYTHONPATH"] = plugdir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    cmd += ["-p", "keel_readset", "-o", "keel_readset_dir=" + chan, "-o", "keel_readset_tree=" + run_root]
    if snap:
        cmd += ["-o", "keel_readset_live=" + os.path.abspath(root)]
    if not args.allow_network:
        cmd += ["-p", "keel_netguard", "-o", "keel_netguard_dir=" + chan]
    with lf:
        lf.write("# test run %s · commit %s · branch %s · inputs %s (%d files) · env %s · network %s\n"
                 % (time.strftime("%F %T"), commit, branch, inputs["fp"][:12], inputs["files"],
                    env_fp[:12], network))
        lf.write("# command: %s\n" % " ".join(shlex.quote(c) for c in cmd))
        if inputs["note"]:
            lf.write("# note: %s\n" % inputs["note"])
        lf.flush()
        t0 = time.time()
        try:
            proc = subprocess.Popen(cmd, cwd=run_root, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT)
            _CHILD["proc"] = proc
        except OSError as e:
            lf.write("%s could not start pytest: %s\n" % (TRAILER, e))
            say("test-receipt: could not start %r: %s" % (pytest_cmd, e))
            return 127
        out = getattr(sys.stdout, "buffer", None)
        for line in proc.stdout:
            if out is not None:
                out.write(line)
                out.flush()
            else:
                sys.stdout.write(line.decode("utf-8", "replace"))
            lf.write(line.decode("utf-8", "replace"))
        rc = proc.wait()
        dur = time.time() - t0
        after = fingerprint_inputs(run_root, specs)
        counts = parse_junit(junit)
        try:
            os.remove(junit)
        except OSError:
            pass
        reads, net_hits, early = read_channel(chan)
        skip = (os.path.realpath(store) + os.sep, os.path.realpath(logdir) + os.sep)
        rs_files, rs_dirs = (read_set_state(run_root, *reads, skip_prefixes=skip, specs=specs)
                             if reads else ({}, {}))
        mid_run = (changed_during_run(reads[0], reads[1],
                                      {d for d in reads[1] if _key_path(run_root, d) in rs_dirs})
                   if reads else [])
        shutil.rmtree(chan, ignore_errors=True)
        moved_inputs = input_diff(inputs, after)
        changed = after["fp"] != inputs["fp"] or bool(mid_run)
        rec = {
            "version": VERSION, "kind": "run", "created": _now(), "by": args.by or "",
            "selection": sel, "selection_key": _key(sel), "input_fp": inputs["fp"],
            "input_files": inputs["files"], "env_fp": env_fp, "env": env_detail, "network": network,
            "rc": rc, "duration_s": round(dur, 2), "inputs_changed_during_run": changed,
            "commit": commit, "branch": branch, "log": os.path.relpath(log, root), "log_abs": log,
            "worktree": root, "network_attempts_outside_tests": len(net_hits),
            "read_set": reads is not None and not early,
            "loaded_before_read_set": [_key_path(run_root, p) for p in early[:20]],
            "changed_mid_run": [_key_path(run_root, p) for p in mid_run[:20]],
            "inputs_changed": moved_inputs[:20],
            "frozen": bool(snap), "live_tree_moved_while_freezing": bool(snap) and live_fp != inputs["fp"],
            "kit": kit["state"],
        }
        rec.update(counts or {"tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0})
        rec["junit"] = counts is not None
        path = _write_record(store, rec, "run-" + rec["created"].replace(":", ""))
        if reads is not None and not early:  # the read set lives beside the receipt, loaded only for candidates
            with open(path[:-5] + ".reads.json", "w", encoding="utf-8") as fh:
                json.dump({"reads": rs_files, "read_dirs": rs_dirs, "inputs": inputs["entries"]}, fh)
            for old in sorted(glob.glob(os.path.join(store, "run-*.reads.json")))[:-KEEP_READSETS]:
                try:
                    os.remove(old)
                except OSError:
                    pass
        summary = ("rc=%d · tests=%d passed=%d failed=%d errors=%d skipped=%d · %.1fs"
                   % (rc, rec["tests"], rec["passed"], rec["failed"], rec["errors"],
                      rec["skipped"], dur))
        if counts is None:
            summary += " · NO junit (pytest died before writing it — counts unknown)"
        elif rec["passed"] == 0 and rc == 0:
            summary += " · NOTHING PASSED (all skipped?) — not evidence of anything"
        if reads is None:
            summary += " · no read set recorded (keel_readset did not report) — not reusable"
        elif early:
            summary += (" · %s was loaded before the read set armed (ini addopts -p?) — its "
                        "import-time reads are unseen, not reusable" % _key_path(run_root, early[0]))
        else:
            summary += " · read set %d files, %d dirs" % (len(rs_files), len(rs_dirs))
        if net_hits:
            summary += " · NETWORK ATTEMPTED OUTSIDE ANY TEST (%s)" % net_hits[0][:120]
        if snap:
            summary += " · frozen tree" + (" (the live tree moved while it was built — the receipt "
                                           "keys what was frozen)" if rec["live_tree_moved_while_freezing"] else "")
        if mid_run:
            summary += " · %s changed while the tests ran" % _key_path(run_root, mid_run[0])
        if moved_inputs:
            summary += " · input %s changed while the tests ran%s" % (
                moved_inputs[0], " (+%d more)" % (len(moved_inputs) - 1) if len(moved_inputs) > 1 else "")
        if changed:
            summary += " · INPUTS CHANGED DURING THE RUN — this receipt can never be reused"
        verdict = "GREEN" if is_green(rec) else "NOT GREEN"
        trailer = "%s %s · %s · receipt %s\n" % (TRAILER, verdict, summary, os.path.basename(path))
        lf.write(trailer)
    if kit["state"] == "included" and is_green(rec) and kit["fp"] is not None \
            and kit_fingerprint(run_root, env_fp)[0] == kit["fp"]:  # tooling unmoved while it ran
        tmp = _kit_stamp_path(root) + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"fp": kit["fp"], "at": rec["created"], "log": rec["log"],
                       "entries": kit["entries"]}, fh)
        os.replace(tmp, _kit_stamp_path(root))
    say(trailer.rstrip())
    say("# log: %s" % os.path.relpath(log, root))
    return rc


def cmd_check(args):
    root, pytest_cmd, raw, sel, _specs, inputs, env_fp, env_detail, kit = _context(args)
    kit_say(kit)
    network = "allowed" if args.allow_network else "blocked"
    recs = load_records(store_dir(root))
    keys = {_key(sel)}
    if kit["state"] == "skipped":  # a run that also ran the kit tests covers the narrowed selection
        keys.add(_key(normalize_selection(root, [a for a in raw if a != KIT_IGNORE])))
    same_sel = [r for r in recs if r.get("kind") == "run" and r.get("selection_key") in keys]
    cand = [r for r in same_sel if r.get("input_fp") == inputs["fp"] and r.get("env_fp") == env_fp
            and r.get("network") == network and is_green(r)]
    vouched = [r for r in cand if log_vouches(r)]
    match, drift = [], None
    for r in reversed(vouched):
        if not r.get("read_set"):
            continue
        d = read_set_drift(root, r)
        if d is None:
            continue
        if not d:
            match = [r]
            break
        drift = drift or d
    if env_detail.get("<python>") == "unresolved" or env_detail.get("<packages>") in ("unresolved", "unprobed"):
        say("RUN: cannot identify the interpreter/packages behind %r (a wrapper such as poetry/uv run?) "
            "— nothing can be reused; point PYTEST at the environment's python: "
            "PYTEST='<venv>/bin/python -m pytest'" % args.pytest)
        return 1
    for w in open_waivers(recs, _gate_run(root)):
        say("WAIVER OPEN: %s by %s — %r (%s). The next gate run is mandatory before another move."
            % (w.get("created", "")[:16], w.get("by"), w.get("quote"), w.get("what", "")))
    if inputs["note"]:
        say("note: " + inputs["note"])
    if match:
        r = match[-1]
        say("REUSE: green run %s by %s — %d passed, %d skipped in %.0fs (selection %s)"
            % (r["created"][:16].replace("T", " "), r.get("by") or "?", r.get("passed", 0),
               r.get("skipped", 0), r.get("duration_s", 0), " ".join(sel)))
        say("  inputs+env recomputed here and identical; read the log instead of re-running: %s"
            % r.get("log_abs"))
        n_ext = count_external(root, pytest_cmd, raw) if inputs["external"] else 0
        if n_ext:
            say("  NOT covered: %s test(s) marked @%s read data outside the inputs — the reviewer "
                "runs them: %s %s -m %s" % ("some" if n_ext < 0 else n_ext, EXTERNAL_MARK,
                                            args.pytest, " ".join(raw), EXTERNAL_MARK))
        return 0
    if drift:
        say("RUN: a matching green run exists, but files it READ changed since: %s%s"
            % (", ".join(drift[:5]), " (+%d more)" % (len(drift) - 5) if len(drift) > 5 else ""))
        return 1
    if vouched:
        say("RUN: a matching green run exists but recorded no read set — cannot prove what it ran.")
        return 1
    if cand:
        say("RUN: a matching receipt exists but its log no longer vouches for it (missing, or its "
            "trailer does not name it as GREEN): %s" % cand[-1].get("log_abs"))
        return 1
    if not same_sel:
        say("RUN: no receipt for selection %s on this repo." % " ".join(sel))
        return 1
    last = same_sel[-1]
    diffs = []
    if last.get("input_fp") != inputs["fp"]:
        side = load_read_set(last) or {}
        named = (input_diff({"entries": side.get("inputs")}, inputs)
                 if isinstance(side, dict) and isinstance(side.get("inputs"), dict) else [])
        diffs.append("inputs changed since it (%s)" % (
            ", ".join(named[:5]) + (" +%d more" % (len(named) - 5) if len(named) > 5 else "")
            if named else "code/tests/config/lock"))
    if last.get("env_fp") != env_fp:
        keys = sorted(k for k in set(env_detail) | set(last.get("env", {}))
                      if env_detail.get(k) != last.get("env", {}).get(k))
        diffs.append("environment differs: " + ", ".join(keys))
    if last.get("network") != network:
        diffs.append("network mode %s vs %s" % (last.get("network"), network))
    if not is_green(last):
        diffs.append("it was not green (rc=%s, passed=%s, failed=%s, errors=%s%s)"
                     % (last.get("rc"), last.get("passed"), last.get("failed"), last.get("errors"),
                        ", inputs changed during it" if last.get("inputs_changed_during_run") else ""))
    say("RUN: newest receipt for this selection (%s) cannot be reused — %s."
        % (last.get("created", "")[:16].replace("T", " "), "; ".join(diffs) or "no green match"))
    return 1


def cmd_waive(args):
    root = repo_root(args.root)
    rec = {"version": VERSION, "kind": "waiver", "created": _now(), "by": args.by,
           "quote": args.quote, "what": args.what or "",
           "commit": (_git(root, "rev-parse", "--short", "HEAD") or "none").strip()}
    path = _write_record(store_dir(root), rec, "waiver-" + rec["created"].replace(":", ""))
    say("waiver recorded (%s): the next gate run is mandatory before another move." %
        os.path.basename(path))
    return 0


def cmd_status(args):
    root = repo_root(args.root)
    recs = load_records(store_dir(root))
    ws = open_waivers(recs, _gate_run(root))
    say("open waivers: %d" % len(ws))
    for w in ws:
        say("  %s by %s — %r %s" % (w["created"][:16], w.get("by"), w.get("quote"), w.get("what", "")))
    runs = [r for r in recs if r.get("kind") == "run"][-args.last:]
    say("newest receipts:")
    for r in runs:
        say("  %s %-9s %-24s passed=%-5s %6.0fs inputs %s env %s by %s"
            % (r["created"][:16].replace("T", " "), "GREEN" if is_green(r) else "not-green",
               " ".join(r.get("selection", []))[:24], r.get("passed"), r.get("duration_s", 0),
               r.get("input_fp", "")[:8], r.get("env_fp", "")[:8], r.get("by") or "?"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="test-receipt", description=__doc__.split("\n", 1)[0])
    ap.add_argument("--root", default=".")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("run", "check"):
        p = sub.add_parser(name)
        p.add_argument("--pytest", default=os.environ.get("PYTEST", "pytest"),
                       help="command that runs pytest (default: $PYTEST or 'pytest'); part of the key")
        p.add_argument("--allow-network", action="store_true",
                       help="do not load keel_netguard (recorded; never matches a blocked run)")
        p.add_argument("--kit", choices=("auto", "always"),
                       default="always" if os.environ.get("KEEL_KIT_TESTS", "") not in ("", "0") else "auto",
                       help="kit tests (test_keel_*) in the DEFAULT selection: auto = skip while the "
                            "tooling they test is unchanged since their green run; always = run them "
                            "(the phase gate); $KEEL_KIT_TESTS=1")
        if name == "run":
            p.add_argument("--frozen", action="store_true",
                           default=os.environ.get("KEEL_TEST_FROZEN", "") not in ("", "0"),
                           help="run in a throwaway worktree frozen at the current tree (team repos: "
                                "edits made during the run cannot spoil the receipt); $KEEL_TEST_FROZEN")
            p.add_argument("--by", default=os.environ.get("KEEL_AGENT", ""),
                           help="who ran it (default $KEEL_AGENT)")
        p.add_argument("selection", nargs=argparse.REMAINDER,
                       help="pytest selection/args after --, default: tests")
    w = sub.add_parser("waive")
    w.add_argument("--by", required=True)
    w.add_argument("--quote", required=True, help="the owner's words, verbatim")
    w.add_argument("--what", default="", help="what moved without tests (e.g. a release id)")
    s = sub.add_parser("status")
    s.add_argument("--last", type=int, default=8)
    args = ap.parse_args(argv)
    if getattr(args, "selection", None) and args.selection[:1] == ["--"]:
        args.selection = args.selection[1:]
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd == "waive":
        return cmd_waive(args)
    if args.cmd == "status":
        return cmd_status(args)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())

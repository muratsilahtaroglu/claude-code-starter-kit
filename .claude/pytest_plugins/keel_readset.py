"""keel_readset — pytest plugin: record what a test run actually READ, so a receipt is keyed by it.

Loaded by `.claude/test-receipt.py` (`make test`) with `-p keel_readset -o keel_readset_dir=<dir>`.
Why record instead of list: "which files can a test depend on" is an OPEN class — a flat layout, a
`pythonpath` ini setting, an editable install, a helper one package up, data read by path. Three
adversarial rounds kept finding the next unlisted path. A Python audit hook sees every `open`, and
the module table names every imported source, so the run itself says what it depended on; `check`
re-hashes exactly that set.

Recorded per process (xdist workers included — the directory travels as an ini option, so nested
pytest processes a test starts do NOT inherit it):
  - files opened for reading (first access a read — a file read then rewritten still counts), with
    size+mtime AT FIRST READ, so the wrapper can tell a file that changed DURING the run;
  - armed when this module is IMPORTED (`-p` plugins load before the initial conftests), so a
    conftest reading config at import time is seen; dropped again in pytest_configure when no
    report dir is set (loaded without the wrapper);
  - source files of every imported module (a `.pyc` read maps back to its source, which is
    stat-ed AT THAT MOMENT; modules imported before arming are stat-ed in pytest_configure);
  - SQLite databases opened via `sqlite3.connect` (its own audit event — C code opens the file),
    the `file:...?mode=ro` URI form included;
  - directories listed (os.listdir/scandir), collection included (a parametrize over a glob),
    with a hash of the listing AT FIRST LISTING — nothing is snapshotted only after the run;
  - files read and gone by the end are kept as "missing" (unless they lived in the temp dir), so
    re-creating one invalidates.
Left out: the standard library and site-packages (their versions are in the receipt's package
fingerprint), pytest's basetemp (`<tmp>/pytest-of-<user>` or --basetemp), temp-dir files gone by
the end, /proc /sys /dev, and caches.
NOT SEEN (documented limits): reads by subprocesses (a CLI test running `python app.py`), reads by
other C extensions (lxml, h5py, …), and existence checks (`os.path.exists` is a stat, not audited —
a file that APPEARS where a test only checked for it does not invalidate), and a same-size edit
by ANOTHER process inside one mtime tick (~4 ms on ext4) of the run's first read. Narrower still:
data read at import by a plugin loaded BEFORE this one (ini `addopts = -p x` precede the command
line), and a module imported before arming then edited before pytest_configure (sub-second
startup window); a C-extension `.so` outside site-packages rebuilt mid-run; and, only when the
project itself lives inside pytest's basetemp (the kit's own fixtures), data in a sibling dir there.
Also not seen (verifier round, 2026-12-11): `Path.glob`/`rglob` on an ABSENT dir (pathlib stats it
and never lists); a module evicted from sys.modules under PYTHONPYCACHEPREFIX (its pyc is keyed,
not its source); listings the INPUT fingerprint is trusted to cover — the repo root and dirs
inside the inputs — so a git-IGNORED file appearing there, or a new file at the root outside the
inputs, does not invalidate. Fail-closed costs: `--cov` / `--benchmark-autosave` rewrite a file the
run read (`.coverage`), so such runs are never reusable; a mkdtemp dir listed and left behind is
keyed by its /tmp path.
Of these, E2/E3 are DETECTED rather than seen: project code already in sys.modules when this plugin
is imported is reported, and the wrapper then refuses the receipt (no read set) — fail-safe.
None of these weakens the gate — `run` always runs fresh; a receipt only spares a REPEAT run.
Python 3.8 compatible.
"""
import hashlib
import os
import site
import sys
import sysconfig
import tempfile

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# keep in step with CACHE_DIRS / dir_state() in .claude/test-receipt.py — the wrapper compares the
# listing hash taken here (at first listing) with its own after the run
_CACHE_NAMES = ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis", ".keel")
_state = {"tree": "", "dir": None, "armed": True, "first": {}, "stat": {}, "dirs": {}, "basetemp": None,
          "root": "", "early": []}


def _stat_token(p):
    try:
        st = os.stat(p)
    except OSError:
        return "missing"
    return "%d:%d" % (st.st_size, st.st_mtime_ns)


def listing_token(path):
    try:
        names = sorted(n for n in os.listdir(path)
                       if n not in _CACHE_NAMES and not n.endswith((".pyc", ".pyo")))
    except FileNotFoundError:
        return "missing"
    except NotADirectoryError:
        return "notdir"  # a FILE where a dir was listed: becoming a dir (or vanishing) is a change
    except OSError:
        return "missing"
    return hashlib.sha256("\0".join(names).encode("utf-8", "surrogateescape")).hexdigest()


def _note(p, kind):
    if p in _state["first"]:
        return
    _state["first"][p] = kind
    if kind == "r":
        _state["stat"][p] = _stat_token(p)
        src = _source_of(p)
        if src and src != p and src not in _state["stat"]:
            _state["stat"][src] = _stat_token(src)  # a cached .pyc: the SOURCE is the dependency


def _sqlite_path(db):
    """`file:ext/db?mode=ro` (uri=True) → `ext/db`; a plain path is returned unchanged."""
    if db.startswith("file:"):
        from urllib.parse import unquote
        rest = db[5:].split("?", 1)[0].split("#", 1)[0]
        if rest.startswith("//"):  # file://host/path or file:///path
            rest = "/" + rest[2:].split("/", 1)[1] if "/" in rest[2:] else ""
        return unquote(rest)
    return db


def _hook(event, args):
    if not _state["armed"]:
        return
    try:
        if event == "open":
            path, mode, flags = (tuple(args) + (None, None, None))[:3]
            if not isinstance(path, (str, bytes)):
                return
            p = os.path.abspath(os.fsdecode(path))
            write = (any(c in mode for c in "wax+") if isinstance(mode, str)
                     else bool(isinstance(flags, int) and flags & _WRITE_FLAGS))
            _note(p, "w" if write else "r")
        elif event == "sqlite3.connect":
            db = args[0] if args else None
            if isinstance(db, (str, bytes)):
                db = _sqlite_path(os.fsdecode(db))
                if db and db != ":memory:" and "mode=memory" not in db:
                    _note(os.path.abspath(db), "r")
        elif event in ("os.listdir", "os.scandir"):
            path = args[0] if args else None
            if path is None:
                path = "."
            if isinstance(path, int):  # os.fwalk / scandir(fd) / glob(dir_fd=...)
                try:
                    path = os.readlink("/proc/self/fd/%d" % path)
                except OSError:
                    return
            if isinstance(path, (str, bytes)):
                d = os.path.abspath(os.fsdecode(path))
                if d not in _state["dirs"]:
                    _state["dirs"][d] = ""  # set FIRST: listing_token's own listdir re-enters here
                    _state["dirs"][d] = listing_token(d)
    except Exception:  # noqa: S110 — an audit hook must never break the code under test
        pass


# armed at IMPORT: `-p keel_readset` is imported before the initial conftests load
sys.addaudithook(_hook)
# what was loaded BEFORE arming (ini `addopts = -p x` precede the command line): its import-time
# reads were never seen, so project code in here makes the run non-reusable (pytest_configure)
_EARLY = [f for f in (getattr(m, "__file__", None) for m in list(sys.modules.values()))
          if isinstance(f, str) and f]


def _skip_prefixes():
    out = set()
    paths = sysconfig.get_paths()
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        if paths.get(key):
            out.update((os.path.abspath(paths[key]), os.path.realpath(paths[key])))
    try:
        for p in site.getsitepackages():
            out.update((os.path.abspath(p), os.path.realpath(p)))
    except AttributeError:  # some virtualenv flavours
        pass
    try:
        out.add(os.path.abspath(site.getusersitepackages()))
    except AttributeError:
        pass
    out.update(("/proc", "/sys", "/dev"))
    return tuple(sorted(p.rstrip(os.sep) + os.sep for p in out))


def _source_of(path):
    if path.endswith(".pyc") and "__pycache__" in path:
        try:
            import importlib.util
            return importlib.util.source_from_cache(path)
        except (ValueError, NotImplementedError):
            # pytest's assertion-rewritten pyc (`conftest.cpython-310-pytest-8.3.4.pyc`) has too
            # many dots for importlib: on a WARM run it is the only trace of a conftest pytest
            # later drops from sys.modules — map it to its source by the module name
            d, name = os.path.split(path)
            if os.path.basename(d) == "__pycache__":
                src = os.path.join(os.path.dirname(d), name.split(".", 1)[0] + ".py")
                if os.path.isfile(src):
                    return src
            return None
    return path


def collect():
    """(files, dirs): files as {abs path: size:mtime at first read, "missing", or ""}."""
    skip = _skip_prefixes()
    tmp = os.path.abspath(tempfile.gettempdir()) + os.sep
    root = (_state["root"] + os.sep) if _state["root"] else "\0"
    # the WORK TREE, not pytest's rootdir: a rootdir in tests/ must not drop the repo's data/
    top = (_state["tree"] + os.sep) if _state["tree"] else root

    bt = (os.path.abspath(_state["basetemp"]) + os.sep) if _state["basetemp"] else None

    def keep(p):
        if (p + os.sep).startswith(skip):
            return False
        if bt and (p + os.sep).startswith(bt) and not (p + os.sep).startswith(top):
            return False  # pytest's own temp tree — only the project itself counts if it lives there
        # judge the parts BELOW the root: a frozen gate tree lives in <repo>/.git/keel/frozen/,
        # and a `.git` above the root silently emptied its whole read set (false reuse)
        rel = p[len(top):] if (p + os.sep).startswith(top) else p
        return not any(x in _CACHE_NAMES or x == ".git"  # caches: the frozen tree omits them too
                       or x.startswith("pytest-cache-files-")  # pytest's atomic cache-write dir
                       for x in rel.split(os.sep))

    files = {}
    for p, kind in _state["first"].items():
        if kind != "r":
            continue
        src = _source_of(p)
        if not src or not keep(src) or os.path.isdir(src):
            continue
        if not os.path.exists(src) and src.startswith(tmp) and not src.startswith(top):
            continue  # a transient temp file the run made and removed (never a project file)
        files[src] = _state["stat"].get(src, "")
    for src in _module_sources():
        if keep(src) and os.path.isfile(src) and src not in files:
            files[src] = _state["stat"].get(src, "")
    # a dir listed while ABSENT is kept as "missing" (like a missing file): `listdir` raising made
    # the test take its empty branch, and the dir appearing later must invalidate the receipt
    dirs = {d: t for d, t in _state["dirs"].items()
            if keep(d) and (os.path.isdir(d)
                            or (t in ("missing", "notdir")
                                and not (d.startswith(tmp) and not d.startswith(top))))}
    return files, dirs


def _module_sources():
    for mod in list(sys.modules.values()):
        f = getattr(mod, "__file__", None)
        if isinstance(f, str) and f:
            src = _source_of(os.path.abspath(f))
            if src:
                yield src


def pytest_addoption(parser):
    parser.addini("keel_readset_dir", "directory where keel_readset writes this run's read set "
                  "(set by .claude/test-receipt.py)", default="")
    parser.addini("keel_readset_live", "the LIVE repo root when the run is in a frozen tree — "
                  "project code imported from there counts too (set by .claude/test-receipt.py)",
                  default="")
    parser.addini("keel_readset_tree", "the work tree the run belongs to — the repo root, or the "
                  "frozen gate tree (set by .claude/test-receipt.py)", default="")


def pytest_configure(config):
    d = config.getini("keel_readset_dir")
    if not d:  # loaded without the wrapper: drop what was buffered and go quiet
        _state["armed"] = False
        _state["first"].clear()
        _state["dirs"].clear()
        return
    _state["dir"] = d
    for src in _module_sources():  # imported before this plugin armed: token them NOW, not at exit
        _state["stat"].setdefault(src, _stat_token(src))
    _state["root"] = os.path.abspath(str(getattr(config, "rootpath", None) or config.rootdir))
    _state["tree"] = os.path.abspath(config.getini("keel_readset_tree") or _state["root"])
    bt = config.getoption("basetemp", None)
    if bt:
        _state["basetemp"] = str(bt)
    else:
        try:
            import getpass  # what pytest itself uses for pytest-of-<user>
            user = getpass.getuser()
        except Exception:  # noqa: BLE001 — no passwd entry (containers): basetemp stays unknown
            user = None
        if user:
            _state["basetemp"] = os.path.join(tempfile.gettempdir(), "pytest-of-" + user)
    skip = _skip_prefixes()
    here = os.path.dirname(os.path.abspath(__file__)) + os.sep
    # the WORK TREE (set above, never empty): project code loaded early from outside a rootdir
    # that sits below the repo (tests/pytest.ini) is still project code
    roots = tuple(r + os.sep for r in (_state["tree"], config.getini("keel_readset_live")) if r)
    for f in _EARLY:
        src = _source_of(os.path.abspath(f)) or ""
        if (src.startswith(roots) and not (src + os.sep).startswith(skip)
                and not src.startswith(here)):
            _state["early"].append(src)


def pytest_unconfigure(config):
    if not _state["armed"] or not _state["dir"]:
        return
    _state["armed"] = False
    files, dirs = collect()
    try:
        os.makedirs(_state["dir"], exist_ok=True)
        with open(os.path.join(_state["dir"], "reads-%d.txt" % os.getpid()), "w",
                  encoding="utf-8", errors="surrogateescape") as fh:
            for p, st in sorted(files.items()):
                fh.write("F\t%s\t%s\n" % (p, st))
            for p, tok in sorted(dirs.items()):
                fh.write("D\t%s\t%s\n" % (p, tok))
            for p in sorted(set(_state["early"])):
                fh.write("P\t%s\n" % p)
    except OSError:
        pass  # the wrapper sees no read set and refuses to call the receipt reusable

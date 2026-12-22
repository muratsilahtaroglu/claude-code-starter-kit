"""test-receipt.py + keel_netguard — a run is reused only on an identical tree+env+selection.

KIT-OWNED (/keel-update replaces test_keel_*.py) — never put project tests in this name.
"""
import importlib.util
import json
import os
import socket
import shutil
import subprocess
import time
import sys
import textwrap
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOL = os.path.join(ROOT, ".claude", "test-receipt.py")
PLUGDIR = os.path.join(ROOT, ".claude", "pytest_plugins")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tr = _load("keel_test_receipt", TOOL)
ng = _load("keel_netguard_under_test", os.path.join(PLUGDIR, "keel_netguard.py"))
PYTEST = "%s -m pytest" % sys.executable
pytestmark = pytest.mark.slow  # ~2 min of nested pytest runs: the gate runs it, `make test-fast` skips it


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo)] + list(args), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("ignored/\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mod.py").write_text("X = 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(
        "import sys; sys.path.insert(0, 'src')\nimport mod\n\ndef test_x():\n    assert mod.X == 1\n")
    return tmp_path


def _tool(repo, *args, env=None):
    e = dict(os.environ)
    e.pop("KEEL_TEST_ENV_KEYS", None)
    e.update(env or {})
    return subprocess.run([sys.executable, TOOL, "--root", str(repo)] + list(args), cwd=str(repo),
                          env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)


def _run(repo, *sel, env=None):
    return _tool(repo, "run", "--pytest", PYTEST, "--", *(sel or ("tests",)), env=env)


def _check(repo, *sel, env=None):
    return _tool(repo, "check", "--pytest", PYTEST, "--", *(sel or ("tests",)), env=env)


def _receipts(repo):
    store = repo / ".git" / "keel" / "test-receipts"
    return [json.loads(p.read_text()) for p in sorted(store.glob("run-*.json"))
            if not p.name.endswith(".reads.json")]


def _reads(repo):
    store = repo / ".git" / "keel" / "test-receipts"
    return json.loads(sorted(store.glob("run-*.reads.json"))[-1].read_text())["reads"]


# ------------------------------------------------------------------ fingerprints
def test_input_fingerprint_counts_uncommitted_and_untracked_but_not_ignored(repo):
    fp1, n1 = tr.input_fingerprint(str(repo))
    (repo / "ignored").mkdir()
    (repo / "ignored" / "big.txt").write_text("noise")
    (repo / "scratch").mkdir()
    (repo / "scratch" / "probe.py").write_text("noise")  # outside the default inputs
    assert tr.input_fingerprint(str(repo)) == (fp1, n1)
    (repo / "src" / "new.py").write_text("Y = 2\n")  # untracked, not ignored, inside inputs
    fp2, n2 = tr.input_fingerprint(str(repo))
    assert fp2 != fp1 and n2 == n1 + 1
    (repo / "src" / "mod.py").write_text("X = 2\n")  # an edit
    assert tr.input_fingerprint(str(repo))[0] != fp2


def test_project_input_list_and_excludes(repo):
    (repo / ".claude").mkdir()
    (repo / ".claude" / "keel-test-inputs").write_text("# c\nsrc\n!src/gen\n")
    (repo / "src" / "gen").mkdir()
    fp, _ = tr.input_fingerprint(str(repo))
    (repo / "src" / "gen" / "out.py").write_text("generated")
    (repo / "tests" / "test_a.py").write_text("changed")  # tests/ is not listed any more
    assert tr.input_fingerprint(str(repo))[0] == fp
    (repo / "src" / "mod.py").write_text("X = 3\n")
    assert tr.input_fingerprint(str(repo))[0] != fp


def test_selection_path_outside_the_inputs_is_part_of_the_fingerprint(repo):
    (repo / "scratch").mkdir()
    (repo / "scratch" / "test_probe.py").write_text("def test_p():\n    assert True\n")
    assert _run(repo, "scratch/test_probe.py").returncode == 0
    assert _check(repo, "scratch/test_probe.py").returncode == 0
    (repo / "scratch" / "test_probe.py").write_text("def test_p():\n    assert False\n")
    out = _check(repo, "scratch/test_probe.py")
    assert out.returncode == 1 and b"inputs changed" in out.stdout


def test_env_fingerprint_never_holds_a_secret_value(repo):
    (repo / ".env.example").write_text("OPENAI_API_KEY=\nDB_PASSWORD=\nMODEL_NAME=small\n")
    env = {"OPENAI_API_KEY": "sk-very-secret", "DB_PASSWORD": "", "MODEL_NAME": "large"}
    fp, detail = tr.env_fingerprint(str(repo), env, ["pytest"])
    blob = json.dumps(detail)
    assert "sk-very-secret" not in blob and "large" not in blob
    assert detail["OPENAI_API_KEY"] == "set" and detail["DB_PASSWORD"] == "empty"
    assert detail["ENV"] == "unset" and detail["MODEL_NAME"].startswith("sha:")
    # a placeholder key flipping to empty changes the fingerprint (the field 1618s→359s case)
    assert tr.env_fingerprint(str(repo), dict(env, OPENAI_API_KEY=""), ["pytest"])[0] != fp
    assert tr.env_fingerprint(str(repo), dict(env, MODEL_NAME="small"), ["pytest"])[0] != fp


def test_dotenv_keys_by_salted_content_never_by_value_or_mtime(repo):
    dotenv = repo / ".env"
    dotenv.write_text("SECRET=abc123\n")
    fp, detail = tr.env_fingerprint(str(repo), {}, ["pytest"])
    assert detail[".env"].startswith("secret-hmac:") and "abc123" not in json.dumps(detail)
    os.utime(str(dotenv), ns=(1, 1))  # touched, same bytes: same key
    assert tr.env_fingerprint(str(repo), {}, ["pytest"])[0] == fp
    dotenv.write_text("SECRET=xyz789\n")  # a rotated value of the SAME length: a new key
    assert tr.env_fingerprint(str(repo), {}, ["pytest"])[0] != fp
    salt = repo / ".git" / "keel" / "secret-salt"
    assert salt.stat().st_mode & 0o777 == 0o600 and len(salt.read_bytes()) == 32
    unsalted = __import__("hashlib").sha256(b"SECRET=xyz789\n").hexdigest()[:24]
    assert unsalted not in json.dumps(tr.env_fingerprint(str(repo), {}, ["pytest"])[1])
    os.chmod(str(dotenv), 0)
    try:  # unreadable: a token of its own, no crash
        assert tr.env_fingerprint(str(repo), {}, ["pytest"])[1][".env"] == "secret:unreadable"
    finally:
        os.chmod(str(dotenv), 0o600)


def test_an_identical_dotenv_in_another_worktree_keys_alike(repo, tmp_path_factory):
    # field: the reviewer's tree got its own .env copy — size+mtime said "environment differs"
    _commit(repo)
    wt = tmp_path_factory.mktemp("lane") / "wt"
    _git(repo, "worktree", "add", "-q", "--detach", str(wt))
    (repo / ".env").write_text("CH_API_KEY=k1\n")
    (wt / ".env").write_text("CH_API_KEY=k1\n")
    os.utime(str(wt / ".env"), ns=(5, 5))
    key = lambda r: tr.env_fingerprint(str(r), {}, ["pytest"])[0]
    assert key(repo) == key(wt)
    (wt / ".env").write_text("CH_API_KEY=k2\n")
    assert key(repo) != key(wt)


def test_a_fifo_dotenv_is_never_opened(repo):
    # verifier: a secret manager may serve .env as a named pipe — reading it blocked forever
    os.mkfifo(str(repo / ".env"))
    r = subprocess.run([sys.executable, TOOL, "--root", str(repo), "check", "--pytest", PYTEST, "--", "tests"],
                       cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    assert r.returncode == 1 and b"Traceback" not in r.stdout, r.stdout
    assert tr.env_fingerprint(str(repo), {}, ["pytest"])[1][".env"] == "secret:not-a-file"


def test_a_short_salt_is_replaced_and_an_unusable_store_runs_instead_of_crashing(repo):
    (repo / ".env").write_text("A=1\n")
    salt = repo / ".git" / "keel" / "secret-salt"
    salt.parent.mkdir(parents=True)
    salt.write_bytes(b"short")  # a crash between create and write
    os.utime(str(salt), (1, 1))
    assert _run(repo).returncode == 0 and len(salt.read_bytes()) == 32
    assert _check(repo).returncode == 0
    os.chmod(str(salt), 0)  # unreadable (another user's 0600 salt in a shared repo)
    try:
        out = _check(repo)
        assert out.returncode == 1 and b"Traceback" not in out.stdout, out.stdout
        assert b"secret salt" in out.stdout and b"unusable" in out.stdout  # the real cause, named
        r = _run(repo)  # a run meanwhile stays GREEN — no phantom "inputs changed during the run"
        assert r.returncode == 0 and b"NOT GREEN" not in r.stdout and b"GREEN" in r.stdout, r.stdout
    finally:
        os.chmod(str(salt), 0o600)


def test_racing_runs_on_a_stale_short_salt_all_end_on_one_salt(repo):
    # verifier: each racer replaced the short salt itself — some kept a salt no longer on disk
    (repo / ".env").write_text("A=1\n")
    salt = repo / ".git" / "keel" / "secret-salt"
    salt.parent.mkdir(parents=True)
    code = ("import importlib.util,sys,time;s=importlib.util.spec_from_file_location('t',%r);"
            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
            "exec('while time.time() < float(sys.argv[1]): pass');"   # start on the same instant
            "print(m.secret_token(%r,%r))") % (TOOL, str(repo), str(repo / ".env"))
    for _ in range(5):
        salt.write_bytes(b"short")
        os.utime(str(salt), (1, 1))
        go = str(time.time() + 1.0)
        ps = [subprocess.Popen([sys.executable, "-c", code, go], stdout=subprocess.PIPE) for _ in range(16)]
        toks = {p.communicate(timeout=60)[0].strip() for p in ps}
        assert len(toks) == 1 and len(salt.read_bytes()) == 32, toks


def _tool_copy():
    """A second copy of the tool in this process = a second run: its own salt cache."""
    spec = importlib.util.spec_from_file_location("tr_copy", TOOL)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _short_salt(repo):
    (repo / ".env").write_text("A=1\n")
    salt = repo / ".git" / "keel" / "secret-salt"
    salt.parent.mkdir(parents=True)
    salt.write_bytes(b"short")
    os.utime(str(salt), (1, 1))
    return salt


def test_a_late_racer_never_moves_the_fresh_salt_aside(repo, monkeypatch):
    # the race above, made certain: both have CHECKED the short salt, the second renames long after the first
    pytest.importorskip("fcntl")
    salt = _short_salt(repo)
    real, delays = os.rename, iter([0.2, 0.8])

    def slow(a, b):
        time.sleep(next(delays, 0))
        real(a, b)
    monkeypatch.setattr(os, "rename", slow)
    out = []
    ts = [threading.Thread(target=lambda m: out.append(m.secret_token(str(repo), str(repo / ".env"))), args=(m,))
          for m in (_tool_copy(), _tool_copy())]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert len(out) == 2 and len(set(out)) == 1 and len(salt.read_bytes()) == 32


def test_a_filesystem_that_cannot_lock_still_repairs_the_salt(repo, monkeypatch):
    fcntl = pytest.importorskip("fcntl")
    salt = _short_salt(repo)
    opened, closed = [], []
    ro, rc = os.open, os.close
    monkeypatch.setattr(os, "open", lambda p, *a, **k: (lambda fd: (opened.append((str(p), fd)), fd)[1])(ro(p, *a, **k)))
    monkeypatch.setattr(os, "close", lambda fd: (closed.append(fd), rc(fd))[1])

    def nolock(*a):
        raise OSError(37, "No locks available")
    monkeypatch.setattr(fcntl, "flock", nolock)
    assert _tool_copy().secret_token(str(repo), str(repo / ".env")).startswith("secret-hmac:")
    assert len(salt.read_bytes()) == 32
    lock = [fd for p, fd in opened if p.endswith(".lock")]
    assert len(lock) == 1 and lock[0] in closed


def test_a_salt_lock_that_is_never_released_does_not_hang_the_run(repo, monkeypatch):
    fcntl = pytest.importorskip("fcntl")
    salt = _short_salt(repo)
    with open(str(salt) + ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        m = _tool_copy()
        m.SALT_LOCK_S = 0.2
        t0 = time.time()
        assert m.secret_token(str(repo), str(repo / ".env")).startswith("secret-hmac:")
        assert time.time() - t0 < 20 and len(salt.read_bytes()) == 32


def test_a_salt_that_is_a_symlink_is_never_followed(repo, tmp_path):
    (repo / ".env").write_text("A=1\n")
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"x" * 32)  # 32 bytes: would be ACCEPTED as a salt if the link were followed
    salt = repo / ".git" / "keel" / "secret-salt"
    salt.parent.mkdir(parents=True)
    os.symlink(str(victim), str(salt))
    out = _check(repo)
    assert b"Traceback" not in out.stdout and b"unusable" in out.stdout, out.stdout
    assert victim.read_bytes() == b"x" * 32 and os.path.islink(str(salt))


def test_a_secret_file_git_lists_is_never_keyed_by_a_plain_hash(repo):
    # verifier: an untracked, NOT ignored secret-named file got an unsalted sha256 — testable offline
    (repo / "tests" / "my_secret.txt").write_text("hunter2\n")
    fp, n = tr.input_fingerprint(str(repo))
    plain = __import__("hashlib").sha256(b"hunter2\n").hexdigest()
    assert plain not in json.dumps(tr.fingerprint_inputs(str(repo)), default=str)
    (repo / "tests" / "my_secret.txt").write_text("hunter3\n")  # still content-keyed
    assert tr.input_fingerprint(str(repo))[0] != fp


def test_a_test_reading_dotenv_is_keyed_by_its_content_not_its_mtime(repo):
    (repo / ".env").write_text("A=1\n")
    (repo / "tests" / "test_e.py").write_text(
        "def test_e():\n    assert open('.env').read().startswith('A=')\n")
    assert _run(repo).returncode == 0
    assert "A=1" not in json.dumps(_reads(repo))
    os.utime(str(repo / ".env"), ns=(7, 7))
    assert _check(repo).returncode == 0  # touched only
    (repo / ".env").write_text("A=2\n")
    out = _check(repo)
    assert out.returncode == 1 and b".env" in out.stdout and b"A=2" not in out.stdout, out.stdout


def test_selection_noise_flags_do_not_change_the_key(repo):
    a = tr.normalize_selection(str(repo), ["tests/", "-q"])
    b = tr.normalize_selection(str(repo), ["-qq", "tests", "--tb=short", "--durations=10"])
    assert a == b == ["tests"]
    assert tr.normalize_selection(str(repo), ["tests", "-k", "x"]) != a
    assert tr.normalize_selection(str(repo), []) == ["tests"]


# ------------------------------------------------------------------ run / check
def test_green_run_is_reused_and_any_change_forces_a_run(repo):
    r = _run(repo)
    assert r.returncode == 0, r.stdout
    assert b"keel-receipt: GREEN" in r.stdout
    ok = _check(repo)
    assert ok.returncode == 0 and b"REUSE" in ok.stdout and b"reports/tests/" in ok.stdout
    assert _check(repo, "tests/", "-q").returncode == 0  # same selection, noise flag
    assert _check(repo, "tests", "-k", "x").returncode == 1  # different selection
    assert _check(repo, env={"KEEL_TEST_ENV_KEYS": "MODE", "MODE": "on"}).returncode == 1
    assert _tool(repo, "check", "--allow-network", "--pytest", PYTEST, "--", "tests").returncode == 1
    (repo / "src" / "mod.py").write_text("X = 1  # touched\n")
    out = _check(repo)
    assert out.returncode == 1 and b"inputs changed" in out.stdout


def test_red_run_is_never_reused_and_trailer_survives_qq(repo):
    (repo / "tests" / "test_b.py").write_text("def test_bad():\n    assert False\n")
    r = _run(repo, "tests", "-qq")
    assert r.returncode == 1
    log = _receipts(repo)[-1]["log"]
    text = (repo / log).read_text()
    assert "keel-receipt: NOT GREEN · rc=1 · tests=2 passed=1 failed=1" in text  # wrapper-written
    out = _check(repo, "tests")
    assert out.returncode == 1 and b"was not green" in out.stdout


def test_inputs_changing_during_the_run_poison_the_receipt(repo):
    (repo / "tests" / "test_writer.py").write_text(
        "def test_w():\n    open('src/mod.py', 'a').write('# edited mid-run\\n')\n")
    r = _run(repo)
    assert b"INPUTS CHANGED DURING THE RUN" in r.stdout
    assert b"input src/mod.py changed while the tests ran" in r.stdout  # named, never anonymous
    assert _receipts(repo)[-1]["inputs_changed_during_run"] is True
    assert _receipts(repo)[-1]["inputs_changed"] == ["src/mod.py"]
    assert _check(repo).returncode == 1
    # the case only this guard covers: the edit is reverted AFTER the run, so the tree matches
    # the receipt's (pre-run) fingerprint again — but the run itself saw the edited file
    (repo / "tests" / "test_writer.py").unlink()
    (repo / "src" / "mod.py").write_text("X = 1\n")
    (repo / "tests" / "test_writer.py").write_text(
        "def test_w():\n    open('src/mod.py', 'a').write('# edited mid-run\\n')\n")
    assert _check(repo).returncode == 1


# ------------------------------------------------------------------ frozen runs (team repos)
FROZEN = {"KEEL_TEST_FROZEN": "1"}


def _commit(repo):
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")


def test_a_frozen_run_is_not_spoiled_by_live_edits_made_while_it_runs(repo):
    # another session edits the LIVE tree mid-run (the field case: a 19-min gate, never reusable)
    (repo / "tests" / "test_writer.py").write_text(
        "import os\n\ndef test_w():\n    open(os.path.join(os.environ['LIVE'], 'src', 'mod.py'), 'a')"
        ".write('# edited mid-run\\n')\n")
    _commit(repo)
    r = _run(repo, env=dict(FROZEN, LIVE=str(repo)))
    assert r.returncode == 0 and b"GREEN" in r.stdout and b"frozen tree" in r.stdout, r.stdout
    rec = _receipts(repo)[-1]
    assert rec["frozen"] is True and rec["inputs_changed_during_run"] is False
    assert "src/mod.py" in _reads(repo)  # the frozen tree sits under .git/ — its reads still count
    assert _check(repo).returncode == 1  # the live tree is not what was tested ...
    _git(repo, "checkout", "--", "src/mod.py")
    assert _check(repo).returncode == 0  # ... and once it is again, the receipt holds
    wt = subprocess.run(["git", "-C", str(repo), "worktree", "list"], stdout=subprocess.PIPE).stdout
    assert len(wt.splitlines()) == 1  # the throwaway worktree is gone
    assert not list((repo / ".git" / "keel" / "frozen").glob("run-*"))


def test_the_frozen_tree_holds_uncommitted_untracked_and_deleted_files(repo):
    (repo / "tests" / "test_gone.py").write_text("def test_g():\n    assert False\n")
    _commit(repo)
    (repo / "tests" / "test_gone.py").unlink()  # deleted, not committed
    (repo / "src" / "mod.py").write_text("X = 2\n")  # edited, not committed
    (repo / "tests" / "test_a.py").write_text(
        "import sys; sys.path.insert(0, 'src')\nimport mod\n\ndef test_x():\n    assert mod.X == 2\n")
    (repo / "tests" / "test_new.py").write_text("def test_n():\n    pass\n")  # untracked
    r = _run(repo, env=FROZEN)
    assert r.returncode == 0, r.stdout
    assert _receipts(repo)[-1]["passed"] == 2
    assert _receipts(repo)[-1]["live_tree_moved_while_freezing"] is False
    assert _check(repo).returncode == 0


def test_ignored_data_is_read_live_and_its_change_is_caught(repo):
    (repo / "ignored").mkdir()
    (repo / "ignored" / "data.txt").write_text("a")
    (repo / "tests" / "test_d.py").write_text(
        "def test_d():\n    assert open('ignored/data.txt').read() == 'a'\n")
    _commit(repo)
    assert _run(repo, env=FROZEN).returncode == 0
    assert _check(repo).returncode == 0
    (repo / "ignored" / "data.txt").write_text("b")
    out = _check(repo)
    assert out.returncode == 1 and b"ignored/data.txt" in out.stdout


@pytest.mark.parametrize("frozen", [False, True])
def test_an_untracked_nested_repo_is_linked_when_frozen_and_keys_like_the_live_one(repo, frozen):
    # field: ~20 untracked nested repos (archive + git-init trees, ~13k files each) — git lists each
    # as ONE `dir/` entry; the frozen build crashed on it ("File exists"), so FROZEN never ran there
    nest = repo / "tests" / "vendor"
    nest.mkdir()
    (nest / "data.txt").write_text("a")
    _git(nest, "init", "-q")
    _git(nest, "add", "data.txt")
    _git(nest, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "n")
    (nest / "vmod.py").write_text("V = 1\n")  # IMPORTED: the run writes __pycache__ into the mirror
    _git(nest, "add", "vmod.py")
    (repo / "tests" / "test_v.py").write_text(
        "import sys; sys.path.insert(0, 'tests/vendor')\nimport vmod\n\n"
        "def test_v():\n    assert vmod.V == 1 and open('tests/vendor/data.txt').read() == 'a'\n")
    _git(repo, "add", "src", "tests/test_a.py", "tests/test_v.py", ".gitignore")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
    (nest / "sub").mkdir()  # a SUBDIR: linked, git would list it as an untracked file
    (nest / "sub" / "x.txt").write_text("x")
    r = _run(repo, env=FROZEN if frozen else None)
    assert r.returncode == 0 and b"GREEN" in r.stdout, r.stdout
    assert _check(repo).returncode == 0  # the frozen tree keys exactly like the live one
    assert not list((repo / ".git" / "keel" / "frozen").glob("run-*"))  # mirror gone ...
    assert (nest / ".git" / "HEAD").is_file() and (nest / "sub" / "x.txt").is_file()  # ... live kept
    (nest / "data.txt").write_text("b")  # a nested repo inside the inputs still keys the receipt
    out = _check(repo)
    assert out.returncode == 1 and b"tests/vendor/" in out.stdout, out.stdout


def test_a_live_dir_shaped_like_a_frozen_mirror_still_keys_as_itself(repo, tmp_path_factory):
    other = tmp_path_factory.mktemp("other")
    _git(other, "init", "-q")
    for n in ("a", "b"):
        (other / n).write_text(n)
    _commit(other)
    lk = repo / "tests" / "lk"
    lk.mkdir()
    for n in (".git", "a", "b"):  # every entry an absolute link into one repo — a mirror's SHAPE
        os.symlink(str(other / n), str(lk / n))
    fp = tr.input_fingerprint(str(repo))[0]
    (lk / "b").unlink()  # its own listing changed; the repo it points into did not
    assert tr.input_fingerprint(str(repo))[0] != fp


@pytest.mark.parametrize("reads_it", [False, True])
def test_an_excluded_memory_file_voids_a_receipt_only_if_a_test_read_it(repo, reads_it):
    # the kit's inputs file excludes the memory files a board sync rewrites (field: every
    # delivery→review gap voided the receipt) — the read set must still catch a test reading one
    (repo / ".claude").mkdir()
    (repo / ".claude" / "keel-test-inputs").write_text(".\n!reports\n!TASKS.md\n")
    (repo / "TASKS.md").write_text("## Now\n")
    if reads_it:
        (repo / "tests" / "test_t.py").write_text(
            "def test_t():\n    assert open('TASKS.md').read().startswith('## Now')\n")
    assert _run(repo).returncode == 0
    (repo / "TASKS.md").write_text("## Now\n- [ ] synced\n")
    out = _check(repo)
    if reads_it:
        assert out.returncode == 1 and b"TASKS.md" in out.stdout, out.stdout
    else:
        assert out.returncode == 0, out.stdout


def test_an_excluded_memory_file_read_at_import_time_still_voids_the_receipt(repo):
    # field: a helper module reads PLAN.md at IMPORT, during collection — before any test runs
    (repo / ".claude").mkdir()
    (repo / ".claude" / "keel-test-inputs").write_text(".\n!reports\n!PLAN.md\n")
    (repo / "PLAN.md").write_text("## v1\n")
    (repo / "src" / "fresh.py").write_text("from pathlib import Path\nIDS = Path('PLAN.md').read_text().split()\n")
    (repo / "tests" / "test_f.py").write_text(
        "import sys; sys.path.insert(0, 'src')\nimport fresh\n\ndef test_f():\n    assert fresh.IDS[1] == 'v1'\n")
    assert _run(repo).returncode == 0
    (repo / "PLAN.md").write_text("## v2\n")
    out = _check(repo)
    assert out.returncode == 1 and b"PLAN.md" in out.stdout, out.stdout


def test_the_kits_gitignore_ignores_a_venv_that_is_a_symlink(repo, tmp_path_factory):
    # field: `.venv/` matched the main tree's real dir but not a worktree's `.venv` SYMLINK, so
    # main → worktree said "inputs changed since it (.venv)"
    kit = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    shutil.copy(os.path.join(kit, ".gitignore"), str(repo / ".gitignore"))
    (repo / ".claude").mkdir()
    (repo / ".claude" / "keel-test-inputs").write_text(".\n")
    fp = tr.input_fingerprint(str(repo))
    for name in (".venv", "venv"):
        os.symlink(str(tmp_path_factory.mktemp("v")), str(repo / name))
    assert tr.input_fingerprint(str(repo)) == fp


def test_check_names_the_input_that_changed_since_the_receipt(repo):
    assert _run(repo).returncode == 0
    (repo / "src" / "mod.py").write_text("X = 1  # edited\n")
    out = _check(repo)
    assert out.returncode == 1 and b"inputs changed since it (src/mod.py)" in out.stdout, out.stdout


def test_a_rootdir_below_the_repo_still_sees_the_repos_data_when_frozen(repo):
    # pytest's rootdir is tests/ (its own pytest.ini); data/ lies outside it but inside the tree
    (repo / "tests" / "pytest.ini").write_text("[pytest]\n")
    (repo / "data").mkdir()
    (repo / "data" / "x.json").write_text('{"v": 1}')
    (repo / "tests" / "test_j.py").write_text(
        "import os\n\ndef test_j():\n    p = os.path.join(os.path.dirname(__file__), '..', 'data', 'x.json')\n"
        "    assert open(p).read() == '{\"v\": 1}'\n")
    _commit(repo)
    assert _run(repo, env=FROZEN).returncode == 0
    assert _check(repo).returncode == 0
    (repo / "data" / "x.json").write_text('{"v": 2}')
    out = _check(repo)
    assert out.returncode == 1 and b"data/x.json" in out.stdout, out.stdout


@pytest.mark.parametrize("shape", ["staged_rm", "staged_mv", "crlf", "assume_unchanged"])
def test_the_frozen_tree_equals_an_unchanged_live_tree(repo, shape):
    (repo / "tests" / "test_z.py").write_text("def test_z():\n    pass\n")
    if shape == "crlf":
        (repo / ".gitattributes").write_text("*.py text eol=crlf\n")
    _commit(repo)
    if shape == "staged_rm":
        _git(repo, "rm", "-q", "tests/test_z.py")
    elif shape == "staged_mv":
        _git(repo, "mv", "tests/test_z.py", "tests/test_y.py")
    elif shape == "assume_unchanged":
        (repo / "src" / "mod.py").write_text("X = 1  # local\n")
        _git(repo, "update-index", "--assume-unchanged", "src/mod.py")
    r = _run(repo, env=FROZEN)
    assert r.returncode == 0 and b"moved while it was built" not in r.stdout, r.stdout
    out = _check(repo)
    assert out.returncode == 0, out.stdout  # identical tree → REUSE, never a spurious RUN


def test_a_killed_frozen_run_removes_its_tree(repo):
    import signal
    import time
    (repo / "tests" / "test_slow.py").write_text("import time\n\ndef test_s():\n    time.sleep(60)\n")
    _commit(repo)
    e = dict(os.environ, **FROZEN)
    p = subprocess.Popen([sys.executable, TOOL, "--root", str(repo), "run", "--pytest", PYTEST, "--", "tests"],
                         cwd=str(repo), env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    frozen = repo / ".git" / "keel" / "frozen"
    for _ in range(200):
        if list(frozen.glob("run-*/tests")):
            break
        time.sleep(0.05)
    time.sleep(1.5)  # pytest is inside the sleeping test
    p.send_signal(signal.SIGTERM)
    p.wait(timeout=60)
    assert not list(frozen.glob("run-*"))
    wt = subprocess.run(["git", "-C", str(repo), "worktree", "list"], stdout=subprocess.PIPE).stdout
    assert len(wt.splitlines()) == 1


def test_a_corrupt_sidecar_inputs_field_does_not_crash_check(repo):
    assert _run(repo).returncode == 0
    store = repo / ".git" / "keel" / "test-receipts"
    side = sorted(store.glob("run-*.reads.json"))[-1]
    data = json.loads(side.read_text())
    data["inputs"] = ["not", "a", "dict"]
    side.write_text(json.dumps(data))
    (repo / "src" / "mod.py").write_text("X = 1  # edited\n")
    out = _check(repo)
    assert out.returncode == 1 and b"Traceback" not in out.stdout


@pytest.mark.parametrize("frozen", [False, True])
def test_a_dir_listed_while_absent_invalidates_when_it_appears(repo, frozen):
    # the test's empty branch ran because listdir raised; the dir appearing must force a RUN.
    # Frozen: an EMPTY untracked live dir is not carried over (git lists none) — same case.
    (repo / "tests" / "test_p.py").write_text(
        "import os\n\ndef test_p():\n    try:\n        n = len(os.listdir('data/plugins'))\n"
        "    except FileNotFoundError:\n        n = 0\n    assert n == 0\n")
    _commit(repo)
    if frozen:
        (repo / "data" / "plugins").mkdir(parents=True)
    env = FROZEN if frozen else None
    assert _run(repo, env=env).returncode == 0
    (repo / "data" / "plugins").mkdir(parents=True, exist_ok=True)
    (repo / "data" / "plugins" / "p1.py").write_text("")
    out = _check(repo)
    assert out.returncode == 1 and b"data/plugins" in out.stdout, out.stdout


def test_project_code_loaded_early_from_outside_a_sub_rootdir_is_caught(repo):
    (repo / "tests" / "pytest.ini").write_text("[pytest]\naddopts = -p earlyplug\n")
    (repo / "plugs").mkdir()
    (repo / "plugs" / "earlyplug.py").write_text("X = open('data_cfg.txt').read()\n")
    (repo / "data_cfg.txt").write_text("a")
    _commit(repo)
    r = _run(repo, env={"PYTHONPATH": str(repo / "plugs")})
    assert b"was loaded before the read set armed" in r.stdout, r.stdout
    assert _check(repo, env={"PYTHONPATH": str(repo / "plugs")}).returncode == 1


@pytest.mark.parametrize("side", [[], "x", {"reads": [1, 2], "read_dirs": {}},
                                  {"reads": {}, "read_dirs": "abc"}, {}, {"reads": None, "read_dirs": None}])
def test_a_malformed_read_set_sidecar_is_no_read_set(repo, side):
    assert _run(repo).returncode == 0
    store = repo / ".git" / "keel" / "test-receipts"
    sorted(store.glob("run-*.reads.json"))[-1].write_text(json.dumps(side))
    out = _check(repo)
    assert out.returncode == 1 and b"Traceback" not in out.stdout, out.stdout


def test_a_shadowed_conftest_stays_in_the_read_set_on_a_warm_run(repo):
    # pytest drops sys.modules["conftest"] between package-less conftests; on a WARM run the only
    # trace of app/conftest.py is its rewritten pyc (`conftest.cpython-3x-pytest-X.pyc`)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "keel-test-inputs").write_text("tests\n")  # app/ is NOT an input
    (repo / "app" / "tests").mkdir(parents=True)
    (repo / "app" / "conftest.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef n():\n    return 10\n")
    (repo / "app" / "tests" / "conftest.py").write_text("X = 1\n")
    (repo / "app" / "tests" / "test_n.py").write_text("def test_n(n):\n    assert n == 10\n")
    assert _run(repo, "app/tests").returncode == 0  # cold: writes the pycs
    assert _run(repo, "app/tests").returncode == 0  # warm
    assert "app/conftest.py" in _reads(repo)
    (repo / "app" / "conftest.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef n():\n    return 99\n")
    assert _check(repo, "app/tests").returncode == 1


def test_project_code_imported_early_from_the_live_tree_is_caught_when_frozen(repo):
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -p earlyplug\n")
    (repo / "plugs").mkdir()
    (repo / "plugs" / "earlyplug.py").write_text("X = 1\n")
    _commit(repo)
    env = dict(FROZEN, PYTHONPATH=str(repo / "plugs"))  # an ABSOLUTE path into the live tree
    r = _run(repo, env=env)
    assert b"was loaded before the read set armed" in r.stdout, r.stdout
    assert _check(repo, env={"PYTHONPATH": str(repo / "plugs")}).returncode == 1


def test_listing_a_cache_dir_does_not_spoil_frozen_reuse(repo):
    (repo / ".gitignore").write_text("ignored/\n.ruff_cache/\n")
    (repo / ".ruff_cache").mkdir()
    (repo / ".ruff_cache" / "x").write_text("")
    (repo / "tests" / "test_c.py").write_text(
        "import os\n\ndef test_c():\n    try:\n        os.listdir('.ruff_cache')\n"
        "    except FileNotFoundError:\n        pass\n")  # absent in the frozen tree: listed anyway
    _commit(repo)
    assert _run(repo, env=FROZEN).returncode == 0
    assert _check(repo).returncode == 0


@pytest.mark.parametrize("frozen", [False, True])
def test_tracked_data_in_a_cache_named_dir_is_still_read(repo, frozen):
    (repo / ".hypothesis").mkdir()
    (repo / ".hypothesis" / "cfg.txt").write_text("1")
    (repo / "tests" / "test_h.py").write_text(
        "def test_h():\n    assert open('.hypothesis/cfg.txt').read() == '1'\n")
    _commit(repo)
    assert _run(repo, env=FROZEN if frozen else None).returncode == 0
    (repo / ".hypothesis" / "cfg.txt").write_text("2")
    out = _check(repo)
    assert out.returncode == 1 and b".hypothesis/cfg.txt" in out.stdout, out.stdout


def test_a_listed_file_turning_into_a_dir_invalidates(repo):
    (repo / "data").mkdir()
    (repo / "data" / "plugins").write_text("i am a file")
    (repo / "tests" / "test_f.py").write_text(
        "import os\n\ndef test_f():\n    try:\n        os.listdir('data/plugins')\n"
        "    except NotADirectoryError:\n        pass\n")
    assert _run(repo).returncode == 0
    (repo / "data" / "plugins").unlink()
    out = _check(repo)
    assert out.returncode == 1 and b"data/plugins" in out.stdout, out.stdout


def test_a_symlinked_dir_into_another_repo_does_not_key_on_that_repos_head(repo, tmp_path_factory):
    # field: lane trees link the main checkout's .venv; hashing it ran `git rev-parse HEAD` inside
    # the link, got the MAIN repo's HEAD, and every main commit voided every lane receipt
    main = tmp_path_factory.mktemp("main")
    _git(main, "init", "-q")
    (main / ".gitignore").write_text("venvdir/\n")
    (main / "venvdir").mkdir()
    (main / "venvdir" / "marker").write_text("v")
    (main / "f.txt").write_text("1")
    _commit(main)
    os.symlink(str(main / "venvdir"), str(repo / "src" / "venv"))
    fp1 = tr.input_fingerprint(str(repo))[0]
    (main / "f.txt").write_text("2")
    _commit(main)  # a commit in the OTHER repo
    assert tr.input_fingerprint(str(repo))[0] == fp1
    # run from a git hook (GIT_DIR exported): the same answer, never the hook repo's HEAD
    e = dict(os.environ, GIT_DIR=str(repo / ".git"))
    out = subprocess.run([sys.executable, "-c", "import importlib.util as u, sys; "
                          "s = u.spec_from_file_location('t', sys.argv[1]); m = u.module_from_spec(s); "
                          "s.loader.exec_module(m); print(m.input_fingerprint(sys.argv[2])[0])",
                          TOOL, str(repo)], env=e, stdout=subprocess.PIPE, check=True)
    assert out.stdout.decode().strip() == fp1


def test_frozen_without_a_commit_refuses_and_runs_nothing(repo):
    r = _run(repo, env=FROZEN)
    assert r.returncode == 2 and b"nothing ran" in r.stdout
    assert _receipts(repo) == []


def test_no_tests_collected_is_not_green(repo):
    (repo / "empty").mkdir()
    (repo / "empty" / "README").write_text("x")
    r = _run(repo, "empty")
    assert r.returncode != 0 and b"NOT GREEN" in r.stdout
    assert _check(repo, "empty").returncode == 1


def test_a_hand_edited_receipt_cannot_vouch_for_a_different_tree(repo):
    assert _run(repo).returncode == 0
    (repo / "src" / "mod.py").write_text("X = 99\n")
    store = repo / ".git" / "keel" / "test-receipts"
    # a lane "claims" its receipt for this tree by copying fields — check recomputes, so the
    # forged input_fp must equal the REAL fingerprint of the tree to match; anything else fails
    rec = _receipts(repo)[-1]
    rec["input_fp"] = "0" * 64
    (store / "run-9999-forged.json").write_text(json.dumps(rec))
    assert _check(repo).returncode == 1


def test_external_input_marker_is_called_out_on_reuse(repo):
    (repo / "pytest.ini").write_text("[pytest]\nmarkers =\n    external_input: reads data outside\n")
    assert _run(repo).returncode == 0
    out = _check(repo)
    assert out.returncode == 0 and b"NOT covered" not in out.stdout  # registered, but no test uses it
    (repo / "tests" / "test_ext.py").write_text(
        "import pytest\n@pytest.mark.external_input\ndef test_e():\n    assert True\n")
    assert _run(repo).returncode == 0
    out = _check(repo)
    assert out.returncode == 0 and b"NOT covered: 1 test(s)" in out.stdout
    assert b"-m external_input" in out.stdout


def test_waiver_stays_open_until_a_green_gate_run(repo):
    assert _tool(repo, "waive", "--by", "owner", "--quote", "ship it now").returncode == 0
    assert b"WAIVER OPEN" in _check(repo).stdout
    assert b"open waivers: 1" in _tool(repo, "status").stdout
    assert _run(repo, "tests/test_a.py").returncode == 0  # a narrow run does not settle it
    assert b"open waivers: 1" in _tool(repo, "status").stdout
    assert _run(repo).returncode == 0  # the gate selection, green
    assert b"open waivers: 0" in _tool(repo, "status").stdout


# ------------------------------------------------------------------ kit tests in the default gate
def _kit_repo(repo, body="def test_k():\n    assert True\n"):
    (repo / ".claude").mkdir(exist_ok=True)
    (repo / ".claude" / "tool.py").write_text("V = 1\n")
    (repo / "tests" / "test_keel_tool.py").write_text(body)
    return repo


def _passed(repo):
    return _receipts(repo)[-1]["passed"]


def test_kit_tests_run_until_green_then_skip_while_the_tooling_is_unchanged(repo):
    _kit_repo(repo)
    r = _run(repo)
    assert r.returncode == 0 and b"kit tests (test_keel_*.py) included" in r.stdout and _passed(repo) == 2
    r = _run(repo)
    assert r.returncode == 0 and b"SKIPPED" in r.stdout and _passed(repo) == 1
    c = _check(repo)
    assert c.returncode == 0 and b"REUSE" in c.stdout and b"SKIPPED" in c.stdout
    (repo / "src" / "mod.py").write_text("X = 1  # product edit\n")  # not kit tooling
    assert _run(repo).returncode == 0 and _passed(repo) == 1
    (repo / ".claude" / "last-audit").write_text("2026-12-15\n")  # ritual state, not tooling
    assert _run(repo).returncode == 0 and _passed(repo) == 1
    (repo / ".claude" / "tool.py").write_text("V = 2\n")  # a tooling edit brings them back
    r = _run(repo)
    assert b"changed since their green run" in r.stdout and _passed(repo) == 2
    assert _run(repo).returncode == 0 and _passed(repo) == 1


@pytest.mark.parametrize("edit", ["Makefile", ".gitignore", "tests/conftest.py", "tests/test_keel_tool.py",
                                  ".claude/hooks/new.sh", "env"])
def test_every_kind_of_kit_input_makes_the_kit_tests_due(repo, edit):
    _kit_repo(repo)
    assert _run(repo).returncode == 0 and _passed(repo) == 2
    env = None
    if edit == "env":
        env = {"ENV": "other"}
    else:
        f = repo / edit
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text((f.read_text() if f.exists() else "") + "\n# edited\n")
    r = _run(repo, env=env)
    assert r.returncode == 0 and b"included" in r.stdout and _passed(repo) == 2, r.stdout


def test_kit_always_and_an_explicit_selection_are_never_narrowed(repo):
    _kit_repo(repo)
    assert _run(repo).returncode == 0
    r = _run(repo, env={"KEEL_KIT_TESTS": "1"})
    assert b"forced (KIT=1)" in r.stdout and _passed(repo) == 2
    r = _tool(repo, "run", "--kit", "always", "--pytest", PYTEST, "--", "tests")
    assert r.returncode == 0 and _passed(repo) == 2
    r = _run(repo, "tests/test_keel_tool.py")
    assert b"kit tests" not in r.stdout and _passed(repo) == 1  # it ran the kit test it named


def test_a_red_kit_run_never_marks_the_kit_tests_green(repo):
    _kit_repo(repo, "def test_k():\n    assert False\n")
    assert _run(repo).returncode != 0
    assert not (repo / ".git" / "keel" / "test-receipts" / "kit-green.json").exists()
    r = _run(repo)
    assert b"no green kit-test run" in r.stdout and r.returncode != 0  # still runs, still red


def test_a_gate_run_that_skipped_the_kit_tests_settles_a_waiver(repo):
    _kit_repo(repo)
    assert _run(repo).returncode == 0
    assert _tool(repo, "waive", "--by", "owner", "--quote", "ship it").returncode == 0
    assert b"open waivers: 1" in _tool(repo, "status").stdout
    r = _run(repo)
    assert b"SKIPPED" in r.stdout and b"open waivers: 0" in _tool(repo, "status").stdout


def test_a_new_project_test_or_a_readme_edit_makes_the_kit_tests_due(repo):
    # review: a kit test checks every tests/**/test_*.py has a why-line in its README — a new
    # undocumented project test must bring the kit tests back, or that check silently stops
    _kit_repo(repo)
    assert _run(repo).returncode == 0
    (repo / "tests" / "test_new.py").write_text("def test_n():\n    assert True\n")
    r = _run(repo)
    assert b"included" in r.stdout and b"tests/test_new.py" in r.stdout  # it names WHAT changed
    assert _run(repo).returncode == 0 and b"SKIPPED" in _run(repo).stdout
    (repo / "tests" / "test_new.py").write_text("def test_n():\n    assert 1\n")  # content: not kit input
    assert b"SKIPPED" in _run(repo).stdout
    (repo / "tests" / "README.md").write_text("why-lines\n")
    assert b"tests/README.md" in _run(repo).stdout


def test_check_reuses_a_run_that_also_ran_the_kit_tests(repo):
    _kit_repo(repo)
    assert _run(repo).returncode == 0  # included → stamps
    c = _check(repo)
    assert c.returncode == 0 and b"SKIPPED" in c.stdout and b"REUSE" in c.stdout, c.stdout


def test_a_symlinked_kit_path_always_runs_the_kit_tests(repo):
    shared = repo.parent / (repo.name + "-shared")
    shared.mkdir()
    (shared / "tool.py").write_text("V = 1\n")
    os.symlink(str(shared), str(repo / ".claude"))
    (repo / "tests" / "test_keel_tool.py").write_text("def test_k():\n    assert True\n")
    assert _run(repo).returncode == 0
    r = _run(repo)
    assert b"symlink" in r.stdout and _passed(repo) == 2


def test_a_hand_written_kit_ignore_never_settles_a_waiver(repo):
    _kit_repo(repo)
    assert _run(repo).returncode == 0
    assert _tool(repo, "waive", "--by", "owner", "--quote", "ship it").returncode == 0
    (repo / ".claude" / "tool.py").write_text("V = 9\n")  # the kit tests are due now
    assert _run(repo, "tests", tr.KIT_IGNORE).returncode == 0
    assert b"open waivers: 1" in _tool(repo, "status").stdout


def test_a_frozen_run_decides_on_the_tree_it_will_test(repo, tmp_path):
    _kit_repo(repo)
    assert _run(repo).returncode == 0
    snap = tmp_path / "snap"
    shutil.copytree(str(repo), str(snap), symlinks=True)
    (snap / ".claude" / "tool.py").write_text("V = 2\n")  # the snapshot differs from the live tree
    env_fp = tr.env_fingerprint(str(repo), os.environ, PYTEST.split())[0]
    raw, kit = tr.kit_plan(str(repo), ["tests"], "auto", env_fp)
    assert kit["state"] == "skipped"
    raw, kit = tr.kit_plan(str(repo), ["tests"], "auto", env_fp, fp_root=str(snap))
    assert kit["state"] == "included" and tr.KIT_IGNORE not in raw


def test_the_kit_stamp_never_holds_a_plain_hash_of_a_secret_named_file(repo):
    import hashlib
    _kit_repo(repo)
    (repo / ".claude" / "credentials.json").write_text("hunter2\n")
    assert _run(repo).returncode == 0
    stamp = (repo / ".git" / "keel" / "test-receipts" / "kit-green.json").read_text()
    assert hashlib.sha256(b"hunter2\n").hexdigest() not in stamp and "hunter2" not in stamp
    assert '"secret-hmac:' in stamp
    (repo / ".claude" / "credentials.json").write_text("hunter3\n")  # still keyed by content
    assert b".claude/credentials.json" in _run(repo).stdout


def test_the_kits_makefile_passes_kit_to_both_run_and_check():
    mk = open(os.path.join(ROOT, "Makefile"), encoding="utf-8").read()
    assert mk.count("$(if $(KIT),--kit always)") == 2


def test_receipts_live_in_the_common_git_dir_shared_by_worktrees(repo):
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    wt = repo.parent / (repo.name + "-wt")
    _git(repo, "worktree", "add", "-q", str(wt))
    assert _run(repo).returncode == 0
    assert _check(wt).returncode == 0  # same content, other worktree → the review reads it
    (wt / "src" / "mod.py").write_text("X = 5\n")
    assert _check(wt).returncode == 1


# ------------------------------------------------------------------ keel_netguard
def test_local_host_classification():
    for h in ("127.0.0.1", "127.8.9.10", "::1", "[::1]", "localhost", "api.localhost", "", None,
              "0.0.0.0", b"localhost", "::ffff:127.0.0.1"):
        assert ng.is_local_host(h), h
    for h in ("10.0.0.1", "8.8.8.8", "example.com", "localhost.evil.example", "2001:db8::1"):
        assert not ng.is_local_host(h), h


def _inner(tmp_path, body):
    (tmp_path / "test_inner.py").write_text(textwrap.dedent(body))
    env = dict(os.environ, PYTHONPATH=PLUGDIR)
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "keel_netguard", "-p",
                           "no:cacheprovider", str(tmp_path / "test_inner.py")], cwd=str(tmp_path),
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)


def test_netguard_fails_a_test_that_swallows_a_blocked_call(tmp_path):
    r = _inner(tmp_path, """
        import socket
        def test_fallback():
            try:
                socket.create_connection(("192.0.2.1", 443), timeout=0.2)  # TEST-NET, never routed
            except OSError:
                pass  # the code under test falls back silently
        def test_resolve():
            try:
                socket.getaddrinfo("catalog.example.com", 443)
            except OSError:
                pass
    """)
    assert r.returncode == 1, r.stdout
    assert b"2 errors" in r.stdout and b"keel_netguard: this test" in r.stdout


def test_netguard_lets_loopback_unix_and_marked_tests_through(tmp_path):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    t = threading.Thread(target=lambda: srv.accept()[0].close(), daemon=True)
    t.start()
    r = _inner(tmp_path, """
        import socket, pytest, keel_netguard
        def test_loopback():
            socket.create_connection(("127.0.0.1", %d), timeout=2).close()
        def test_unix(tmp_path):
            s = socket.socket(socket.AF_UNIX); s.bind(str(tmp_path / "s")); s.close()
        @pytest.mark.network
        def test_marked_is_let_out():
            assert keel_netguard._state["armed"] and keel_netguard._state["allow"]
        def test_unmarked_is_not():
            assert keel_netguard._state["armed"] and not keel_netguard._state["allow"]
    """ % port)
    srv.close()
    assert r.returncode == 0, r.stdout
    assert b"4 passed" in r.stdout


# ------------------------------------------------------------------ verifier round 1 (false-reuse cases)
def _break(repo):
    (repo / "src" / "mod.py").write_text("X = 2\n")  # test_a now fails


def test_extra_pytest_command_args_are_part_of_the_key(repo):
    (repo / "tests" / "test_trivial.py").write_text("def test_trivial():\n    assert True\n")
    _break(repo)
    r = _tool(repo, "run", "--pytest", PYTEST + " -k trivial", "--", "tests")
    assert r.returncode == 0  # only the trivial test ran
    assert _check(repo).returncode == 1  # plain check must not reuse it


@pytest.mark.parametrize("var,run_val,check_val", [
    ("PYTEST_ADDOPTS", "-k trivial", None), ("PYTHONPATH", "src", "alt")])
def test_pytest_and_python_knobs_are_in_the_env_fingerprint(repo, var, run_val, check_val):
    (repo / "tests" / "test_trivial.py").write_text("def test_trivial():\n    assert True\n")
    assert _run(repo, env={var: run_val}).returncode in (0, 1)
    env = {var: check_val} if check_val is not None else {}
    e = dict(os.environ)
    e.pop(var, None)
    e.update(env)
    out = subprocess.run([sys.executable, TOOL, "--root", str(repo), "check", "--pytest", PYTEST,
                          "--", "tests"], cwd=str(repo), env=e, stdout=subprocess.PIPE, check=False)
    assert out.returncode == 1 and var.encode() in out.stdout


def test_venv_python_is_not_collapsed_to_the_base_interpreter(tmp_path):
    venv = tmp_path / "v"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    vpy = str(venv / "bin" / "python")
    assert tr.python_of([vpy, "-m", "pytest"]) == vpy
    assert tr.packages_fingerprint(vpy) != tr.packages_fingerprint(sys.executable)


def test_two_worktrees_linking_one_venv_share_an_env_key(repo, tmp_path_factory):
    # field: lane and reviewer trees each link `.venv` to one venv — the key held each tree's
    # ABSOLUTE interpreter path (and sys.prefix/sys.path in the probe), so no tree ever reused
    shared = tmp_path_factory.mktemp("venv") / "v"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(shared)], check=True)
    _commit(repo)
    wt = tmp_path_factory.mktemp("lane") / "wt"
    _git(repo, "worktree", "add", "-q", "--detach", str(wt))
    keys, pkgs = [], []
    for root in (repo, wt):
        os.symlink(str(shared), str(root / ".venv"))
        cmd = [str(root / ".venv" / "bin" / "python"), "-m", "pytest"]
        fp, detail = tr.env_fingerprint(str(root), {}, cmd)
        keys.append(fp)
        pkgs.append(detail["<packages>"])
        assert detail["<python>"] == "<root>/.venv/bin/python", detail
    assert keys[0] == keys[1] and "unprobed" not in pkgs
    other = tmp_path_factory.mktemp("venv2") / "v"  # a DIFFERENT venv at the same relative path
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", str(other)],
                   check=True)
    os.remove(str(wt / ".venv"))
    os.symlink(str(other), str(wt / ".venv"))
    assert tr.env_fingerprint(str(wt), {}, [str(wt / ".venv" / "bin" / "python"), "-m", "pytest"])[0] != keys[0]


def test_two_worktrees_each_with_its_own_venv_never_share_an_env_key(repo, tmp_path_factory):
    # verifier: same name==version list, different CONTENT (a hand-patched or VCS-installed dist)
    # — with only `<root>` in the key the two trees keyed alike; the venv's REAL location keys apart
    _commit(repo)
    wt = tmp_path_factory.mktemp("lane") / "wt"
    _git(repo, "worktree", "add", "-q", "--detach", str(wt))
    keys = []
    for root in (repo, wt):
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")], check=True)
        keys.append(tr.env_fingerprint(str(root), {}, [str(root / ".venv" / "bin" / "python"), "-m", "pytest"])[0])
    assert keys[0] != keys[1]


def test_in_tree_interpreters_without_pyvenv_cfg_key_apart(repo, tmp_path_factory):
    # verifier: a conda-style / legacy prefix (no pyvenv.cfg) inside each tree keyed alike
    _commit(repo)
    wt = tmp_path_factory.mktemp("lane") / "wt"
    _git(repo, "worktree", "add", "-q", "--detach", str(wt))
    keys = []
    for root in (repo, wt):
        (root / "env" / "bin").mkdir(parents=True)
        os.symlink(sys.executable, str(root / "env" / "bin" / "python"))
        keys.append(tr.env_fingerprint(str(root), {}, [str(root / "env" / "bin" / "python"), "-m", "pytest"])[0])
    assert keys[0] != keys[1]


def test_ignored_local_config_override_counts_by_default(repo):
    (repo / ".gitignore").write_text("ignored/\nconfig/local.yaml\n")
    (repo / "config").mkdir()
    (repo / "config" / "local.yaml").write_text("mode: a\n")
    fp = tr.input_fingerprint(str(repo))[0]
    (repo / "config" / "local.yaml").write_text("mode: b\n")
    assert tr.input_fingerprint(str(repo))[0] != fp


def test_option_paths_and_the_selected_tests_conftest_key_the_receipt(repo):
    (repo / "scratch" / "p").mkdir(parents=True)
    (repo / "scratch" / "p" / "test_v.py").write_text("def test_v(v):\n    assert v == 1\n")
    (repo / "scratch" / "p" / "conftest.py").write_text(
        "import pytest\n@pytest.fixture\ndef v():\n    return 1\n")
    (repo / "scratch" / "p.ini").write_text("[pytest]\n")
    sel = ("scratch/p/test_v.py", "--config-file=scratch/p.ini")
    assert _run(repo, *sel).returncode == 0
    assert _check(repo, *sel).returncode == 0
    (repo / "scratch" / "p.ini").write_text("[pytest]\naddopts = -x\n")
    assert _check(repo, *sel).returncode == 1
    (repo / "scratch" / "p.ini").write_text("[pytest]\n")
    assert _check(repo, *sel).returncode == 0
    (repo / "scratch" / "p" / "conftest.py").write_text(
        "import pytest\n@pytest.fixture\ndef v():\n    return 2\n")
    assert _check(repo, *sel).returncode == 1


def test_symlink_target_and_nested_repo_content_count(repo):
    (repo / "outside.py").write_text("A = 1\n")
    os.symlink(str(repo / "outside.py"), str(repo / "src" / "link.py"))
    nested = repo / "src" / "vendor"
    nested.mkdir()
    _git(nested, "init", "-q")
    (nested / "lib.py").write_text("B = 1\n")
    fp = tr.input_fingerprint(str(repo))[0]
    (repo / "outside.py").write_text("A = 2\n")
    fp2 = tr.input_fingerprint(str(repo))[0]
    assert fp2 != fp
    (nested / "lib.py").write_text("B = 2\n")
    assert tr.input_fingerprint(str(repo))[0] != fp2


def test_all_skipped_run_is_not_green(repo):
    (repo / "tests" / "test_a.py").write_text(
        "import pytest\n@pytest.mark.skip\ndef test_s():\n    pass\n")
    r = _run(repo)
    assert b"NOT GREEN" in r.stdout and b"NOTHING PASSED" in r.stdout
    assert _check(repo).returncode == 1


def test_receipt_whose_log_is_gone_or_disowns_it_is_not_reused(repo):
    assert _run(repo).returncode == 0
    rec = _receipts(repo)[-1]
    log = repo / rec["log"]
    log.write_text(log.read_text().replace("GREEN", "edited"))
    out = _check(repo)
    assert out.returncode == 1 and b"no longer vouches" in out.stdout
    log.unlink()
    assert _check(repo).returncode == 1


def test_external_marker_found_in_a_nested_conftest(repo):
    (repo / "tests" / "unit").mkdir()
    (repo / "tests" / "unit" / "conftest.py").write_text(
        "def pytest_configure(config):\n"
        "    config.addinivalue_line('markers', 'external_input: reads outside data')\n")
    (repo / "tests" / "unit" / "test_u.py").write_text(
        "import pytest\n@pytest.mark.external_input\ndef test_u():\n    assert True\n")
    assert _run(repo).returncode == 0
    out = _check(repo)
    assert out.returncode == 0 and b"NOT covered: 1 test(s)" in out.stdout


def test_secret_key_classification_and_userinfo_stripping(repo):
    for k in ("OPENAI_API_KEY", "DB_PASSWORD", "SMTP_PWD", "DB_PW", "GITHUB_TOKEN", "SENTRY_DSN",
              "AWS_SECRET_ACCESS_KEY", "OPENAI_APIKEY"):
        assert tr.is_secret_key(k), k
    for k in ("AUTH_MODE", "SESSION_TIMEOUT", "MONKEY_MODE", "PASSAGE_ID", "DATABASE_URL", "ENV"):
        assert not tr.is_secret_key(k), k
    (repo / ".env.example").write_text("DATABASE_URL=\n")
    a = tr.env_fingerprint(str(repo), {"DATABASE_URL": "postgres://u:hunter2@db/app"}, ["x"], False)
    b = tr.env_fingerprint(str(repo), {"DATABASE_URL": "postgres://u:other@db/app"}, ["x"], False)
    c = tr.env_fingerprint(str(repo), {"DATABASE_URL": "postgres://u:hunter2@db/other"}, ["x"], False)
    assert a[0] == b[0] != c[0]
    assert "hunter2" not in json.dumps(a[1])


def test_secret_named_files_under_plus_paths_are_stat_only(repo):
    (repo / ".gitignore").write_text("config/secrets.yaml\n")
    (repo / "config").mkdir()
    f = repo / "config" / "secrets.yaml"
    f.write_text("k: v\n")
    os.chmod(str(f), 0)
    try:
        tr.input_fingerprint(str(repo))  # unreadable secret file: must not raise
    finally:
        os.chmod(str(f), 0o600)


def test_worktree_reuse_prints_a_log_path_that_exists(repo):
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    wt = repo.parent / (repo.name + "-wt2")
    _git(repo, "worktree", "add", "-q", str(wt))
    assert _run(repo).returncode == 0
    out = _check(wt).stdout.decode()
    path = out.split("re-running: ", 1)[1].split()[0]
    assert os.path.isfile(path)


def test_ascii_stdout_does_not_turn_a_green_gate_red(repo):
    r = _run(repo, env={"PYTHONIOENCODING": "ascii"})
    assert r.returncode == 0 and b"GREEN" in r.stdout


def test_non_git_directory_can_still_reuse(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_n.py").write_text("def test_n():\n    assert True\n")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "keel-test-inputs").write_text(".\n!reports\n")
    assert _run(tmp_path).returncode == 0
    assert _check(tmp_path).returncode == 0


def test_netguard_round_two(tmp_path):
    r = _inner(tmp_path, """
        import socket, pytest
        @pytest.fixture(scope="module")
        def remote():
            import keel_netguard as g
            return g._state["allow"]  # module fixture first built for a MARKED test: let out
        @pytest.mark.network
        def test_marked_with_module_fixture(remote):
            assert remote
        def test_own_hostname_is_local():
            import keel_netguard as g
            assert g.is_local_host(socket.gethostname())
        def test_gethostbyname_blocked():
            try:
                socket.gethostbyname("example.com")
            except OSError:
                pass
        def test_sendmsg_blocked():
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.sendmsg([b"x"], [], 0, ("192.0.2.1", 53))
            except OSError:
                pass
            finally:
                s.close()
    """)
    out = r.stdout.decode()
    # the two blocked tests pass their body (the code swallowed the error) and error at teardown
    assert "4 passed, 2 errors" in out, out
    assert "resolve 'example.com'" in out and "sendmsg ('192.0.2.1', 53)" in out


def test_netguard_fails_the_run_for_a_session_teardown_attempt(tmp_path):
    (tmp_path / "conftest.py").write_text(textwrap.dedent("""
        import socket, pytest
        @pytest.fixture(scope="session", autouse=True)
        def closer():
            yield
            try:
                socket.create_connection(("192.0.2.1", 80), timeout=0.2)
            except OSError:
                pass
    """))
    r = _inner(tmp_path, "def test_ok():\n    assert True\n")
    assert r.returncode == 1 and b"outside any test" in r.stdout, r.stdout


# ------------------------------------------------------------------ verifier round 2
def test_user_site_packages_are_in_the_fingerprint(tmp_path):
    base = tmp_path / "ub"
    env = dict(os.environ, PYTHONUSERBASE=str(base))
    out = subprocess.run([sys.executable, "-c",
                          "import site; print(site.ENABLE_USER_SITE); print(site.getusersitepackages())"],
                         env=env, stdout=subprocess.PIPE, check=True).stdout.decode().split("\n")
    if out[0].strip() != "True":
        # A venv without system site-packages never loads the user site: nothing to fingerprint.
        pytest.skip("this interpreter does not load user site-packages")
    site = out[1].strip()
    os.makedirs(site)
    dist = os.path.join(site, "fakedist-1.0.dist-info")
    os.makedirs(dist)
    with open(os.path.join(dist, "METADATA"), "w") as fh:
        fh.write("Metadata-Version: 2.1\nName: fakedist\nVersion: 1.0\n")
    old = os.environ.get("PYTHONUSERBASE")
    os.environ["PYTHONUSERBASE"] = str(base)
    try:
        a = tr.packages_fingerprint(sys.executable)
        os.rename(dist, os.path.join(site, "fakedist-2.0.dist-info"))
        with open(os.path.join(site, "fakedist-2.0.dist-info", "METADATA"), "w") as fh:
            fh.write("Metadata-Version: 2.1\nName: fakedist\nVersion: 2.0\n")
        assert tr.packages_fingerprint(sys.executable) != a
    finally:
        if old is None:
            os.environ.pop("PYTHONUSERBASE")
        else:
            os.environ["PYTHONUSERBASE"] = old


def test_config_file_outside_the_repo_keys_the_receipt(repo, tmp_path_factory):
    out = tmp_path_factory.mktemp("outside") / "o.ini"
    out.write_text("[pytest]\n")
    sel = ("tests", "--config-file=%s" % out)
    assert _run(repo, *sel).returncode == 0
    assert _check(repo, *sel).returncode == 0
    out.write_text("[pytest]\naddopts = -x\n")
    assert _check(repo, *sel).returncode == 1


def test_helper_beside_a_selected_test_keys_the_receipt(repo):
    (repo / "scratch" / "p").mkdir(parents=True)
    (repo / "scratch" / "p" / "helper.py").write_text("V = 1\n")
    (repo / "scratch" / "p" / "test_h.py").write_text(
        "import helper\n\ndef test_h():\n    assert helper.V == 1\n")
    assert _run(repo, "scratch/p/test_h.py").returncode == 0
    (repo / "scratch" / "p" / "helper.py").write_text("V = 2\n")
    assert _check(repo, "scratch/p/test_h.py").returncode == 1


def test_ignored_symlinked_dir_under_plus_path_is_followed(repo, tmp_path_factory):
    target = tmp_path_factory.mktemp("shared")
    (target / "v.txt").write_text("1")
    (repo / ".gitignore").write_text("config/shared\n")
    (repo / "config").mkdir()
    os.symlink(str(target), str(repo / "config" / "shared"))
    fp = tr.input_fingerprint(str(repo))[0]
    (target / "v.txt").write_text("2")
    assert tr.input_fingerprint(str(repo))[0] != fp


def test_env_wrapper_resolves_and_unknown_wrappers_refuse_reuse(repo, tmp_path):
    assert tr.python_of(["env", "FOO=1", sys.executable, "-m", "pytest"]) == sys.executable
    fake = tmp_path / "runner"
    fake.write_bytes(b"\x7fELF not a script")
    fake.chmod(0o755)
    assert tr.python_of([str(fake), "run", "pytest"]) is None
    out = _tool(repo, "check", "--pytest", str(fake) + " run pytest", "--", "tests")
    assert out.returncode == 1 and b"cannot identify the interpreter" in out.stdout
    # a shell wrapper that really runs pytest: the run is GREEN, but nothing can vouch for
    # which environment it used, so a check must still refuse to reuse it
    sh = tmp_path / "wrap.sh"
    sh.write_text('#!/bin/sh\nexec "%s" -m pytest "$@"\n' % sys.executable)
    sh.chmod(0o755)
    assert tr.python_of([str(sh)]) is None
    assert _tool(repo, "run", "--pytest", str(sh), "--", "tests").returncode == 0
    out = _tool(repo, "check", "--pytest", str(sh), "--", "tests")
    assert out.returncode == 1 and b"cannot identify the interpreter" in out.stdout


def test_a_red_receipt_edited_to_green_is_not_vouched_by_its_not_green_trailer(repo):
    (repo / "tests" / "test_b.py").write_text("def test_bad():\n    assert False\n")
    _run(repo)
    store = repo / ".git" / "keel" / "test-receipts"
    p = sorted(x for x in store.glob("run-*.json") if not x.name.endswith(".reads.json"))[-1]
    rec = json.loads(p.read_text())
    rec.update(rc=0, failed=0)
    p.write_text(json.dumps(rec))
    assert _check(repo).returncode == 1


def test_secret_named_SOURCE_files_are_hashed_by_content(repo):
    f = repo / "tests" / "test_token.py"
    f.write_text("def test_t():\n    assert 1\n")
    fp = tr.input_fingerprint(str(repo))[0]
    st = os.stat(str(f))
    f.write_text("def test_t():\n    assert 0\n")  # same size
    os.utime(str(f), ns=(st.st_atime_ns, st.st_mtime_ns))  # mtime restored (cp -p / rsync -a)
    assert tr.input_fingerprint(str(repo))[0] != fp


def test_session_teardown_attempt_reaches_the_wrapper_through_the_channel(repo):
    (repo / "tests" / "conftest.py").write_text(textwrap.dedent("""
        import socket, pytest
        @pytest.fixture(scope="session", autouse=True)
        def closer():
            yield
            try:
                socket.create_connection(("192.0.2.1", 80), timeout=0.2)
            except OSError:
                pass
    """))
    r = _run(repo)
    assert b"NOT GREEN" in r.stdout and b"NETWORK ATTEMPTED OUTSIDE ANY TEST" in r.stdout
    assert _receipts(repo)[-1]["network_attempts_outside_tests"] == 1
    assert _check(repo).returncode == 1


def test_network_attempt_outside_tests_is_never_green_even_with_rc_0():
    # under xdist the worker's exit status is lost, so rc can be 0 — the recorded count decides
    rec = {"kind": "run", "rc": 0, "passed": 3, "failed": 0, "errors": 0,
           "network_attempts_outside_tests": 1}
    assert not tr.is_green(rec)
    rec["network_attempts_outside_tests"] = 0
    assert tr.is_green(rec)


# ------------------------------------------------------------------ round 3: the READ SET
# "which files can a test depend on" is an open class (three verifier rounds kept finding the next
# unlisted path), so the run records what it read and `check` re-hashes exactly that.
def _ok_then_changed(repo, edit, *sel):
    assert _run(repo, *sel).returncode == 0
    assert _check(repo, *sel).returncode == 0
    edit()
    out = _check(repo, *sel)
    assert out.returncode == 1 and b"READ changed" in out.stdout, out.stdout
    return out


def test_flat_layout_module_at_the_root(repo):
    (repo / "app.py").write_text("V = 1\n")
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = .\n")
    (repo / "tests" / "test_app.py").write_text("import app\n\ndef test_app():\n    assert app.V == 1\n")
    _ok_then_changed(repo, lambda: (repo / "app.py").write_text("V = 2\n"))


def test_pythonpath_ini_directory(repo):
    (repo / "lib").mkdir()
    (repo / "lib" / "blib.py").write_text("V = 1\n")
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = lib\n")
    (repo / "tests" / "test_b.py").write_text("import blib\n\ndef test_b():\n    assert blib.V == 1\n")
    _ok_then_changed(repo, lambda: (repo / "lib" / "blib.py").write_text("V = 2\n"))


def test_helper_one_package_up(repo):
    pkg = repo / "scratch" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (repo / "scratch" / "helper.py").write_text("V = 1\n")
    (pkg / "test_h.py").write_text("import helper\n\ndef test_h():\n    assert helper.V == 1\n")
    _ok_then_changed(repo, lambda: (repo / "scratch" / "helper.py").write_text("V = 2\n"),
                     "scratch/pkg/test_h.py")


def test_code_imported_from_outside_the_repo(repo):
    # NOT under pytest's basetemp: the read set treats that tree as pytest's own scratch
    import pathlib
    import shutil
    import tempfile
    ext = pathlib.Path(tempfile.mkdtemp(prefix="keel-editable-"))
    try:
        (ext / "extlib.py").write_text("V = 1\n")
        (repo / "tests" / "test_e.py").write_text(
            "import extlib\n\ndef test_e():\n    assert extlib.V == 1\n")
        env = {"PYTHONPATH": str(ext)}  # stands in for an editable install / .pth path
        assert _run(repo, env=env).returncode == 0
        assert _check(repo, env=env).returncode == 0
        (ext / "extlib.py").write_text("V = 2\n")
        assert _check(repo, env=env).returncode == 1
    finally:
        shutil.rmtree(str(ext), ignore_errors=True)


def test_data_read_by_path_and_new_files_in_a_listed_folder(repo):
    (repo / "data").mkdir()
    (repo / "data" / "a.json").write_text("1")
    (repo / "tests" / "test_d.py").write_text(
        "import os\n\ndef test_d():\n    assert open('data/a.json').read() == '1'\n"
        "    assert len(os.listdir('data')) >= 1\n")
    _ok_then_changed(repo, lambda: (repo / "data" / "a.json").write_text("2"))
    (repo / "data" / "a.json").write_text("1")
    assert _run(repo).returncode == 0
    (repo / "data" / "b.json").write_text("new")  # a new file in a folder a test listed
    assert _check(repo).returncode == 1


def test_option_directories_are_never_walked_and_unreadable_files_do_not_crash(repo):
    specs = tr.selection_specs(str(repo), ["tests", "--rootdir=/usr/share", "--basetemp", "/usr"])
    assert not any(s in ("/usr/share", "/usr") or s.startswith("..") for s in specs), specs
    f = repo / "src" / "locked.py"
    f.write_text("x")
    os.chmod(str(f), 0)
    try:
        fp, _ = tr.input_fingerprint(str(repo))
        assert fp
    finally:
        os.chmod(str(f), 0o600)


def test_the_package_probe_never_runs_repo_code(repo):
    # a root module named like a stdlib one would also break pytest itself, so the point is
    # narrower: `check` must not EXECUTE repo code while fingerprinting the environment
    (repo / "csv.py").write_text("open('PROBE_RAN', 'w').close()\n")
    _, detail = tr.env_fingerprint(str(repo), dict(os.environ), [sys.executable, "-m", "pytest"])
    assert detail["<packages>"] not in ("unprobed", "unresolved")
    assert not (repo / "PROBE_RAN").exists()


def test_nested_pytest_does_not_inherit_the_report_channel(repo):
    (repo / "tests" / "test_nested.py").write_text(textwrap.dedent('''
        import os, subprocess, sys
        def test_nested(tmp_path):
            (tmp_path / "conftest.py").write_text(
                "import socket, pytest\\n"
                "@pytest.fixture(scope='session', autouse=True)\\n"
                "def c():\\n    yield\\n    try:\\n"
                "        socket.create_connection(('192.0.2.1', 80), timeout=0.2)\\n"
                "    except OSError:\\n        pass\\n")
            (tmp_path / "test_i.py").write_text("def test_i():\\n    pass\\n")
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "keel_netguard",
                                str(tmp_path)], cwd=str(tmp_path), capture_output=True)
            assert r.returncode == 1  # the inner run is red on its own...
    '''))
    r = _run(repo)
    assert b"keel-receipt: GREEN" in r.stdout, r.stdout  # ...and does not redden the outer one


def test_exit_time_network_call_is_reported(repo):
    (repo / "tests" / "conftest.py").write_text(textwrap.dedent("""
        import atexit, socket
        def _flush():
            try:
                socket.create_connection(("192.0.2.1", 443), timeout=0.2)
            except OSError:
                pass
        atexit.register(_flush)  # registered after the guard: runs first at exit
    """))
    r = _run(repo)
    assert b"NETWORK ATTEMPTED OUTSIDE ANY TEST" in r.stdout and b"NOT GREEN" in r.stdout


def test_xdist_run_records_its_read_set_and_worker_hits(repo):
    pytest.importorskip("xdist")
    (repo / "src" / "w.py").write_text("V = 1\n")
    for i in range(4):
        (repo / "tests" / ("test_w%d.py" % i)).write_text(
            "import sys; sys.path.insert(0, 'src')\nimport w\n\ndef test_w():\n    assert w.V == 1\n")
    assert _run(repo, "tests", "-n", "2", "-p", "no:randomly").returncode == 0
    assert _receipts(repo)[-1]["read_set"] is True
    assert "src/w.py" in _reads(repo)
    assert _check(repo, "tests", "-n", "2", "-p", "no:randomly").returncode == 0
    (repo / "tests" / "conftest.py").write_text(textwrap.dedent("""
        import socket, pytest
        @pytest.fixture(scope="session", autouse=True)
        def closer():
            yield
            try:
                socket.create_connection(("192.0.2.1", 80), timeout=0.2)
            except OSError:
                pass
    """))
    r = _run(repo, "tests", "-n", "2", "-p", "no:randomly")
    assert b"NETWORK ATTEMPTED OUTSIDE ANY TEST" in r.stdout and b"NOT GREEN" in r.stdout


def test_run_without_a_read_set_is_not_reused(repo):
    assert _run(repo).returncode == 0
    store = repo / ".git" / "keel" / "test-receipts"
    p = sorted(x for x in store.glob("run-*.json") if not x.name.endswith(".reads.json"))[-1]
    rec = json.loads(p.read_text())
    rec["read_set"] = False
    p.write_text(json.dumps(rec))
    out = _check(repo)
    assert out.returncode == 1 and b"no read set" in out.stdout


def test_module_imported_by_a_conftest_before_the_hook_is_armed(repo):
    (repo / "src" / "cfhelper.py").write_text("V = 1\n")
    (repo / "tests" / "conftest.py").write_text(
        "import sys; sys.path.insert(0, 'src')\nimport cfhelper\nimport pytest\n\n"
        "@pytest.fixture\ndef v():\n    return cfhelper.V\n")
    (repo / "tests" / "test_cf.py").write_text("def test_cf(v):\n    assert v == 1\n")
    rec_ok = _run(repo).returncode == 0
    assert rec_ok
    assert "src/cfhelper.py" in _reads(repo)


# ------------------------------------------------------------------ round 4: the read set's edges
def test_conftest_reading_config_at_import_time(repo):
    (repo / "ext").mkdir()
    (repo / "ext" / "cfg").write_text("ok")
    (repo / "tests" / "conftest.py").write_text("CFG = open('ext/cfg').read()\n")
    (repo / "tests" / "test_c.py").write_text(
        "from conftest import CFG\n\ndef test_c():\n    assert CFG == 'ok'\n")
    _ok_then_changed(repo, lambda: (repo / "ext" / "cfg").write_text("no"))


def test_parametrize_over_a_glob_sees_a_new_case_file(repo):
    cases = repo / "ext" / "cases"
    cases.mkdir(parents=True)
    for i in range(2):
        (cases / ("c%d.txt" % i)).write_text("ok")
    (repo / "tests" / "test_g.py").write_text(
        "import glob, pytest\n\n@pytest.mark.parametrize('p', sorted(glob.glob('ext/cases/*.txt')))\n"
        "def test_g(p):\n    assert open(p).read() == 'ok'\n")
    assert _run(repo).returncode == 0
    assert _check(repo).returncode == 0
    (cases / "c9.txt").write_text("bad")  # a new golden case
    out = _check(repo)
    assert out.returncode == 1 and b"ext/cases/" in out.stdout


def test_a_file_changed_while_the_tests_ran_poisons_the_receipt(repo):
    (repo / "ext").mkdir()
    (repo / "ext" / "cfg").write_text("ok")
    (repo / "tests" / "test_m.py").write_text(textwrap.dedent("""
        import subprocess, time
        VAL = open('ext/cfg').read()
        def test_m():
            assert VAL == 'ok'
            time.sleep(0.01)
            subprocess.run(['sh', '-c', 'echo no > ext/cfg'], check=True)  # another process
    """))
    r = _run(repo)
    assert b"changed while the tests ran" in r.stdout and b"NOT GREEN" in r.stdout
    assert _check(repo).returncode == 1


@pytest.mark.parametrize("connect", ["'ext/db'", "'file:ext/db?mode=ro', uri=True"])
def test_sqlite_database_is_in_the_read_set(repo, connect):
    import sqlite3
    (repo / "ext").mkdir()
    db = str(repo / "ext" / "db")
    con = sqlite3.connect(db)
    con.execute("create table t(v)")
    con.execute("insert into t values (1)")
    con.commit()
    con.close()
    (repo / "tests" / "test_s.py").write_text(
        "import sqlite3\n\ndef test_s():\n    c = sqlite3.connect(%s)\n" % connect +
        "    assert c.execute('select v from t').fetchone()[0] == 1\n    c.close()\n")

    def edit():
        c = sqlite3.connect(db)
        c.execute("update t set v = 2")
        c.commit()
        c.close()
    _ok_then_changed(repo, edit)


def test_a_file_read_then_rewritten_by_the_test_stays_in_the_set(repo):
    (repo / "ext").mkdir()
    (repo / "ext" / "state").write_text("1")
    (repo / "tests" / "test_rw.py").write_text(
        "def test_rw():\n    v = open('ext/state').read()\n    assert v == '1'\n"
        "    open('ext/state', 'w').write(v)\n")
    r = _run(repo)
    assert "ext/state" in _reads(repo)
    # rewritten with the same bytes, but its mtime moved during the run: never reusable
    assert b"changed while the tests ran" in r.stdout


def test_temp_dir_data_and_symlinks_into_it_are_kept(repo, tmp_path_factory):
    # data outside pytest's basetemp but in the system temp dir still counts
    import tempfile
    d = tempfile.mkdtemp(prefix="keel-rs-")
    try:
        with open(os.path.join(d, "v.txt"), "w") as fh:
            fh.write("ok")
        (repo / "ext").mkdir()
        os.symlink(os.path.join(d, "v.txt"), str(repo / "ext" / "link.txt"))
        (repo / "tests" / "test_t.py").write_text(
            "def test_t():\n    assert open(%r).read() == 'ok'\n" % os.path.join(d, "v.txt"))

        def edit():
            with open(os.path.join(d, "v.txt"), "w") as fh:
                fh.write("no")
        _ok_then_changed(repo, edit)  # direct read of a temp-dir file
        with open(os.path.join(d, "v.txt"), "w") as fh:
            fh.write("ok")
        (repo / "tests" / "test_t.py").write_text(
            "def test_t():\n    assert open('ext/link.txt').read() == 'ok'\n")
        _ok_then_changed(repo, edit)  # through an in-repo symlink into the temp dir
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def test_a_read_file_deleted_during_the_run_and_recreated_later(repo):
    (repo / "ext").mkdir()
    (repo / "ext" / "once").write_text("ok")
    (repo / "tests" / "test_once.py").write_text(
        "import os\n\ndef test_once():\n    assert open('ext/once').read() == 'ok'\n"
        "    os.remove('ext/once')\n")
    r = _run(repo)
    assert b"NOT GREEN" in r.stdout  # it changed (vanished) while the tests ran


def test_a_cached_module_edited_while_the_tests_ran(repo):
    # flat layout, warm __pycache__: the import opens only the .pyc, so the SOURCE must be stat-ed
    # at that moment — hashing it after the run would record an edit the tests never saw
    (repo / "app.py").write_text("V = 1\n")
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = .\n")
    (repo / "tests" / "test_app.py").write_text("import app\n\ndef test_app():\n    assert app.V == 1\n")
    assert _run(repo).returncode == 0  # warms app's .pyc
    (repo / "tests" / "test_app.py").write_text(textwrap.dedent("""
        import subprocess, time
        import app
        def test_app():
            assert app.V == 1
            time.sleep(0.01)
            subprocess.run(['sh', '-c', 'echo "V = 2" > app.py'], check=True)  # another process
    """))
    r = _run(repo)
    assert b"changed while the tests ran" in r.stdout and b"NOT GREEN" in r.stdout, r.stdout
    assert _check(repo).returncode == 1


def test_a_listed_directory_changed_while_the_tests_ran(repo):
    cases = repo / "ext" / "cases"
    cases.mkdir(parents=True)
    (cases / "c1.txt").write_text("ok")
    (repo / "tests" / "test_g.py").write_text(textwrap.dedent("""
        import glob, subprocess, pytest
        @pytest.mark.parametrize('p', sorted(glob.glob('ext/cases/*.txt')))
        def test_g(p):
            assert open(p).read() == 'ok'
            subprocess.run(['sh', '-c', 'echo bad > ext/cases/c2.txt'], check=True)  # another process
    """))
    r = _run(repo)
    assert b"changed while the tests ran" in r.stdout and b"NOT GREEN" in r.stdout, r.stdout
    assert _check(repo).returncode == 1


def test_sqlite_uri_paths_map_to_the_file():
    rs = _load("keel_readset_under_test", os.path.join(PLUGDIR, "keel_readset.py"))
    rs._state["armed"] = False  # importing it registered an audit hook in THIS process
    assert rs._sqlite_path("file:ext/db?mode=ro") == "ext/db"
    assert rs._sqlite_path("file:///abs/db%20x?mode=ro#f") == "/abs/db x"
    assert rs._sqlite_path("plain/db") == "plain/db"


def test_a_listing_made_through_a_file_descriptor_is_recorded(repo):
    cases = repo / "ext" / "cases"
    cases.mkdir(parents=True)
    (cases / "c1.txt").write_text("ok")
    (repo / "tests" / "test_fw.py").write_text(textwrap.dedent("""
        import os, pytest
        CASES = sorted(os.path.join(d, f) for d, _, fs, _ in os.fwalk('ext/cases') for f in fs)
        @pytest.mark.parametrize('p', CASES)
        def test_fw(p):
            assert open(p).read() == 'ok'
    """))
    assert _run(repo).returncode == 0
    assert _check(repo).returncode == 0
    (cases / "c9.txt").write_text("bad")
    out = _check(repo)
    assert out.returncode == 1 and b"ext/cases/" in out.stdout, out.stdout


def test_project_plugin_loaded_before_the_read_set_makes_the_run_non_reusable(repo):
    # ini addopts precede the command line: `-p localplug` imports BEFORE keel_readset, so its
    # import-time reads are unseen — the run must say so and refuse reuse (fail-safe)
    (repo / "ext").mkdir()
    (repo / "ext" / "cfg").write_text("ok")
    (repo / "localplug.py").write_text("CFG = open('ext/cfg').read()\n")
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = .\naddopts = -p localplug\n")
    (repo / "tests" / "test_lp.py").write_text(
        "import localplug\n\ndef test_lp():\n    assert localplug.CFG == 'ok'\n")
    r = _run(repo)
    assert r.returncode == 0 and b"loaded before the read set armed" in r.stdout, r.stdout
    out = _check(repo)
    assert out.returncode == 1, out.stdout


def test_a_launcher_script_outside_the_repo_is_not_mistaken_for_preloaded_project_code(repo):
    # `make test` runs the `pytest` console script: its __main__ is loaded before arming but is
    # not project code — the run must stay reusable (the preload check once matched everything)
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix="keel-launcher-")
    try:
        launcher = os.path.join(d, "pytest")
        with open(launcher, "w") as fh:
            fh.write("#!%s\nimport sys, pytest\nsys.exit(pytest.console_main())\n" % sys.executable)
        os.chmod(launcher, 0o755)
        r = _tool(repo, "run", "--pytest", launcher, "--", "tests")
        assert r.returncode == 0 and b"loaded before" not in r.stdout, r.stdout
        assert _tool(repo, "check", "--pytest", launcher, "--", "tests").returncode == 0
    finally:
        shutil.rmtree(d, ignore_errors=True)

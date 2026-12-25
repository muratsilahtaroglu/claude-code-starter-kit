"""The throwaway-copy tool (.claude/temp-copy.py): a copy never outlives its use, and nothing else is deleted."""
import importlib.util
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOL = ROOT / ".claude" / "temp-copy.py"
spec = importlib.util.spec_from_file_location("keel_temp_copy", str(TOOL))
tc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tc)
pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX process handling")


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t"] + list(args),
                          check=True, stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A project, a temp folder and an environment that sees nothing of the machine running the tests."""

    def __init__(self, tmp):
        self.repo, self.tmp, home = tmp / "work" / "my-proj", tmp / "tmp", tmp / "home"
        for d in (self.repo / "src", self.tmp, home):
            d.mkdir(parents=True)
        for name, body in (("src/a.py", "FIX = 1\n"), ("CLAUDE.md", "# my-proj constitution\n"), ("README.md", "r\n"),
                           ("Makefile", "all:\n"), (".gitignore", ".venv/\nnode_modules/\n.env\nbig/\n")):
            (self.repo / name).write_text(body)
        git(self.repo, "init", "-q")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "one")
        self.sid = "11111111-2222-3333-4444-555555555555"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CLAUDE", "GIT_", "KEEL_")) and k != "PYTHONPATH"}
        self.env.update(HOME=str(home), TMPDIR=str(self.tmp), CLAUDE_CODE_TMPDIR=str(self.tmp),
                        CLAUDE_PID=str(os.getpid()), CLAUDE_CODE_SESSION_ID=self.sid)
        self.sessions = self.tmp / ("claude-%d" % os.getuid()) / re.sub(r"[^A-Za-z0-9]", "-",
                                                                       os.path.realpath(str(self.repo)))
        self.pad = self.sessions / self.sid / "scratchpad"

    def cmd(self, *args):
        return [sys.executable, str(TOOL)] + list(args)

    def __call__(self, *args, cwd=None, **env):
        return subprocess.run(self.cmd(*args), cwd=str(cwd or self.repo), env=dict(self.env, **env),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def copies(self):
        return [p for p in self.tmp.rglob(tc.MARKER)]

    def records(self):
        return sorted((self.repo / ".git" / "keel" / "copies").glob("*.json"))

    def edit(self, **change):
        """Rewrite the only copy's record and marker, as time or a crash would leave them."""
        rec = json.loads(self.records()[0].read_text())
        rec.update(change)
        for p in (self.records()[0], pathlib.Path(rec["dir"]) / tc.MARKER):
            p.write_text(json.dumps(rec))
        return rec


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


DEAD = [{"pid": 2 ** 22 + 12345, "start": "1"}]


# ---------------------------------------------------------------- run
@pytest.mark.parametrize("script,rc", [("exit 0", 0), ("exit 7", 7), ("kill -KILL $$", 137),
                                       ("mkdir -p ro/x; touch ro/x/f; chmod 500 ro/x; chmod 000 ro; exit 3", 3)])
def test_run_returns_the_commands_code_and_leaves_nothing(box, script, rc):
    r = box("run", "--", "sh", "-c", script)
    assert (r.returncode, box.copies(), box.records()) == (rc, [], []), r.stderr


def test_the_command_runs_in_a_copy_without_a_remote_and_the_live_tree_is_untouched(box):
    git(box.repo, "remote", "add", "origin", "https://example.invalid/x")
    r = box("run", "--", "sh", "-c", 'echo "FIX = 0" > src/a.py; git add -A; git -c user.name=a -c user.email=a@a '
                                     'commit -qm x; git stash list; git remote; pwd; echo $KEEL_SOURCE')
    assert r.returncode == 0, r.stderr
    where, source = r.stdout.split()  # no remote and no stash line came before
    assert where != source and os.path.basename(where) == "my-proj"
    assert (box.repo / "src/a.py").read_text() == "FIX = 1\n" and git(box.repo, "status", "--porcelain") == ""


def test_a_command_that_does_not_exist_is_the_tools_failure(box):
    r = box("run", "--", "no-such-command-x")
    assert r.returncode == tc.TOOL_FAILED and box.copies() == [] and "no-such-command-x" in r.stderr


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_a_signal_stops_the_command_and_still_deletes(box, sig):
    p = subprocess.Popen(box.cmd("run", "--", "sh", "-c", "echo up; exec sleep 60"), cwd=str(box.repo), env=box.env,
                         stdout=subprocess.PIPE)
    assert p.stdout.readline() == b"up\n"
    p.send_signal(sig)
    assert p.wait(timeout=20) == 128 + sig
    assert box.copies() == [] and box.records() == []


def test_kill_9_leaves_a_known_copy_that_the_next_run_deletes(box):
    p = subprocess.Popen(box.cmd("run", "--", "sh", "-c", "echo up; exec sleep 60"), cwd=str(box.repo), env=box.env,
                         stdout=subprocess.PIPE)
    p.stdout.readline()
    end = time.time() + 10
    while len(json.loads(box.records()[0].read_text())["owners"]) < 2 and time.time() < end:
        time.sleep(0.05)
    p.kill()
    p.wait()
    child = json.loads(box.records()[0].read_text())["owners"][1]["pid"]
    assert box("sweep").stdout.startswith("deleted 0"), "the command still runs in it"
    os.kill(child, signal.SIGKILL)
    end = time.time() + 10
    while tc.pid_alive(child, "") and time.time() < end:
        time.sleep(0.05)
    if tc.pid_alive(child, ""):
        pytest.skip("nobody reaps orphans in this container")
    assert box("run", "--", "true").returncode == 0
    assert box.copies() == [] and box.records() == []


# ---------------------------------------------------------------- contents
def test_ignored_environments_are_linked_and_deleting_does_not_follow_them(box):
    for d in (".venv", "ui/node_modules", "big"):
        (box.repo / d).mkdir(parents=True)
        (box.repo / d / "keep").write_text("k")
    (box.repo / "ui/index.js").write_text("j")
    git(box.repo, "add", "-A")
    git(box.repo, "commit", "-qm", "ui")
    r = box("run", "--", "sh", "-c", "ls -d .venv ui/node_modules big; git status --porcelain; test -L .venv")
    assert r.returncode == 0 and sorted(r.stdout.split()) == [".venv", "ui/node_modules"], r.stdout + r.stderr
    assert (box.repo / ".venv/keep").exists() and (box.repo / "ui/node_modules/keep").exists()
    assert box("run", "--no-link", "--", "test", "-e", ".venv").returncode == 1


def test_with_changes_takes_edits_new_files_and_deletions_but_no_secret(box):
    (box.repo / "src/a.py").write_text("FIX = 2\n")
    (box.repo / "new.py").write_text("n\n")
    (box.repo / "README.md").unlink()
    (box.repo / "server.pem").write_text("TOPSECRET")
    (box.repo / "conf").mkdir()
    (box.repo / "conf/.env.prod").write_text("TOPSECRET")
    r = box("run", "--with-changes", "--", "sh", "-c", "cat src/a.py new.py; ls README.md; grep -rl TOPSECRET . ; true")
    assert r.stdout == "FIX = 2\nn\n", r.stdout
    assert "server.pem (a secret file)" in r.stderr and "conf/.env.prod (a secret file)" in r.stderr
    assert "TOPSECRET" not in r.stderr
    assert box("run", "--", "cat", "src/a.py").stdout == "FIX = 1\n"


def test_a_secret_cannot_be_linked_either(box):
    (box.repo / ".env").write_text("K=1")
    r = box("run", "--link", ".env", "--", "true")
    assert r.returncode == tc.TOOL_FAILED and "neither copied nor linked" in r.stderr and box.copies() == []


def test_base_builds_an_older_commit(box):
    (box.repo / "src/a.py").write_text("FIX = 2\n")
    git(box.repo, "commit", "-qam", "two")
    assert box("run", "--base", "HEAD~1", "--", "cat", "src/a.py").stdout == "FIX = 1\n"
    assert box("run", "--base", "nope", "--", "true").returncode == tc.TOOL_FAILED


def test_an_editable_install_of_the_live_source_is_said_aloud(box):
    sp = box.repo / ".venv/lib/python3.8/site-packages"
    sp.mkdir(parents=True)
    assert "WARNING" not in box("run", "--", "true").stderr
    (sp / "proj.pth").write_text(os.path.realpath(str(box.repo / "src")))
    assert "editable install of the LIVE source" in box("run", "--", "true").stderr


def test_an_absolute_pythonpath_into_the_live_tree_moves_to_the_copy(box):
    live = os.path.realpath(str(box.repo / "src"))
    r = box("run", "--", sys.executable, "-c", "import os, a; print(os.environ['PYTHONPATH'], a.__file__)",
            PYTHONPATH=live + os.pathsep + "/elsewhere")
    assert r.returncode == 0 and live not in r.stdout and "/elsewhere" in r.stdout, r.stdout + r.stderr


def test_a_git_hooks_environment_does_not_leak_into_the_copy(box):
    r = box("run", "--", "git", "rev-parse", "--absolute-git-dir", GIT_DIR=str(box.repo / ".git"),
            GIT_INDEX_FILE=str(box.repo / ".git/index"))
    assert r.returncode == 0 and "/work/" not in r.stdout, r.stdout + r.stderr


# ---------------------------------------------------------------- where
def test_copies_go_to_the_sessions_scratchpad_else_to_one_private_folder_per_project(box):
    out = box("run", "--", "pwd").stdout
    assert re.search(r"/tmp/keel-copies-\d+/my-proj-[0-9a-f]{8}/[^/]+/my-proj$", out.strip()), out
    assert (box.tmp / ("keel-copies-%d" % os.getuid())).stat().st_mode & 0o077 == 0
    box.pad.mkdir(parents=True)
    assert box("run", "--", "pwd").stdout.startswith(os.path.realpath(str(box.pad)) + "/keel-copies/")


def test_no_copy_inside_the_project(box):
    (box.repo / "t").mkdir()
    r = box("run", "--", "true", KEEL_COPY_DIR=str(box.repo / "t"))
    assert r.returncode == tc.TOOL_FAILED and "inside the project" in r.stderr


# ---------------------------------------------------------------- new / reset / drop
def test_one_tree_serves_a_round_of_removals(box):
    (box.repo / ".venv").mkdir()
    copy = pathlib.Path(box("new").stdout.strip())
    for i in range(3):
        (copy / "src/a.py").write_text("broken %d\n" % i)
        (copy / "junk").write_text("j")
        (copy / "src/__pycache__").mkdir()
        git(copy, "add", "-A")
        git(copy, "commit", "-qm", "own %d" % i)
        assert box("reset", str(copy / "src")).returncode == 0
        assert (copy / "src/a.py").read_text() == "FIX = 1\n" and not (copy / "junk").exists()
        assert not (copy / "src/__pycache__").exists() and (copy / ".venv").is_symlink()
    assert len(box.copies()) == 1
    r = box("drop", ".", cwd=copy)
    assert r.returncode == tc.TOOL_FAILED and copy.exists()  # not under the shell's feet
    assert box("drop", str(copy)).returncode == 0 and box.copies() == [] and box.records() == []


def test_drop_refuses_a_running_sessions_copy_and_any_folder_without_the_marker(box):
    copy = box("new").stdout.strip()
    r = box("drop", copy, CLAUDE_CODE_SESSION_ID="99999999-2222-3333-4444-555555555555")
    assert r.returncode == tc.TOOL_FAILED and os.path.isdir(copy)
    hand = box.tmp / "hand"
    hand.mkdir()
    assert box("drop", str(hand)).returncode == tc.TOOL_FAILED and hand.exists()


# ---------------------------------------------------------------- sweep
@pytest.mark.parametrize("age,dirty,goes", [(2, "", False), (30, "", True), (30, "file", False), (30, "commit", False)])
def test_sweep_of_a_new_copy_whose_session_ended(box, age, dirty, goes):
    copy = pathlib.Path(box("new").stdout.strip())
    if dirty:
        (copy / "work.txt").write_text("w")
    if dirty == "commit":
        git(copy, "add", "-A")
        git(copy, "commit", "-qm", "w")
    box.edit(owners=DEAD, used=time.time() - age * 3600)
    box("sweep")
    assert copy.exists() is not goes
    if dirty:
        assert ("commit(s) of its own" if dirty == "commit" else "1 changed file(s)") in box("list").stdout


def test_an_older_base_is_not_work_of_the_copy(box):
    git(box.repo, "commit", "-q", "--allow-empty", "-m", "two")
    copy = box("new", "--base", "HEAD~1").stdout.strip()
    box.edit(owners=DEAD, used=0)
    box("sweep")
    assert not os.path.exists(copy)


def test_sweep_needs_the_marker_and_the_same_machine(box):
    for change in ({"host": "another"}, {"id": "forged"}, {"common": "/elsewhere"}):
        copy = box("new").stdout.strip()
        rec = box.edit(owners=DEAD, used=0, kind="run")
        if "host" in change:
            box.records()[0].write_text(json.dumps(dict(rec, **change)))
        else:
            (pathlib.Path(rec["dir"]) / tc.MARKER).write_text(json.dumps(dict(rec, **change)))
        assert "kept 1" in box("sweep").stdout and os.path.isdir(copy), change
        box.edit(host=rec["host"], id=rec["id"], common=rec["common"])
        box("sweep")
        assert not os.path.exists(copy)


def test_a_record_pointing_at_somebody_elses_folder_deletes_nothing(box):
    box("new")
    victim = box.tmp / "victim"
    victim.mkdir()
    rec = json.loads(box.records()[0].read_text())
    box.records()[0].write_text(json.dumps(dict(rec, dir=str(victim), tree=str(victim), owners=DEAD, used=0,
                                                kind="run")))
    box("sweep")
    assert victim.exists()


def test_a_recycled_pid_does_not_keep_a_copy_alive(box):
    copy = box("new").stdout.strip()
    box.edit(kind="run", owners=[{"pid": os.getpid(), "start": "1"}])
    box("sweep")
    assert not os.path.exists(copy)


# ---------------------------------------------------------------- list / hook
def hand_copy(box, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    git(box.repo.parent, "clone", "-q", str(box.repo), str(dst))
    return dst


def test_list_finds_every_place_says_who_and_deletes_nothing(box):
    other = "77777777-2222-3333-4444-555555555555"
    hand_copy(box, box.pad / "a")
    hand_copy(box, box.sessions / other / "scratchpad" / "deep" / "b")
    hand_copy(box, box.repo.parent / "old copy")
    (box.tmp / "lint_my_proj_x1").mkdir()
    (box.tmp / "somebody-elses").mkdir()
    (box.tmp / "my-project").mkdir()
    git(box.repo, "worktree", "add", "-q", "--detach", str(box.tmp / "wt"))
    sibling = box.repo.parent / "sibling"  # another project from the same template: same names, own history
    sibling.mkdir()
    for n in ("CLAUDE.md", "README.md", "Makefile", ".gitignore"):
        (sibling / n).write_text("# other\n")
    git(sibling, "init", "-q")
    (box.repo / ".claude").mkdir()
    (box.repo / ".claude/agent-team-sessions").write_text(other + " core 2026-01-01\n")
    cfg = box.tmp / "cfg"
    (cfg / "sessions").mkdir(parents=True)
    (cfg / "sessions/1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": other}))
    out = box("list", CLAUDE_CONFIG_DIR=str(cfg)).stdout
    assert "Not made with it (never deleted by it): 5" in out, out
    assert "session 11111111 (this one)" in out and "session 77777777 @core (running)" in out
    for part in ("old copy", "lint_my_proj_x1", "/wt ", "maker unknown"):
        assert part in out
    for part in ("somebody-elses", "my-project", "sibling"):
        assert part not in out
    assert (box.pad / "a").exists() and (box.repo.parent / "old copy").exists()
    assert "no running process seen" in box("list").stdout


def test_thousands_of_copies_do_not_slow_the_session_start_down(box, monkeypatch):
    """Field: 3,219 copies; comparing each with each took 3 s on top of the scan. CPU time, not the clock."""
    many = ["%s/%s/scratchpad/c%d" % (box.sessions, box.sid, i) for i in range(6000)]
    monkeypatch.setattr(tc, "in_sessions", lambda *a: (many + [many[0] + "/sub"], True))
    monkeypatch.setenv("TMPDIR", str(box.tmp))
    root, common = tc.repo_of(str(box.repo))
    t = time.process_time()
    found, _ = tc.outside(root, common, 5)
    assert len(found) == 6000 and time.process_time() - t < 1.0


def test_a_hard_linked_clone_frees_only_its_own_bytes(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "f").write_bytes(b"x" * 500000)
    os.link(str(a / "f"), str(b / "f"))
    assert tc.disk_use([str(b)], 5)[0] < 100000
    assert 400000 < tc.disk_use([str(a), str(b)], 5)[0] < 900000


def test_the_newest_change_ignores_git_objects(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "f").write_text("x")
    (tmp_path / ".git/o").write_text("x")
    os.utime(str(tmp_path / "f"), (1000, 1000))
    assert tc.disk_use([str(tmp_path)], 5)[1] == 1000


def test_the_session_start_line_speaks_only_above_a_limit(box):
    hand_copy(box, box.pad / "a")
    hand_copy(box, box.pad / "b")
    start = lambda: box("--hook", box.sid, CLAUDE_PROJECT_DIR=str(box.repo))  # noqa: E731
    assert start().stdout == ""
    (box.repo / ".claude").mkdir()
    (box.repo / ".claude/keel-caps").write_text("COPIES=1  # tight\n")
    line = start().stdout
    assert line.startswith("[keel] 2 copies") and "2 from this session" in line and line.count("\n") == 1, line
    (box.repo / ".claude/keel-caps").write_text("COPIES=0\nCOPY_GB=0\n")
    assert start().stdout == ""
    assert box("--hook", box.sid, cwd=box.tmp, CLAUDE_PROJECT_DIR=str(box.tmp)).returncode == 0  # not a repository


def test_session_start_calls_it(box):
    for i in range(21):
        d = box.pad / ("c%d" % i)
        d.mkdir(parents=True)
        for n in ("CLAUDE.md", "README.md", "Makefile"):
            (d / n).write_text("x")
    r = subprocess.run(["bash", str(ROOT / ".claude/hooks/session-start-reground.sh")], cwd=str(box.repo),
                       env=dict(box.env, CLAUDE_PROJECT_DIR=str(box.repo)), stdout=subprocess.PIPE,
                       input=json.dumps({"source": "startup", "session_id": box.sid}), universal_newlines=True)
    assert "[keel] 21 copies" in r.stdout and "21 from this session" in r.stdout, r.stdout


# ---------------------------------------------------------------- check
def test_check_is_silent_when_every_file_is_in_a_commit(box):
    c = hand_copy(box, box.pad / "a")
    (c / ".venv").symlink_to(box.repo)
    (c / "src/__pycache__").mkdir()
    (c / "src/__pycache__/a.pyc").write_bytes(b"x")
    r = box("check", str(c))
    assert (r.returncode, r.stdout) == (0, ""), r.stdout + r.stderr


@pytest.mark.parametrize("case,word", [("file", "IN NO COMMIT"), ("commit", "ONLY IN ITS OWN HISTORY"),
                                       ("stash", "ONLY IN ITS OWN HISTORY"), ("staged", "STAGED"),
                                       ("loose", "IN NO COMMIT"), ("nested", "NESTED REPOSITORY"),
                                       ("report", "NAMED AS EVIDENCE in reports/r.md"), ("unreadable", "NOT READABLE")])
def test_check_names_what_would_be_lost(box, case, word):
    c = hand_copy(box, box.pad / "a")
    f = c / "src/a.py"
    if case in ("file", "loose"):
        f.write_text("only here\n")
    if case == "loose":  # the live repo HOLDS the blob, but no commit does: git gc may drop it
        git(box.repo, "hash-object", "-w", str(f))
    if case == "commit":
        f.write_text("c\n")
        git(c, "commit", "-qam", "own")
        git(c, "reset", "-q", "--hard", "HEAD~1")
    if case == "stash":
        f.write_text("s\n")
        git(c, "stash")
    if case == "staged":
        f.write_text("s\n")
        git(c, "add", "-A")
        f.write_text("FIX = 1\n")
    if case == "nested":
        (c / "sub").mkdir()
        git(c / "sub", "init", "-q")
    if case == "report":
        (box.repo / "reports").mkdir()
        (box.repo / "reports/r.md").write_text("probe: `%s/x.py`\n" % os.path.realpath(str(c)))
        git(box.repo, "add", "-A")
    if case == "unreadable":
        if os.getuid() == 0:
            pytest.skip("root reads everything")
        f.chmod(0)
    r = box("check", str(c))
    assert r.returncode == 1 and word in r.stdout, r.stdout + r.stderr
    assert word in box("list", "--check").stdout or case not in ("file", "commit", "stash", "staged")


def test_check_never_opens_a_secret(box, monkeypatch):
    c = hand_copy(box, box.pad / "a")
    for n in (".env", "x.key", ".env.example"):
        (c / n).write_text("K")
    opened = []
    real = tc.object_id
    monkeypatch.setattr(tc, "object_id", lambda p, a: opened.append(os.path.basename(p)) or real(p, a))
    out = tc.check_one(str(box.repo), str(c), set(), "sha1")
    assert sum("SECRET FILE (not opened)" in x for x in out) == 2
    assert ".env.example" in opened and not {".env", "x.key"} & set(opened)


def test_check_refuses_the_live_project(box):
    assert box("check", str(box.repo)).returncode == tc.TOOL_FAILED
    assert box("check", str(box.repo.parent)).returncode == tc.TOOL_FAILED

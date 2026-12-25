"""The throwaway-copy tool (.claude/temp-copy.py): a copy never outlives its use, and nothing else is deleted.

Every path given to the tool here lies in the test's own folder, never "/" or another real one: when one of its safety
checks is broken, or removed on purpose to prove a test, the damage must stay in that folder."""
import importlib.util
import json
import os
import pathlib
import re
import shutil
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
                        CLAUDE_CODE_SESSION_ID=self.sid)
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

    def start(self, script, *options, **kw):
        """`run` in the background; returns after the command printed its first line."""
        p = subprocess.Popen(self.cmd("run", *(options + ("--", "sh", "-c", script))), cwd=str(self.repo), env=self.env,
                             stdout=subprocess.PIPE, **kw)
        p.first = p.stdout.readline().decode().strip()
        return p

    def leftover(self):
        """A copy as `run` leaves it when it is killed with -9 and its command is gone."""
        p = self.start("echo $$; exec sleep 60")
        p.kill()
        p.wait()
        os.kill(int(p.first), signal.SIGKILL)
        rec = json.loads(self.records()[-1].read_text())
        wait_for(lambda: not tc.in_use(rec))
        return pathlib.Path(rec["dir"])

    def mark(self, copy, **change):
        """Damage the marker inside a copy."""
        p = copy / tc.MARKER
        p.write_text(json.dumps(dict(json.loads(p.read_text()), **change)))


def wait_for(what, seconds=15):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.05)


@pytest.fixture
def box(tmp_path, monkeypatch):
    b = Box(tmp_path)
    for k in [k for k in os.environ if k.startswith(("CLAUDE", "GIT_", "KEEL_"))]:  # for the tests that call tc itself
        monkeypatch.delenv(k)
    for k in ("HOME", "TMPDIR", "CLAUDE_CODE_TMPDIR", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.setenv(k, b.env[k])
    monkeypatch.setattr(tc.tempfile, "tempdir", None)  # Python remembers the folder it found first
    return b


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


@pytest.mark.parametrize("args", [("run", "--", "no-such-command-x"), ("run",), ("run", "--nonsense", "--", "true"),
                                  ("nonsense",), (), ("drop", "no-such-copy"),
                                  ("run", "--with-changes", "--base", "HEAD~0", "--", "true")])
def test_a_failure_of_the_tool_never_looks_like_the_commands(box, args):
    r = box(*args)
    assert r.returncode == tc.TOOL_FAILED and r.stderr and box.copies() == [] and box.records() == []


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT])
def test_a_signal_stops_the_command_and_still_deletes(box, sig):
    p = box.start("echo up; exec sleep 60")
    p.send_signal(sig)
    assert p.wait(timeout=20) == 128 + sig
    assert box.copies() == [] and box.records() == []


def test_the_command_hears_the_signal_and_nohup_stays_in_force(box):
    note = box.tmp / "note"
    p = box.start("trap 'echo heard > %s; exit 0' TERM; echo up; while :; do sleep 0.1; done" % note)
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=20) == 143 and note.read_text() == "heard\n"
    p = box.start("echo up; sleep 1; echo end", preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
    p.send_signal(signal.SIGHUP)
    assert p.stdout.read() == b"end\n" and p.wait(timeout=20) == 0


def test_a_command_that_ignores_the_signal_is_killed(box):
    p = box.start("trap '' TERM; echo $$; while :; do sleep 0.2; done")
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=20) == 128 + signal.SIGTERM and box.copies() == []
    with pytest.raises(ProcessLookupError):
        os.kill(int(p.first), 0)


def test_ctrl_c_in_a_terminal_lets_the_command_clean_up(box):
    """The terminal sends SIGINT to both; a second one from the tool would cut the cleanup short."""
    note = box.tmp / "note"
    p = box.start("trap 'trap \"exit 9\" INT; sleep 0.6; echo cleaned > %s; exit 1' INT; echo up; "
                  "while :; do sleep 0.1; done" % note, start_new_session=True)
    os.killpg(p.pid, signal.SIGINT)
    assert p.wait(timeout=20) == 130 and note.read_text() == "cleaned\n" and box.copies() == []


@pytest.mark.parametrize("kind", ["run", "new"])
@pytest.mark.parametrize("step", ["clone", "reset"])
def test_a_signal_while_the_copy_is_being_made_leaves_nothing(box, kind, step):
    """git is slowed down at one step; the signal arrives in it."""
    fake, seen, ran = box.tmp / "bin", box.tmp / "seen", box.tmp / "ran"
    fake.mkdir()
    real = shutil.which("git")
    (fake / "git").write_text('#!/bin/sh\nfor a; do [ "$a" = %s ] && { : > %s; sleep 1; }; done\nexec %s "$@"\n'
                              % (step, seen, real))
    (fake / "git").chmod(0o755)
    p = subprocess.Popen(box.cmd(*([kind] + (["--", "touch", str(ran)] if kind == "run" else []))), cwd=str(box.repo),
                         env=dict(box.env, PATH=str(fake) + os.pathsep + box.env["PATH"]), stdout=subprocess.PIPE)
    wait_for(seen.exists)
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=20) == 143 and p.stdout.read() == b"" and not ran.exists()
    assert box.copies() == [] and box.records() == []


def test_kill_9_leaves_a_known_copy_that_the_next_run_deletes(box):
    p = box.start("echo $$; exec sleep 60")
    p.kill()
    p.wait()
    r = box("sweep")
    assert r.stdout.startswith("deleted 0; kept 1") and "in use" in r.stdout, "the command still runs in it"
    assert "in use" in box("list").stdout
    os.kill(int(p.first), signal.SIGKILL)
    rec = json.loads(box.records()[0].read_text())
    wait_for(lambda: not tc.in_use(rec))
    assert box("run", "--", "true").returncode == 0
    assert box.copies() == [] and box.records() == []


def test_a_process_the_command_left_behind_keeps_the_copy(box):
    r = box("run", "--", "sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!")
    assert r.returncode == 0 and "still uses" in r.stderr and len(box.copies()) == 1
    assert box("sweep").stdout.startswith("deleted 0")
    os.kill(int(r.stdout), signal.SIGKILL)
    rec = json.loads(box.records()[0].read_text())
    wait_for(lambda: not tc.in_use(rec))
    assert box("sweep").stdout.startswith("deleted 1") and box.copies() == []


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc")
@pytest.mark.parametrize("how", ["stands in it", "file open", "program"])
def test_a_process_that_holds_no_lock_is_seen_too(box, how):
    """Python closes inherited files in what it starts, so the lock does not reach a grandchild."""
    code = ("import os, shutil, subprocess; shutil.copy(shutil.which('sleep'), 'srv'); "
            "p = subprocess.Popen([%s, '60'], stdout=%s, stderr=subprocess.DEVNULL, cwd=%r); print(p.pid)"
            % {"stands in it": ("'sleep'", "subprocess.DEVNULL", None),
               "file open": ("'sleep'", "open('log', 'w')", "/"),
               "program": ("os.path.abspath('srv')", "subprocess.DEVNULL", "/")}[how])
    r = box("run", "--", sys.executable, "-c", code)
    assert r.returncode == 0 and "still uses" in r.stderr and len(box.copies()) == 1, r.stdout + r.stderr
    assert box("sweep").stdout.startswith("deleted 0")
    os.kill(int(r.stdout), signal.SIGKILL)
    wait_for(lambda: box("sweep").stdout.startswith("deleted 1"))


def test_cleaning_up_never_replaces_the_commands_code(box):
    r = box("run", "--", "sh", "-c", 'cd /; rm -rf "$(dirname "$KEEL_COPY")"; exit 3')
    assert (r.returncode, box.copies(), box.records()) == (3, [], []), r.stderr


@pytest.mark.parametrize("swap", ["link", "folder", "marker gone", "lock is a folder"])
def test_run_deletes_nothing_the_command_put_in_the_copys_place(box, swap):
    """Found in review: the end of `run` believed the path it knew from the start."""
    victim = box.tmp / "victim"
    (victim / "sub").mkdir(parents=True)
    (victim / "precious").write_text("p")
    r = box("run", "--", "sh", "-c", {
        "link": 'd=$(dirname "$KEEL_COPY"); cd /; mv "$d" "%s"; ln -s "%s" "$d"; exit 3' % (box.tmp / "moved", victim),
        "folder": 'd=$(dirname "$KEEL_COPY"); cd /; mv "$d" "%s"; cp -r "%s" "$d"; exit 3' % (box.tmp / "moved",
                                                                                            victim),
        "marker gone": "rm ../%s; exit 3" % tc.MARKER,
        "lock is a folder": "rm ../%s; mkdir ../%s; exit 3" % (tc.LOCK, tc.LOCK)}[swap])
    assert r.returncode == 3 and "delete" in r.stderr, r.stderr
    d = pathlib.Path(json.loads(box.records()[0].read_text())["dir"])
    assert sorted(os.listdir(str(victim))) == ["precious", "sub"] and d.exists()
    assert swap != "folder" or (d / "precious").exists()
    r = box("sweep")
    assert r.returncode == 0 and "kept 1" in r.stdout and d.exists() and (victim / "precious").exists()


def test_delete_reads_the_marker_itself(box):
    """No caller can skip it: all four ways to delete a copy end here."""
    copy = box.leftover()
    root, common = tc.repo_of(str(box.repo))
    m = tc.records(common)[0][0]
    box.mark(copy, id="forged")
    assert tc.delete(common, m) is False and (copy / "my-proj/src/a.py").exists()


def test_the_lock_alone_keeps_a_copy(box):
    """Where /proc shows nothing (another container), only the inherited lock tells that a process still runs."""
    r = box("run", "--", "sh", "-c", "cd /; sleep 60 >/dev/null 2>&1 & echo $!")
    assert r.returncode == 0 and "still uses" in r.stderr and len(box.copies()) == 1
    os.kill(int(r.stdout), signal.SIGKILL)
    wait_for(lambda: box("sweep").stdout.startswith("deleted 1"))


def test_the_sweep_of_another_run_may_win_the_race(box, monkeypatch, capsys):
    """Between closing its lock and taking it again, a run can lose its copy to another run's sweep."""
    box.leftover()
    root, common = tc.repo_of(str(box.repo))
    m = tc.records(common)[0][0]
    real, calls = tc.grab, []

    def grab(d):
        if not calls:
            calls.append(d)
            tc.delete(common, m)
        return real(d)

    monkeypatch.setattr(tc, "grab", grab)
    tc.finish(common, m)
    assert calls and capsys.readouterr().err == "" and box.copies() == [] and box.records() == []


def test_a_very_deep_tree_is_deleted(box):
    r = box("run", "--", sys.executable, "-c", "import os\nfor i in range(3000): os.mkdir('d'); os.chdir('d')")
    assert (r.returncode, box.copies(), box.records()) == (0, [], []), r.stderr[-300:]


def test_one_odd_copy_does_not_stop_the_others(box, monkeypatch):
    box.leftover(), box.start("echo up; exec sleep 60").kill()
    root, common = tc.repo_of(str(box.repo))
    monkeypatch.setattr(tc, "grab", lambda d: 1 / 0)
    gone, kept = tc.sweep(root, common)
    assert gone == 0 and all("ZeroDivisionError" in why for _, why in kept)


def test_pwd_is_the_copy(box):
    code = "import os; print(os.environ['PWD'] == os.getcwd(), os.environ.get('OLDPWD'))"
    r = box("run", "--", sys.executable, "-c", code, PWD=str(box.repo), OLDPWD=str(box.repo))
    assert r.stdout == "True None\n"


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


@pytest.mark.parametrize("was,now", [("folder", "link"), ("link", "folder"), ("link", "file"), ("file", "link")])
def test_with_changes_never_writes_or_deletes_through_a_link(box, was, now):
    """Found in review: `src` turned into a link to a folder outside, and the copy's git files were written THERE."""
    out = box.tmp / "outside"
    out.mkdir()
    (out / "a.py").write_text("OUTSIDE\n")
    (out / "b.py").write_text("OUTSIDE\n")
    p = box.repo / "thing"

    def put(kind):
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.exists():
            shutil.rmtree(str(p))
        if kind == "link":
            p.symlink_to(out)
        elif kind == "file":
            p.write_text("file\n")
        else:
            p.mkdir()
            (p / "a.py").write_text("in the project\n")

    put(was)
    git(box.repo, "add", "-A")
    git(box.repo, "commit", "-qm", was)
    put(now)
    r = box("run", "--with-changes", "--", "sh", "-c", "test -L thing && echo link; test -f thing && echo file; "
                                                       "test -L thing || { test -d thing && cat thing/a.py; }; true")
    assert r.stdout == {"link": "link\n", "file": "file\n", "folder": "in the project\n"}[now], r.stdout + r.stderr
    assert sorted(os.listdir(str(out))) == ["a.py", "b.py"]
    assert (out / "a.py").read_text() == (out / "b.py").read_text() == "OUTSIDE\n"


def test_with_changes_takes_what_git_status_alone_would_miss(box):
    odd = os.fsencode(str(box.repo)) + b"/n\xff \n.txt"
    with open(odd, "wb") as fh:
        fh.write(b"odd\n")
    git(box.repo, "update-index", "--assume-unchanged", "src/a.py")
    (box.repo / "src/a.py").write_text("FIX = 3\n")
    (box.repo / "big").mkdir()
    (box.repo / "big/forced").write_text("f\n")
    (box.repo / "big/ignored").write_text("i\n")
    git(box.repo, "add", "-f", "big/forced")
    (box.repo / ".git/info").mkdir(exist_ok=True)
    (box.repo / ".git/info/exclude").write_text("private.txt\n")
    (box.repo / "private.txt").write_text("p\n")
    (box.tmp / "my-ignores").write_text("mine.txt\n")
    git(box.repo, "config", "core.excludesFile", str(box.tmp / "my-ignores"))
    (box.repo / "mine.txt").write_text("m\n")
    git(box.repo, "init", "-q", "sub")
    before = git(box.repo, "status", "--porcelain")
    r = box("run", "--with-changes", "--", "sh", "-c",
            "cat src/a.py n*.txt big/*; ls private.txt mine.txt; git status --porcelain")
    assert r.stdout == "FIX = 3\nodd\nf\n", r.stdout + r.stderr
    assert "sub/ (a repository of its own)" in r.stderr and "left out: private" not in r.stderr
    assert git(box.repo, "status", "--porcelain") == before


def test_a_committed_secret_comes_in_its_committed_version(box):
    (box.repo / "secrets.json").write_text("committed\n")
    git(box.repo, "add", "-A")
    git(box.repo, "commit", "-qm", "s")
    (box.repo / "secrets.json").write_text("LIVEVALUE\n")
    (box.repo / "plain.txt").symlink_to(".env.prod")
    r = box("run", "--with-changes", "--", "sh", "-c",
            "cat secrets.json; ls plain.txt; git log --all -p | grep LIVEVALUE")
    assert r.stdout == "committed\n" and "plain.txt (a secret file)" in r.stderr, r.stdout + r.stderr
    assert "has 2 file(s) NOT as they are" in r.stderr
    assert "committed version used: secrets.json" in r.stderr and "left out: secrets.json" not in r.stderr
    (box.repo / "secrets.json").unlink()
    assert "deleted there" in box("run", "--with-changes", "--", "true").stderr


@pytest.mark.parametrize("name", [".env", ".env.prod", "a/prod.env", "x.pem", "x.key.bak", "id_ed25519", ".netrc",
                                  ".npmrc", "credentials", "aws/credentials.json", "secrets/x",
                                  "service-account-1.json", "service_account.json", "secret.yml",
                                  "env.production", "X.PEM", "store.jks",
                                  "prod.env.local", "app.env.bak", ".git-credentials", "gcp-credentials.json",
                                  "client_secret.json", "db-secrets.yaml", "prod.secrets.yml", "aws_credentials",
                                  "my-service-account.json", "credentials/prod.json", ".env.d/x", ".vault_pass",
                                  ".my.cnf", ".dockercfg", "kubeconfig", "token.json", "server.pk8", ".env.py",
                                  "secrets/README.md", "secrets/x.py", "a/secrets/x", "a/.ssh/config", "apikey.txt",
                                  "deploy/secrets/prod.sh", "deploy/secrets/dump.sql", "dbPassword.txt",
                                  "api_key.txt", "private_key.json",
                                  "password.txt", "passwords.csv", "clientSecret.json", "awsCredentials.json",
                                  "prod.tfvars", ".aws/config", ".kube/config", ".docker/config.json", "env.prod.sh",
                                  "secrets.sh", "conf/credentials.php"])
def test_names_that_count_as_secret(name):
    assert tc.is_secret(name)


@pytest.mark.parametrize("name", [".env.example", "keys.py", "environment.md", "secretary.md", "docs/security.md",
                                  "src/credentials.py", "monkey", "env.test.ts", "tokenizer.json", ".env.sample",
                                  "docs/client-secrets.md", "src/credentials/main.go", ".secrets.baseline",
                                  "hooks/scan-secrets.sh", "env.sh", "docker/Dockerfile", "keyboard.json",
                                  "src/secrets/manager.py", "lib/api_key.ex", "views/password.ejs", "id_rsa_test.go",
                                  "locales/resetPassword.json", "design/tokens.json", ".aws/task-definition.json",
                                  "img/password.svg"])
def test_names_that_do_not(name):
    assert not tc.is_secret(name)


@pytest.mark.parametrize("what", [".env", "big", "big2", "big3", "big4", "alias", "hop"])
def test_a_secret_cannot_be_linked_either(box, what):
    for d in ("big/deep", "big2/secrets"):
        (box.repo / d).mkdir(parents=True)
    (box.repo / ".env").write_text("K=1")
    (box.repo / "big/deep/.env").write_text("K=1")
    (box.repo / "big2/secrets/x").write_text("K=1")
    (box.repo / "alias").symlink_to(".env")
    (box.repo / "hop").symlink_to("alias")
    (box.repo / "big4/deep/.gnupg").mkdir(parents=True)
    (box.repo / "big4/deep/.gnupg/ring").write_text("K=1")
    (box.repo / "big3").mkdir()
    (box.repo / "big3/ext").symlink_to(box.repo / "big")
    (box.repo / "big3/loop").symlink_to(box.repo / "big3")
    r = box("run", "--link", what, "--", "true")
    assert r.returncode == tc.TOOL_FAILED and "neither copied nor linked" in r.stderr and box.copies() == []


def test_a_folder_that_links_to_itself_can_be_linked(box):
    (box.repo / "big/sub").mkdir(parents=True)
    for i in range(6):  # every link doubles the paths of a walk that does not remember where it was
        (box.repo / "big/sub" / ("l%d" % i)).symlink_to(box.repo / "big")
    assert box("run", "--link", "big", "--", "test", "-L", "big/sub/l0").returncode == 0


def test_a_project_with_a_name_of_the_tool_is_refused(box):
    os.rename(str(box.repo), str(box.repo.parent / tc.BASE))
    box.repo = box.repo.parent / tc.BASE
    r = box("run", "--", "true")
    assert r.returncode == tc.TOOL_FAILED and "uses that name" in r.stderr and box.copies() == []


def test_link_takes_only_paths_of_the_project(box):
    (box.repo / "big").mkdir()
    (box.repo / "big/data").write_text("d\n")
    assert box("run", "--link", "big/", "--", "cat", "big/data").stdout == "d\n"
    for bad in ("../x", str(box.tmp), ".", "missing"):
        assert box("run", "--link", bad, "--", "true").returncode == tc.TOOL_FAILED
    assert (box.repo / "big/data").exists()


def test_a_link_is_never_made_through_a_link_of_the_commit(box):
    """The commit has `ui` as a link to a folder outside, the live tree a real folder with node_modules in it."""
    out = box.tmp / "outside"
    out.mkdir()
    (box.repo / "ui").symlink_to(out)
    git(box.repo, "add", "-A")
    git(box.repo, "commit", "-qm", "ui is a link")
    (box.repo / "ui").unlink()
    (box.repo / "ui/node_modules").mkdir(parents=True)
    (box.repo / "ui/node_modules/m.js").write_text("m")
    r = box("run", "--link", "ui/node_modules", "--", "true")
    assert r.returncode == 0 and "not linked" in r.stderr and os.listdir(str(out)) == []


def test_a_run_from_a_linked_worktree_copies_that_worktree(box):
    wt = box.tmp / "wt"
    git(box.repo, "worktree", "add", "-q", "-b", "side", str(wt))
    (wt / "src/a.py").write_text("SIDE\n")
    git(wt, "commit", "-qam", "side")
    (wt / "src/a.py").write_text("SIDE EDIT\n")
    assert box("run", "--", "cat", "src/a.py", cwd=wt).stdout == "SIDE\n"
    r = box("run", "--with-changes", "--", "cat", "src/a.py", cwd=wt / "src")
    assert r.stdout == "SIDE EDIT\n" and box.copies() == [] and box.records() == [], r.stderr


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


def test_a_folder_name_with_pattern_signs(box):
    odd = box.tmp / "a[b] *c"
    odd.mkdir()
    copy = box("new", KEEL_COPY_DIR=str(odd)).stdout.strip()
    assert copy.startswith(os.path.realpath(str(odd))) and box("drop", copy).returncode == 0 and box.copies() == []


def test_a_planted_link_in_the_temp_folder_is_refused(box):
    out = box.tmp / "theirs"
    out.mkdir()
    (box.tmp / ("keel-copies-%d" % os.getuid())).symlink_to(out)
    r = box("run", "--", "true")
    assert r.returncode == tc.TOOL_FAILED and "not a folder of this user" in r.stderr and os.listdir(str(out)) == []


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
        r = box("reset", str(copy if i else copy.parent))
        assert r.returncode == 0, r.stderr
        assert (copy / "src/a.py").read_text() == "FIX = 1\n" and not (copy / "junk").exists()
        assert not (copy / "src/__pycache__").exists() and (copy / ".venv").is_symlink()
    assert len(box.copies()) == 1
    (copy / "junk").write_text("j")
    assert box("reset", ".", cwd=copy).returncode == 0 and not (copy / "junk").exists()
    assert "1" in box("list", cwd=copy).stdout.split("\n")[0]
    for cmd in (("run", "--", "true"), ("new",)):  # a copy of a copy would lose its history with the first one
        r = box(*cmd, cwd=copy)
        assert r.returncode == tc.TOOL_FAILED and "temporary copy itself" in r.stderr
    r = box("drop", ".", cwd=copy)
    assert r.returncode == tc.TOOL_FAILED and "stands inside" in r.stderr and copy.exists()
    r = box("drop", str(copy / "src/a.py"))
    assert r.returncode == tc.TOOL_FAILED and copy.exists()  # it names a file, not the copy
    assert box("drop", str(copy)).returncode == 0 and box.copies() == [] and box.records() == []


def test_drop_refuses_another_sessions_copy_and_any_folder_without_the_marker(box):
    copy = box("new").stdout.strip()
    r = box("drop", copy, CLAUDE_CODE_SESSION_ID="99999999-2222-3333-4444-555555555555")
    assert r.returncode == tc.TOOL_FAILED and "another session" in r.stderr and os.path.isdir(copy)
    hand = box.tmp / "hand"
    hand.mkdir()
    assert box("drop", str(hand)).returncode == tc.TOOL_FAILED and hand.exists()
    assert box("drop", str(box.repo)).returncode == tc.TOOL_FAILED and (box.repo / "src/a.py").exists()


def test_drop_and_reset_wait_for_a_running_command(box):
    p = box.start("pwd; exec sleep 60")
    for cmd in ("drop", "reset"):
        r = box(cmd, p.first)
        assert r.returncode == tc.TOOL_FAILED and "still runs" in r.stderr and os.path.isdir(p.first)
    p.terminate()
    p.wait(timeout=20)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_reset_undoes_what_hides_from_git(box, flag):
    copy = pathlib.Path(box("new").stdout.strip())
    git(copy, "checkout", "-q", "-b", "elsewhere")
    git(copy, "update-index", flag, "src/a.py")
    (copy / "src/a.py").write_text("hidden\n")
    (copy / ".git/info/exclude").write_text("ignored-junk\n")
    (copy / ".git/info/attributes").write_text("*.py text eol=crlf\n")
    (copy / ".git/info/sparse-checkout").write_text("/README.md\n")
    git(copy, "config", "core.sparseCheckout", "true")
    git(copy, "config", "core.autocrlf", "true")
    (copy / "ignored-junk").write_text("j")
    git(copy, "init", "-q", "nested")
    assert box("reset", str(copy)).returncode == 0
    assert (copy / "src/a.py").read_bytes() == b"FIX = 1\n" and (copy / "Makefile").exists()
    assert not (copy / "ignored-junk").exists() and not (copy / "nested").exists()
    assert git(copy, "branch", "--list", "elsewhere") == "" and git(copy, "status", "--porcelain") == ""


def test_reset_keeps_the_uncommitted_changes_the_copy_started_with(box):
    (box.repo / "src/a.py").write_text("FIX = 2\n")
    copy = pathlib.Path(box("new", "--with-changes").stdout.strip())
    (copy / "src/a.py").write_text("broken\n")
    (box.repo / "src/a.py").write_text("FIX = 9\n")
    assert box("reset", str(copy)).returncode == 0 and (copy / "src/a.py").read_text() == "FIX = 2\n"


@pytest.mark.parametrize("how", ["no .git", ".git is a link", "tree is a link", "core.worktree", "config.worktree",
                                 "index is a link", "exclude is a link"])
@pytest.mark.parametrize("victim", ["the live project", "another repository"])
def test_reset_never_touches_another_repository(box, how, victim):
    """Found in review: `core.worktree` in the copy's settings made `reset` empty the live project."""
    git(box.tmp, "init", "-q")
    other = box.repo if victim == "the live project" else hand_copy(box, box.tmp / "other")
    (other / "precious").write_text("p")
    (other / "staged").write_text("s")
    git(other, "add", "staged")
    (other / "src/a.py").write_text("EDIT\n")
    (other / ".git/info").mkdir(exist_ok=True)
    (other / ".git/info/exclude").write_text("mine\n")
    (box.repo / ".venv").mkdir()
    copy = pathlib.Path(box("new").stdout.strip())
    before = git(other, "status", "--porcelain")
    ours, theirs = {"tree is a link": (copy, other), "index is a link": (copy / ".git/index", other / ".git/index"),
                    "exclude is a link": (copy / ".git/info/exclude", other / ".git/info/exclude")
                    }.get(how, (copy / ".git", other / ".git"))
    if how == "core.worktree":
        git(copy, "config", "core.worktree", str(other))
    elif how == "config.worktree":
        git(copy, "config", "extensions.worktreeConfig", "true")
        (copy / ".git/config.worktree").write_text("[core]\n\tworktree = %s\n" % other)
    else:
        shutil.rmtree(str(ours)) if ours.is_dir() else ours.unlink()
        if how != "no .git":
            ours.symlink_to(theirs)
    r = box("reset", str(copy.parent))
    assert r.returncode == 0 and (copy / "src/a.py").read_text() == "FIX = 1\n" and not copy.is_symlink(), r.stderr
    assert (other / "precious").exists() and (other / "src/a.py").read_text() == "EDIT\n"
    assert git(other, "status", "--porcelain") == before
    assert (other / ".git/info/exclude").read_text() == "mine\n"
    assert box("drop", str(copy.parent)).returncode == 0 and (other / "precious").exists() and box.copies() == []


def test_reset_says_when_the_starting_state_is_gone(box):
    copy = pathlib.Path(box("new").stdout.strip())
    shutil.rmtree(str(copy.parent / tc.BASE))
    (copy / "work").write_text("w")
    r = box("reset", str(copy))
    assert r.returncode == tc.TOOL_FAILED and "starting state is gone" in r.stderr and (copy / "work").exists()


def test_reset_does_not_write_through_a_link_in_the_saved_git_folder(box):
    copy = pathlib.Path(box("new").stdout.strip())
    (box.repo / "s.txt").write_text("s")
    git(box.repo, "add", "s.txt")
    (copy / "work").write_text("w")
    (copy.parent / tc.BASE / "index").symlink_to(box.repo / ".git/index")
    r = box("reset", str(copy))
    assert r.returncode == tc.TOOL_FAILED and "holds a link" in r.stderr and (copy / "work").exists()
    assert git(box.repo, "status", "--porcelain") == "A  s.txt"


def test_drop_refuses_while_another_clone_reads_its_history(box):
    copy = box("new").stdout.strip()
    git(box.tmp, "clone", "-q", "--shared", copy, str(box.pad / "b"))
    r = box("drop", copy)
    assert r.returncode == tc.TOOL_FAILED and "reads its git history" in r.stderr and os.path.isdir(copy)
    assert box("drop", copy, "--force").returncode == 0 and not os.path.isdir(copy)


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc")
def test_drop_and_reset_refuse_while_a_process_stands_in_it(box):
    copy = box("new").stdout.strip()
    p = subprocess.Popen(["sleep", "60"], cwd=copy, start_new_session=True)
    got = [box(cmd, copy) for cmd in ("drop", "reset")]
    p.kill(), p.wait()
    for r in got:
        assert r.returncode == tc.TOOL_FAILED and "stands in it" in r.stderr
    # … but the shell that asks for the reset may stand there
    r = subprocess.run(["sh", "-c", '"$@"; exit $?', "sh"] + box.cmd("reset", "."), cwd=copy, env=box.env)
    assert r.returncode == 0, r.stderr
    if shutil.which("setsid"):  # the same when the tool runs in a session of its own
        r = subprocess.run(["sh", "-c", 'setsid -w "$@"; exit $?', "sh"] + box.cmd("reset", "."), cwd=copy, env=box.env)
        assert r.returncode == 0
    # … and so may the other end of a pipe
    (pathlib.Path(copy) / "junk").write_text("j")
    r = subprocess.run(["sh", "-c", '"$@" 2>&1 | { cat; sleep 0.3; }', "sh"] + box.cmd("reset", "."), cwd=copy,
                       env=box.env, stdout=subprocess.PIPE)
    assert r.stdout == b"" and not (pathlib.Path(copy) / "junk").exists()
    assert box("drop", copy).returncode == 0


def test_a_copy_without_a_record_can_be_dropped_and_swept(box):
    copy = box("new").stdout.strip()
    box.records()[0].unlink()
    assert "Made with this tool: 1" in box("list").stdout
    assert box("drop", copy).returncode == 0 and not os.path.isdir(copy)
    odd = box.tmp / "elsewhere"  # a folder this call does not look into
    odd.mkdir()
    copy = pathlib.Path(box("new", KEEL_COPY_DIR=str(odd)).stdout.strip())
    box.records()[0].unlink()
    (copy.parent / "notes.txt").write_text("results\n")
    assert "IN NO COMMIT" in box("check", str(copy)).stdout
    assert box("drop", str(copy)).returncode == 0 and not copy.exists()
    left = box.leftover()
    box.records()[0].unlink()
    assert box("sweep").stdout.startswith("deleted 1") and not left.exists()


def test_only_looking_never_forgets_a_copy(box):
    """A sandbox with an empty /tmp of its own sees no copy; its `list` removed the records of all of them."""
    copy = box.leftover()
    copy, rec = copy / "my-proj", box.records()[0]
    os.utime(str(rec), (time.time() - 5 * 86400,) * 2)
    away = box.tmp / "away"
    os.rename(str(copy.parent), str(away))
    box("list"), box("check", str(away)), box("--hook", box.sid, CLAUDE_PROJECT_DIR=str(box.repo))
    assert rec.exists()
    box("sweep")
    assert not rec.exists()


def test_a_run_in_a_sandbox_does_not_forget_a_new_copy(box):
    copy, rec = pathlib.Path(box("new").stdout.strip()), box.records()[0]
    os.rename(str(copy.parent), str(box.tmp / "away"))
    for days, stays in ((5, True), (40, False)):
        os.utime(str(rec), (time.time() - days * 86400,) * 2)
        box("run", "--", "true")
        assert rec.exists() is stays


def test_a_copy_of_another_session_without_a_record_is_still_a_tools_copy(box):
    box.pad.mkdir(parents=True)
    copy = pathlib.Path(box("new").stdout.strip())
    box.records()[0].unlink()
    (copy.parent / "notes.txt").write_text("results\n")
    other = "99999999-2222-3333-4444-555555555555"
    (box.sessions / other / "scratchpad").mkdir(parents=True)
    out = box("list", "--check", CLAUDE_CODE_SESSION_ID=other).stdout
    assert "Made with this tool: 1" in out and "notes.txt" in out and "deleted by it): 0" in out, out
    assert "deleted 0" in box("sweep", CLAUDE_CODE_SESSION_ID=other).stdout and copy.exists()


def test_list_survives_a_copy_that_goes_away(box, monkeypatch, capsys):
    box("new"), box("new")
    root, common = tc.repo_of(str(box.repo))
    monkeypatch.setattr(tc, "in_use", lambda m: open(m["dir"] + "/no-such-file"))
    tc.cmd_list(root, common, type("A", (), {"check": False, "all": False}))
    assert capsys.readouterr().out.count("deleted a moment ago") == 2


# ---------------------------------------------------------------- sweep
def test_sweep_never_deletes_a_new_copy(box):
    copy = pathlib.Path(box("new").stdout.strip())
    old = time.time() - 90 * 24 * 3600
    for p in (copy, copy.parent, copy.parent / tc.MARKER, box.records()[0]):
        os.utime(str(p), (old, old))
    r = box("sweep", CLAUDE_CODE_SESSION_ID="99999999-2222-3333-4444-555555555555")
    assert "deleted 0; kept 1" in r.stdout and "whoever made it drops it" in r.stdout and copy.exists()


@pytest.mark.parametrize("change", [{"id": "forged"}, {"common": "/elsewhere"}, {"kind": "other"},
                                    {"name": "../../victim"}, {"name": ".."}, {"name": ""}, {"name": 3}, {"links": "x"},
                                    {"links": ["/abs"]}, {"links": ["../x"]}, {"links": ["a/../../x"]}, {"links": [3]},
                                    {"root": None}])
def test_sweep_needs_a_sound_marker(box, change):
    victim = box.tmp / "victim"
    victim.mkdir()
    copy = box.leftover()
    good = json.loads((copy / tc.MARKER).read_text())
    box.mark(copy, **change)
    assert "deleted 0; kept 1" in box("sweep").stdout and copy.exists() and victim.exists()
    for cmd in ("drop", "reset"):
        assert box(cmd, str(copy)).returncode == tc.TOOL_FAILED and copy.exists() and victim.exists()
    box.mark(copy, **good)
    assert box("sweep").stdout.startswith("deleted 1") and not copy.exists()


def test_a_record_of_another_machine_is_left_alone(box):
    copy, rec = box.leftover(), box.records()[0]
    rec.write_text(json.dumps(dict(json.loads(rec.read_text()), host="another")))
    r = box("sweep")
    assert "another machine" in r.stdout and copy.exists() and rec.exists()


@pytest.mark.parametrize("where", ["victim", "the project", "its parent", "a link to a copy", "another name"])
def test_a_record_that_points_elsewhere_deletes_nothing(box, where):
    copy, rec = box.leftover(), box.records()[0]
    victim = box.tmp / "keel-copies" / copy.name  # as convincing as it gets: the right folder names
    victim.mkdir(parents=True)
    (victim / "precious").write_text("p")
    named = box.tmp / "keel-copies" / "1225-120000-abcdef"  # … or a copied marker in a folder of another name
    shutil.copytree(str(copy), str(named), symlinks=True)
    target = {"victim": victim, "the project": box.repo, "its parent": box.repo.parent,
              "another name": named}.get(where)
    if where == "a link to a copy":
        target = box.tmp / "l" / "keel-copies" / copy.name
        target.parent.mkdir(parents=True)
        target.symlink_to(copy)
    rec.write_text(json.dumps(dict(json.loads(rec.read_text()), dir=str(target))))
    assert "kept 1" in box("sweep").stdout and (target.is_symlink() or target.exists())
    assert (victim / "precious").exists() and (box.repo / "src/a.py").exists() and named.exists()


def test_a_marker_that_holds_the_live_project_deletes_nothing(box):
    """A marker laid into a folder ABOVE the project, with everything else right."""
    rid = "1225-120000-abcdef"
    top = pathlib.Path(os.path.realpath(str(box.tmp))) / "keel-copies" / rid
    top.mkdir(parents=True)
    os.rename(str(box.repo), str(top / "my-proj"))
    box.repo = top / "my-proj"
    common = str(box.repo / ".git")
    (top / tc.MARKER).write_text(json.dumps({"id": rid, "kind": "run", "name": "my-proj", "root": str(box.repo),
                                             "common": common, "links": []}))
    os.makedirs(tc.registry(common))
    (box.repo / ".git/keel/copies" / (rid + ".json")).write_text(json.dumps({"id": rid, "dir": str(top),
                                                                             "host": tc.host()}))
    assert tc.marked(str(top), rid, common) == {}
    assert "deleted 0; kept 1" in box("sweep").stdout and (box.repo / "src/a.py").exists()


@pytest.mark.parametrize("junk", ["", "[]", "{", '{"dir": 5}', '{"dir": "relative"}', "\x00\xff"])
def test_a_damaged_record_does_not_stop_the_tool(box, junk):
    copy = pathlib.Path(box("new").stdout.strip())
    box.records()[0].write_bytes(junk.encode("latin-1"))
    r = box("run", "--", "true")
    assert r.returncode == 0 and copy.exists(), r.stderr
    for cmd in ("list", "sweep"):
        assert box(cmd).returncode == 0
    assert str(copy) in box("list").stdout


def test_a_project_folder_with_pattern_signs(box):
    os.rename(str(box.repo), str(box.repo.parent / "a[b] c"))
    box.repo = box.repo.parent / "a[b] c"
    copy = box("new").stdout.strip()
    assert "Made with this tool: 1" in box("list").stdout
    box.records()[0].write_text("{}")
    assert "unreadable record" in box("list").stdout
    assert box("drop", copy).returncode == 0


def test_two_runs_at_once_do_not_disturb_each_other(box):
    ps = [box.start("pwd; sleep 1; cat src/a.py") for _ in range(4)]
    assert len({p.first for p in ps}) == 4
    for p in ps:
        assert p.stdout.read() == b"FIX = 1\n" and p.wait(timeout=20) == 0
    assert box.copies() == [] and box.records() == []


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


def test_list_measures_the_tools_own_copies(box):
    copy = pathlib.Path(box("new").stdout.strip())
    (copy / "blob").write_bytes(os.urandom(3 * 10 ** 6))
    out = box("list").stdout
    row = [x for x in out.split("\n") if str(copy) in x][0]
    assert " · new · 3 MB · made " in row and "session 11111111 (this one) · nothing uses it" in row, out
    assert "Total: 3 MB" in out


def test_the_live_project_is_no_copy_of_its_worktree(box):
    wt = box.repo.parent / "beside"
    git(box.repo, "worktree", "add", "-q", "--detach", str(wt))
    assert "Not made with it (never deleted by it): 0" in box("list", cwd=wt).stdout


def test_claude_codes_own_temp_folder_is_no_copy(box, monkeypatch):
    """For a project named `claude`: the folder holds the sessions of every project."""
    box.pad.mkdir(parents=True)
    (box.tmp / "old-claude-x").mkdir()
    monkeypatch.setattr(tc, "temp_roots", lambda: [str(box.tmp)])
    assert tc.named_in_temp("/work/claude") == [str(box.tmp / "old-claude-x")]


def test_the_session_start_never_waits_for_a_pipe_or_a_slow_git(box):
    sib = box.repo.parent / "sib"
    sib.mkdir()
    os.mkfifo(str(sib / "CLAUDE.md"))
    r = box("--hook", box.sid, CLAUDE_PROJECT_DIR=str(box.repo))  # Box stops waiting after 60 s
    assert r.returncode == 0 and box("list").returncode == 0
    fake = box.tmp / "bin"
    fake.mkdir()
    (fake / "git").write_text("#!/bin/sh\nexec sleep 30\n")
    (fake / "git").chmod(0o755)
    t = time.monotonic()
    r = subprocess.run(box.cmd("--hook", box.sid), cwd=str(box.repo), stdout=subprocess.DEVNULL,
                       env=dict(box.env, PATH=str(fake) + os.pathsep + box.env["PATH"]))
    assert r.returncode == 0 and time.monotonic() - t < 20


def test_the_first_commit_is_remembered_but_not_believed(box):
    root, common = tc.repo_of(str(box.repo))
    first = git(box.repo, "rev-parse", "HEAD")
    assert tc.first_commit(root, common, False) == first
    note = box.repo / ".git/keel/first-commit"
    assert note.read_text().strip() == first
    for junk in ("", "x", "0" * 40):
        note.write_text(junk)
        assert tc.first_commit(root, common, False) == first


def test_a_history_too_long_to_walk_costs_one_session_start_only(box, monkeypatch):
    root, common = tc.repo_of(str(box.repo))
    note, real, during = box.repo / ".git/keel/first-commit", tc.git, []
    monkeypatch.setattr(tc, "git", lambda cwd, *a, **kw: (
        a[0] == "rev-list" and during.append(note.exists() and note.read_text())) or real(cwd, *a, **kw))
    tc.first_commit(root, common, True)  # Ctrl-C in a `list` must not leave the note
    note.unlink()
    tc.first_commit(root, common, False)
    assert during == [False, "slow\n"]
    note.write_text("slow\n")  # what a start leaves that was cut off in the walk
    c = hand_copy(box, box.repo.parent / "second")
    names = {"src", "CLAUDE.md"}
    assert tc.beside(root, common, names, time.monotonic() + 9, False) == ([], False)
    assert str(c) in box("list").stdout and re.match(r"[0-9a-f]{40}$", note.read_text().strip())
    assert tc.beside(root, common, names, time.monotonic() + 9, False)[0] == [os.path.realpath(str(c))]


def test_thousands_of_copies_do_not_slow_the_session_start_down(box, monkeypatch):
    """Field: 3,219 copies; comparing each with each took 3 s on top of the scan. CPU time, not the clock."""
    many = ["%s/%s/scratchpad/c%d" % (box.sessions, box.sid, i) for i in range(6000)]
    monkeypatch.setattr(tc, "in_sessions", lambda *a: (many + [many[0] + "/sub"], True))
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
                                       ("report", "NAMED AS EVIDENCE in reports/r.md"), ("unreadable", "NOT READABLE"),
                                       ("ignored report", "NAMED AS EVIDENCE in reports/local/r.log"),
                                       ("unreadable folder", "NOT READABLE"), ("file named venv", "IN NO COMMIT"),
                                       ("rebase", "OF ITS OWN IN .git"), ("rules", "OF ITS OWN IN .git"),
                                       ("lfs", "OF ITS OWN IN .git")])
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
    if case == "ignored report":
        (box.repo / ".gitignore").write_text("reports/local/\n")
        (box.repo / "reports/local").mkdir(parents=True)
        (box.repo / "reports/local/r.log").write_text("probe: %s\n" % os.path.realpath(str(c)))
    if case.startswith("unreadable"):
        if os.getuid() == 0:
            pytest.skip("root reads everything")
        (f.parent if "folder" in case else f).chmod(0)
    if case == "file named venv":
        (c / "venv").write_text("my notes\n")
    if case in ("rebase", "rules", "lfs"):
        p = c / ".git" / {"rebase": "rebase-merge/done", "rules": "info/exclude", "lfs": "lfs/objects/ab/x"}[case]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("own\n")
    r = box("check", str(c))
    listed = box("list", "--check").stdout
    (c / "src").chmod(0o755)
    assert r.returncode == 1 and word in r.stdout, r.stdout + r.stderr
    assert "KEEP OR LOOK" in listed


def test_check_of_a_tools_copy_covers_all_that_drop_deletes(box):
    (box.repo / ".venv").mkdir()
    copy = pathlib.Path(box("new").stdout.strip())
    for d in (copy, copy.parent, copy / "src"):
        assert box("check", str(d)).stdout == ""
    assert "every file is in a commit" in box("list", "--check").stdout
    (copy.parent / "notes.txt").write_text("results\n")  # what `> ../notes.txt` leaves
    for d in (copy, copy.parent, copy / "src"):
        assert "IN NO COMMIT" in box("check", str(d)).stdout
    assert "KEEP OR LOOK" in box("list", "--check").stdout


def test_check_sees_a_repository_beside_the_tree(box):
    copy = pathlib.Path(box("new").stdout.strip())
    git(copy.parent, "init", "-q")
    assert "A REPOSITORY BESIDE ITS TREE" in box("check", str(copy)).stdout


def test_evidence_is_found_by_the_files_real_name(box):
    """A list of its own for git grep skipped `secrets-policy.md` and opened `.netrc`."""
    c, other = hand_copy(box, box.pad / "a"), hand_copy(box, box.pad / "a-longer-name")
    path = os.path.realpath(str(c))
    (box.repo / "docs").mkdir()
    (box.repo / "reports").mkdir()
    for n in ("docs/secrets-policy.md", "reports/monkey.keys.md", "reports/empty", "docs/.netrc",
              "reports/token.json"):
        (box.repo / n).write_text("" if n.endswith("empty") else "see `%s/x`, %s\n" % (path, path))
    out = box("check", path).stdout
    assert "docs/secrets-policy.md" in out and "reports/monkey.keys.md" in out
    assert ".netrc" not in out and "token.json" not in out
    assert "NAMED AS EVIDENCE" not in box("check", str(other)).stdout
    for n in ("docs/secrets-policy.md", "reports/monkey.keys.md"):
        (box.repo / n).write_text("see %s/x\n" % os.path.realpath(str(other)))
    assert "NAMED AS EVIDENCE" not in box("check", path).stdout


def test_evidence_is_not_looked_for_behind_a_link_to_a_secret(box):
    c = hand_copy(box, box.pad / "a")
    (box.repo / ".env").write_text("X=%s\n" % os.path.realpath(str(c)))
    (box.repo / "docs").mkdir()
    (box.repo / "docs/hop").symlink_to("../.env")
    (box.repo / "docs/z.md").symlink_to("hop")
    assert "NAMED AS EVIDENCE" not in box("check", str(c)).stdout


def test_a_huge_line_of_paths_costs_little_memory(box):
    (box.repo / "reports").mkdir()
    (box.repo / "reports/r.json").write_text(json.dumps(["/tmp/x/f%d" % (i % 50) for i in range(20000)]))
    got = tc.mentions(str(box.repo), b"/tmp/x")
    assert len(got) == 50 and ("reports/r.json", b"/tmp/x/f7") in got


def test_a_report_that_names_the_folder_around_the_tree_counts(box):
    copy = pathlib.Path(box("new").stdout.strip())
    (box.repo / "reports").mkdir()
    (box.repo / "reports/r.md").write_text("evidence in %s\n" % copy.parent)
    assert "NAMED AS EVIDENCE in reports/r.md" in box("check", str(copy)).stdout


@pytest.mark.parametrize("note", ["", "slow\n"])
def test_a_clone_beside_the_repo_that_reads_a_copy_is_always_seen(box, note):
    copy = box("new").stdout.strip()
    git(box.tmp, "clone", "-q", "--shared", copy, str(box.repo.parent / "reader"))
    if note:
        (box.repo / ".git/keel/first-commit").write_text(note)
    git(box.repo, "worktree", "add", "-q", "--detach", str(box.tmp / "far" / "wt"))
    for cwd in (box.repo, box.tmp / "far" / "wt"):
        assert "NEEDS ITS GIT HISTORY" in box("check", copy, cwd=cwd).stdout
    r = box("drop", copy)
    assert r.returncode == tc.TOOL_FAILED and "reads its git history" in r.stderr and os.path.isdir(copy)


def test_check_sees_the_submodules_of_a_worktree(box):
    wt = box.tmp / "wt"
    git(box.repo, "worktree", "add", "-q", "--detach", str(wt))
    (box.repo / ".git/worktrees/wt/modules/lib").mkdir(parents=True)
    assert "SUBMODULE HISTORY" in box("check", str(wt)).stdout


def test_check_from_inside_a_copy_compares_with_the_live_project(box):
    """Two copies with the same uncommitted file called each other safe."""
    (box.repo / "new.txt").write_text("NEW\n")
    a, x = (box("new", "--with-changes").stdout.strip() for _ in range(2))
    (box.repo / "new.txt").unlink()
    for cwd in (box.repo, x):
        assert "IN NO COMMIT" in box("check", a, cwd=cwd).stdout


def test_check_judges_names_below_the_folder_only(box):
    c = hand_copy(box, box.pad / "secrets" / "a")
    r = box("check", str(c))
    assert (r.returncode, r.stdout) == (0, ""), r.stdout


def test_check_climbs_to_no_repository_above(box):
    git(box.tmp, "init", "-q")
    c = hand_copy(box, box.pad / "a")
    (c / ".git/HEAD").write_text("broken")
    assert "ITS GIT HISTORY CANNOT BE READ" in box("check", str(c)).stdout


def test_check_sees_history_that_no_branch_shows(box):
    """Each was silent in the first version: `git log --all` does not know them."""
    c = hand_copy(box, box.pad / "a")
    f = c / "src/a.py"
    f.write_text("lost\n")
    git(c, "add", "-A")
    f.write_text("FIX = 1\n")
    git(c, "reset", "-q")  # added, then taken back: only a loose object is left
    assert "ONLY IN ITS OWN HISTORY" in box("check", str(c)).stdout
    unborn = box.pad / "unborn"
    git(box.tmp, "init", "-q", str(unborn))
    (unborn / "README.md").write_text("r\n")
    assert box("check", str(unborn)).stdout == ""
    (unborn / "x").write_text("only staged\n")
    git(unborn, "add", "x")
    (unborn / "x").unlink()
    out = box("check", str(unborn)).stdout
    assert "STAGED" in out and "ONLY IN ITS OWN HISTORY" in out
    (c / ".git/HEAD").write_text("broken")
    assert "ITS GIT HISTORY CANNOT BE READ" in box("check", str(c)).stdout


def test_check_sees_packed_history(box):
    c = hand_copy(box, box.pad / "a")
    (c / "x").write_text("own\n")
    git(c, "add", "-A")
    git(c, "commit", "-qm", "own")
    git(c, "gc", "-q")
    git(c, "update-ref", "-d", "HEAD")
    git(c, "reflog", "expire", "--expire=now", "--all")
    (c / "x").unlink()
    git(c, "read-tree", "--empty")
    assert "ONLY IN ITS OWN HISTORY" in box("check", str(c)).stdout


@pytest.mark.parametrize("back", [False, True])
def test_check_sees_a_detached_commit_of_a_worktree(box, back):
    wt = box.tmp / "wt"
    git(box.repo, "worktree", "add", "-q", "--detach", str(wt))
    assert box("check", str(wt)).stdout == ""
    (wt / "x").write_text("x\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "detached")
    if back:
        git(wt, "checkout", "-q", "HEAD~1")
    assert "ONLY IN ITS OWN HISTORY" in box("check", str(wt)).stdout


def test_check_names_a_copy_whose_history_another_one_reads(box):
    a = hand_copy(box, box.pad / "a")
    git(box.tmp, "clone", "-q", "--shared", str(a), str(box.pad / "b"))
    out = box("check", str(a)).stdout
    assert "NEEDS ITS GIT HISTORY" in out and os.path.realpath(str(box.pad / "b")) in out
    assert box("check", str(box.pad / "b")).stdout == ""


def test_check_names_hooks_submodules_and_worktrees_of_the_copy(box):
    c = hand_copy(box, box.pad / "a")
    (c / ".git/hooks").mkdir(exist_ok=True)
    (c / ".git/hooks/pre-commit").write_text("#!/bin/sh\n")
    (c / ".git/modules/lib").mkdir(parents=True)
    git(c, "worktree", "add", "-q", "--detach", str(box.tmp / "hanging"))
    out = box("check", str(c)).stdout
    for word in ("A GIT HOOK OF ITS OWN", "SUBMODULE HISTORY", "GIT WORKTREES HANG ON IT"):
        assert word in out


def test_check_and_list_take_names_that_are_not_utf_8(box):
    c = hand_copy(box, box.pad / "a")
    with open(os.fsencode(str(c)) + b"/n\xff.txt", "wb") as fh:
        fh.write(b"x")
    r = subprocess.run(box.cmd("check", str(c)), cwd=str(box.repo), env=box.env, stdout=subprocess.PIPE)
    assert r.returncode == 1 and b"IN NO COMMIT" in r.stdout and b"n\xff.txt" in r.stdout
    r = subprocess.run(box.cmd("list", "--check"), cwd=str(box.repo), env=box.env, stdout=subprocess.PIPE)
    assert r.returncode == 0 and b"KEEP OR LOOK: 1" in r.stdout


def test_check_never_opens_a_secret(box, monkeypatch):
    c = hand_copy(box, box.pad / "a")
    for n in (".env", "x.key", ".env.example"):
        (c / n).write_text("K")
    opened = []
    real = tc.object_id
    monkeypatch.setattr(tc, "object_id", lambda p, a: opened.append(os.path.basename(p)) or real(p, a))
    out = tc.check_one(str(c), tc.Known(*tc.repo_of(str(box.repo))))
    assert sum("SECRET FILE (not opened)" in x for x in out) == 2
    assert ".env.example" in opened and not {".env", "x.key"} & set(opened)


def test_check_names_the_live_project(box):
    wt = box.tmp / "wt"
    git(box.repo, "worktree", "add", "-q", "--detach", str(wt))
    for d, cwd in ((box.repo, box.repo), (box.repo.parent, box.repo), (box.repo, wt)):
        r = box("check", str(d), cwd=cwd)
        assert r.returncode == 1 and "LIVE PROJECT" in r.stdout
    assert str(box.repo) not in box("list", cwd=wt).stdout  # the main repo is no copy of its worktree


def test_check_and_list_change_nothing_in_the_copy(box):
    c = hand_copy(box, box.pad / "a")
    os.utime(str(c / "src/a.py"), (1000, 1000))
    before = (c / ".git/index").read_bytes()
    box("check", str(c)), box("list", "--check")
    assert (c / ".git/index").read_bytes() == before

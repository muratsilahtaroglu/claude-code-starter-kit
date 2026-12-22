#!/usr/bin/env python3
"""shell_read.py — reads a Bash command line the way a shell would, for block-dangerous.sh (rules 1-4)
and push-batch.sh.

WHY. The hooks used to match regexes against the raw TEXT. That fails both ways at once: a commit
message that mentions a forbidden command was blocked, while the same command one spelling away
(`bash -euo pipefail -c '…'`, `/bin/bash -c`, `rm -rf '/'`) passed. Each new pattern added cases to both
lists (review 2026-12-22: 25 new false alarms and ~20 escapes from four patterns). So the command is
split into WORDS first — quotes, comments, heredocs, substitutions, pipes — and the rules look at the
command that actually runs and at its arguments. Quoted text is an argument, never a command.

FOLLOWED: `sh -c '…'` in any option order, `eval`, `$(…)`, backticks, `<(…)`, a heredoc or here-string fed
to a shell, `find -exec`, `ssh host '…'`, `su -c`, wrappers (sudo, env, timeout, xargs, nice …), if/while/{ }/!.
NOT FOLLOWED, stated: a variable holding the command, an alias, a script file that is written and then
run, substitutions inside a heredoc that is data, `docker run … sh -c` (it deletes in a container).

This is a guard against accidents, not a sandbox. Stdlib only. The caller sets a time budget and falls
back to its old patterns if this module is missing, raises or is too slow. API: `danger(command)` -> reason
or "", `push_dirs(command, cwd)` -> directories of the `git push`es that would really run here.
"""
import os
import re

SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
FETCH = {"curl", "wget"}
RUNNERS = {"docker", "podman", "docker-compose", "kubectl", "oc", "ssh", "chroot", "su", "nsenter", "lxc"}
MAX_DEPTH = 5
LIT = "\0"          # in Word.pat: a character that would be special unquoted, but is literal here

_PLAIN = re.compile(r"[^\s'\"\\$`;&|()<>]+")
_DQ_PLAIN = re.compile(r"[^\"\\$`]+")
_SPECIAL = re.compile(r"[$*~\[?]")
_GLOB = re.compile(r"[*~\[?]")
_PAREN = re.compile(r"\\.|'[^']*'|\"(?:\\.|[^\"\\])*\"|[()]", re.S)
_ASSIGN = re.compile(r"[A-Za-z_]\w*\+?=")
RESERVED = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "fi", "done", "esac"}


class Word(object):
    """text: the word after quote removal. pat: the same, with quoted specials replaced by LIT, so `*` in
    pat is a real glob and `$HOME` a real expansion. subs: source of its $(…), `…` and <(…)."""
    __slots__ = ("text", "pat", "subs")

    def __init__(self, text, pat, subs):
        self.text, self.pat, self.subs = text, pat, subs


class Cmd(object):
    __slots__ = ("words", "bodies", "subs", "piped")

    def __init__(self, piped):
        self.words, self.bodies, self.subs, self.piped = [], [], [], piped


def _close_paren(s, i):
    """Index just after the `)` matching an already consumed `(`; end of text if there is none."""
    depth = 1
    for m in _PAREN.finditer(s, i):
        if m.group() == "(":
            depth += 1
        elif m.group() == ")":
            depth -= 1
            if not depth:
                return m.end()
    return len(s) + 1


def _close(s, i, ch):
    """Index of the next unescaped `ch`, or end of text."""
    while True:
        j = s.find(ch, i)
        if j < 0:
            return len(s)
        k = j
        while k > i and s[k - 1] == "\\":
            k -= 1
        if (j - k) % 2 == 0:
            return j
        i = j + 1


def _word(s, i):
    """Read one word starting at i -> (Word, next index)."""
    n, text, pat, subs = len(s), [], [], []

    def dollar(i, quoted):
        """`$…` or a backtick at i. Returns the next index."""
        if s[i] == "`":
            j = _close(s, i + 1, "`")
            subs.append(re.sub(r"\\([`\\$])", r"\1", s[i + 1:j]))
            text.append(s[i:j + 1])
            pat.append(LIT)
            return j + 1
        if s.startswith("$(", i):
            j = _close_paren(s, i + 2)
            if not s.startswith("$((", i):
                subs.append(s[i + 2:j - 1])
            text.append(s[i:j])
            pat.append(LIT)
            return j
        if s.startswith("${", i):
            j = s.find("}", i)
            j = n if j < 0 else j + 1
            text.append(s[i:j])
            pat.append(s[i:j])
            return j
        text.append("$")
        pat.append("$")
        return i + 1

    while i < n:
        c = s[i]
        m = _PLAIN.match(s, i)
        if m:
            text.append(m.group())
            pat.append(m.group())
            i = m.end()
        elif c == "\\":
            if s.startswith("\\\n", i):
                i += 2
                continue
            ch = s[i + 1:i + 2]
            text.append(ch)
            pat.append(_SPECIAL.sub(LIT, ch))
            i += 2
        elif c == "'" or s.startswith("$'", i):
            i += 1 if c == "'" else 2
            j = _close(s, i, "'") if c == "$" else s.find("'", i)
            j = n if j < 0 else j
            text.append(s[i:j])
            pat.append(_SPECIAL.sub(LIT, s[i:j]))
            i = j + 1
        elif c == '"' or s.startswith('$"', i):
            i += 1 if c == '"' else 2
            while i < n and s[i] != '"':
                m = _DQ_PLAIN.match(s, i)
                if m:
                    text.append(m.group())
                    pat.append(_GLOB.sub(LIT, m.group()))
                    i = m.end()
                elif s[i] == "\\":
                    ch = s[i + 1:i + 2]
                    if ch != "\n":
                        text.append(ch if ch in '$`"\\' else "\\" + ch)
                        pat.append(LIT if ch in "$`" else _GLOB.sub(LIT, ch))
                    i += 2
                else:
                    i = dollar(i, True)
            i += 1
        elif c in "$`":
            i = dollar(i, False)
        else:
            break
    return Word("".join(text), "".join(pat), subs), i


def parse(s):
    """-> [Cmd]: the simple commands of one script, in order, without following anything inside them."""
    out, i, n = [], 0, len(s)
    sep, cur, expect, pending = ";", None, None, []

    def end(op):
        nonlocal cur, sep
        if cur is not None:
            out.append(cur)
            cur = None
        elif op == "\n" and sep in ("|", "&&"):
            return                                   # `curl x |⏎ sh`: the pipe goes on
        sep = op

    while i < n:
        c = s[i]
        if c != "\n" and c.isspace():
            i += 1
        elif s.startswith("\\\n", i):
            i += 2
        elif c == "\n":
            end("\n")
            i += 1
            for cmd, delim, dash in pending:
                body = []
                while i < n:
                    j = s.find("\n", i)
                    j = n if j < 0 else j
                    line, i = s[i:j], j + 1
                    if (line.lstrip("\t") if dash else line).rstrip() == delim:
                        break
                    body.append(line)
                cmd.bodies.append("\n".join(body))
            pending = []
        elif c == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c in ";()" or (c in "&|" and not s.startswith("&>", i)):
            op = "|" if s.startswith("|&", i) or (c == "|" and not s.startswith("||", i)) else \
                 "&&" if s[i:i + 2] in ("&&", "||") else ";"
            i += 2 if s[i:i + 2] in ("&&", "||", "|&", ";;") else 1
            end(op)
            expect = None
        else:
            if cur is None:
                cur = Cmd(sep == "|")
            if s.startswith(("<(", ">("), i):
                j = _close_paren(s, i + 2)
                w = Word(s[i:j], LIT, [s[i + 2:j - 1]])
                i = j
            elif c in "<>&":
                m = re.compile(r"&>>?|<<<|<<-?|<&|<>|<|>>|>&|>\||>").match(s, i)
                i = m.end()
                expect = m.group()
                continue
            else:
                w, i = _word(s, i)
                if w.text.isdigit() and s[i:i + 1] in ("<", ">") and s[i:i + 2] not in ("<(", ">("):
                    continue                         # `2>`: a file descriptor, not an argument
            cur.subs.extend(w.subs)
            if expect in ("<<", "<<-"):
                pending.append((cur, w.text, expect == "<<-"))
            elif expect == "<<<":
                cur.bodies.append(w.text)
            elif expect is None:
                cur.words.append(w)
            expect = None
    end(";")
    return out


# wrapper -> (short options that take a value, long ones that do, positional arguments before the command)
_WRAP = {
    "sudo": ("ugpCThrtURD", {"user", "group", "prompt", "chdir", "host", "role", "type"}, 0),
    "doas": ("uC", set(), 0), "env": ("uC", {"unset", "chdir"}, 0), "nohup": ("", set(), 0),
    "setsid": ("", set(), 0), "command": ("", set(), 0), "builtin": ("", set(), 0),
    "time": ("fo", {"format", "output"}, 0), "exec": ("a", set(), 0), "nice": ("n", {"adjustment"}, 0),
    "ionice": ("cnp", {"class", "classdata"}, 0), "timeout": ("ks", {"kill-after", "signal"}, 1),
    "stdbuf": ("ioe", {"input", "output", "error"}, 0),
    "xargs": ("nPILsEda", {"max-args", "max-procs", "replace", "delimiter", "arg-file"}, 0),
}


def _skip_options(words, i, short, long_):
    while i < len(words):
        t = words[i].text
        if t == "--":
            return i + 1
        if len(t) < 2 or t[0] != "-":
            return i
        i += 1
        if t.startswith("--"):
            i += t[2:] in long_
        else:
            for k, ch in enumerate(t[1:], 2):
                if ch in short:
                    i += k == len(t)
                    break
    return i


def _name(word):
    return word.text.rsplit("/", 1)[-1]


def unwrap(words):
    """-> (argv that really runs, [VAR=value words before it])."""
    i, env = 0, []
    while i < len(words):
        t = words[i].text
        if t in RESERVED:
            i += 1
        elif _ASSIGN.match(t):
            env.append(t)
            i += 1
        elif _name(words[i]) in _WRAP:
            name = _name(words[i])
            if name == "command" and i + 1 < len(words) and words[i + 1].text in ("-v", "-V"):
                return [], env                       # `command -v rm`: a lookup
            short, long_, extra = _WRAP[name]
            i = _skip_options(words, i + 1, short, long_)
            while name == "env" and i < len(words) and _ASSIGN.match(words[i].text):
                env.append(words[i].text)
                i += 1
            i += extra
        else:
            break
    return words[i:], env


def _shell_code(argv):
    """argv of a shell -> (its `-c` script or script-file Word, is it a `-c` script)."""
    i, dash_c = 1, False
    while i < len(argv):
        t = argv[i].text
        if t == "--" or len(t) < 2 or t[0] not in "-+":
            i += t == "--"
            break
        i += 1
        if t.startswith("--"):
            i += t in ("--rcfile", "--init-file")
        else:
            dash_c = dash_c or (t[0] == "-" and "c" in t)
            i += t[-1] in "oO"                       # `-euo pipefail`
    return (argv[i] if i < len(argv) else None), dash_c


def _fetches(source):
    for cmd in parse(source):
        argv = unwrap(cmd.words)[0]
        if argv and _name(argv[0]) in FETCH:
            return True
    return False


class Run(object):
    """One command that runs. fetched: its stdin comes from curl/wget. runs_fetch: it executes a
    substitution that downloads (`bash -c "$(curl …)"`). remote: it runs on another host/container."""
    __slots__ = ("argv", "env", "name", "fetched", "runs_fetch", "remote")

    def __init__(self, argv, env, fetched, runs_fetch, remote):
        self.argv, self.env, self.name = argv, env, _name(argv[0])
        self.fetched, self.runs_fetch, self.remote = fetched, runs_fetch, remote


def runs(source, depth=MAX_DEPTH, remote=False):
    """Yield every Run of a script, following the scripts it hands to other shells."""
    fetched = False
    for cmd in parse(source):
        argv, env = unwrap(cmd.words)
        if depth > 0:
            for sub in cmd.subs:
                for r in runs(sub, depth - 1, remote):
                    yield r
        if not argv:
            continue
        fetched = fetched and cmd.piped
        name, code, runs_fetch, away = _name(argv[0]), [], False, remote
        if name in SHELLS:
            word, dash_c = _shell_code(argv)
            runs_fetch = word is not None and any(_fetches(x) for x in word.subs)
            if word is not None and dash_c:
                code.append(word.text)
            elif word is None or word.text == "-":
                code += cmd.bodies
        elif name == "eval":
            code.append(" ".join(w.text for w in argv[1:]))
            runs_fetch = any(_fetches(x) for w in argv[1:] for x in w.subs)
        elif name in (".", "source"):
            runs_fetch = any(_fetches(x) for w in argv[1:2] for x in w.subs)
        elif name == "su":
            for a, b in zip(argv[1:], argv[2:]):
                if a.text in ("-c", "--command"):
                    code.append(b.text)
        elif name == "ssh":
            away, k = True, _skip_options(argv, 1, "bcDEeFIiJLlmOopQRSWw", set())
            code.append(" ".join(w.text for w in argv[k + 1:]))
        elif name == "find":
            for k, w in enumerate(argv):
                if w.text in ("-exec", "-execdir", "-ok", "-okdir"):
                    sub_argv, sub_env = unwrap(argv[k + 1:])
                    if sub_argv:
                        stop = [j for j, x in enumerate(sub_argv) if x.text in (";", "+")]
                        yield Run(sub_argv[:stop[0]] if stop and stop[0] else sub_argv, sub_env, False, False, remote)
        if name in RUNNERS and cmd.bodies:
            away = away or name != "su"
            if name == "ssh" and len(argv) < 3 or any(_name(w) in SHELLS for w in argv[1:]):
                code += cmd.bodies
        yield Run(argv, env, fetched, runs_fetch, remote)
        if depth > 0:
            for text in code:
                for r in runs(text, depth - 1, away):
                    yield r
        fetched = fetched or name in FETCH


# --- the rules ---------------------------------------------------------------------------------------

_RM_TARGET = re.compile(r"(?:/|~|\$HOME|\$\{HOME[^}]*\}|\.\.?|\*|\.\[!\.\]\*|\.\*)[/*]*(?:/\.)?/*$")
_INTERPRETER = re.compile(r"(?:python[\d.]*|perl|ruby|node|php)$")


def _positional(words):
    """Split arguments into (options, the rest), honouring `--`."""
    opts, rest = [], []
    for k, w in enumerate(words):
        if w.text == "--":
            return opts, rest + words[k + 1:]
        (opts if len(w.text) > 1 and w.text[0] == "-" else rest).append(w)
    return opts, rest


def _git(argv):
    """argv of git -> (subcommand, its arguments, [-C dirs], other repo named explicitly?)."""
    i, dirs, other = 1, [], False
    while i < len(argv) and argv[i].text.startswith("-"):
        t = argv[i].text
        i += 1
        if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"):
            if t == "-C" and i < len(argv):
                dirs.append(argv[i])
            i += 1
        other = other or t.startswith(("--git-dir", "--work-tree"))
    return (argv[i].text if i < len(argv) else ""), argv[i + 1:], dirs, other


def _reads_program_from_stdin(argv):
    """An interpreter with no program on its command line runs what the pipe brings."""
    name, i = _name(argv[0]), 1
    stop = {"p": "cmVh", "n": "ephv", "r": "eh", "perl": "eEhv", "php": "rfhvim"}
    letters = stop["perl"] if name == "perl" else stop["php"] if name == "php" else stop[name[0]]
    while i < len(argv):
        t = argv[i].text
        if t == "-":
            return True
        if t[:1] != "-":
            return False                             # a script file: the pipe is its DATA
        if t in ("--version", "--help", "--eval", "--print", "--run") or \
                (not t.startswith("--") and any(ch in letters for ch in t[1:])):
            return False
        i += 2 if t in ("-W", "-X", "--require", "-r") else 1
    return True


def _secret_path(word):
    """Is this `git add` argument one of the files settings.json denies reading? -> kind or ''."""
    p = word.pat
    if p.startswith((":!", ":^", ":(exclude")):
        return ""                                    # an exclusion keeps it OUT
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts:
        return ""
    base = parts[-1]
    if re.match(r"\.env(?:\.[\w-]+)*\*?$", base) and base != ".env.example":
        return "env"
    if re.search(r"\.(?:example|sample|template)$", base) or base in ("README.md", ".gitkeep", ".gitignore"):
        return ""
    if "secrets" in parts:
        return "secret"
    if re.search(r"\.(?:pem|key|p12)$", base) and not {"fixtures", "testdata"} & set(parts):
        return "secret"
    return ""


def danger(command):
    """-> the reason this command must not run, or ''. The first match wins."""
    for r in runs(command):
        opts, rest = _positional(r.argv[1:])
        if r.name == "rm":
            flag = any(o.text in ("--recursive", "--force") if o.text.startswith("--")
                       else set(o.text) & set("rRf") for o in opts)
            if flag and any(_RM_TARGET.match(w.pat) for w in rest):
                return "recursive delete of root/home/cwd (or a whole-cwd glob)"
        elif r.name == "git":
            sub, args, _, _ = _git(r.argv)
            opts, rest = _positional(args)
            names = [o.text for o in opts]
            if sub == "push":
                if "--mirror" in names:
                    return "git push --mirror — it force-overwrites and deletes remote refs (rules.md §6)"
                force = any(o.split("=")[0] == "--force" or re.match(r"-(?!o)[A-Za-z]*f", o) for o in names) \
                    or any(re.match(r"\+[^+\s]", w.text) for w in rest)
                if force and not any(o.startswith("--force-with-lease") for o in names):
                    return "git push --force — use --force-with-lease and get approval (rules.md §6)"
            elif sub in ("add", "stage"):
                kinds = {_secret_path(w) for w in rest}
                if "env" in kinds:
                    return "staging a .env file — secrets must never be committed (rules.md §5)"
                if "secret" in kinds:
                    return ("staging a secrets/ path or a key file (.pem/.key/.p12) — secrets must never be "
                            "committed (rules.md §5)")
        if r.runs_fetch or (r.fetched and r.name in SHELLS):
            return "piping remote content into a shell (supply-chain risk, docs/security.md)"
        if r.fetched and _INTERPRETER.match(r.name) and _reads_program_from_stdin(r.argv):
            return "piping remote content into an interpreter (supply-chain risk, docs/security.md)"
    return ""


def push_dirs(command, cwd):
    """-> the directory of every real `git push` this command runs on THIS machine; None for a push whose
    directory cannot be known from the text (a variable, --git-dir, GIT_DIR=). `cd` is followed."""
    out, here = [], cwd

    def go(base, word):
        if base is None or len(base) > 4096 or LIT in word.pat or "$" in word.pat:
            return None                              # unknown, or longer than any real path
        return os.path.normpath(os.path.join(base, os.path.expanduser(word.text)))

    for r in runs(command):
        if r.remote:
            continue
        if r.name in ("cd", "pushd"):
            rest = _positional(r.argv[1:])[1]
            here = go(here, rest[0]) if rest else os.path.expanduser("~")
        elif r.name == "git":
            sub, args, dirs, other = _git(r.argv)
            names = {o.text for o in _positional(args)[0]}
            if sub != "push" or names & {"--dry-run", "-n", "--help", "-h"}:
                continue
            where = here
            for d in dirs:
                where = go(where, d)
            out.append(None if other or any(e.startswith("GIT_DIR=") for e in r.env) else where)
    return out

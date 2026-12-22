#!/usr/bin/env python3
"""shell_read.py — reads a Bash command line the way a shell would, for block-dangerous.sh (rules 1-4)
and push-batch.sh.

WHY. The hooks used to match regexes against the raw TEXT. That fails both ways at once: a commit
message that mentions a forbidden command was blocked, while the same command one spelling away
(`bash -euo pipefail -c '…'`, `/bin/bash -c`, `rm -rf '/'`) passed. Each new pattern added cases to both
lists (review 2026-12-22: 25 new false alarms and ~20 escapes from four patterns). So the command is
PARSED first — quotes, comments, heredocs, `$(…)`, `${…}`, `((…))`, `(…)`, `{…}`, pipes, each read to its own
end — and the rules look at the command that actually runs, its arguments and where its stdin comes from.
Nothing is skipped by searching for a closing character: a `don't` in a heredoc inside `$(…)` once hid
the push that followed it.

FOLLOWED: `sh -c '…'` in any option order, a script on a shell's stdin (heredoc, here-string, `cat <<EOF |`,
`echo '…' |`, `-s`, /dev/stdin), `eval`, `trap`, `source`, `$(…)`, backticks, `<(…)`, `find -exec`, `ssh host '…'`,
`su`, `sudo -i`, wrappers (sudo, env, timeout, xargs, nice, flock, uv run …), if/while/{ }/( )/!, functions.
NOT FOLLOWED, stated: a variable holding the command, an alias, a script file that is written and then
run, substitutions inside a heredoc that is data, `docker run … sh -c` (it deletes in a container),
brace expansion.

This is a guard against accidents, not a sandbox. Stdlib only. The caller sets a time budget and falls
back to its old patterns if this module is missing, raises (nesting over MAX_NEST does) or is too slow.
API: `danger(command)` -> reason or "", `push_dirs(command, cwd)` -> directories of the `git push`es that
would really run on this machine.
"""
import os
import re

SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
FETCH = {"curl", "wget"}
CONTAINERS = {"docker", "podman", "docker-compose", "kubectl", "oc", "chroot", "nsenter", "lxc"}
STDIN_FILES = {"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"}
MAX_CODE = 6        # scripts handed to shells inside scripts handed to shells …
MAX_NEST = 60       # brackets inside brackets; deeper is not a command anybody wrote
LIT = "\0"          # in Word.pat: a character that would be special unquoted, but is literal here

_PLAIN = re.compile(r"[^\s'\"\\$`;&|()<>]+")
_DQ_PLAIN = re.compile(r"[^\"\\$`]+")
_BRACE_PLAIN = re.compile(r"[^'\"\\$`}]+")
_SPECIAL = re.compile(r"[$*~\[?]")
_GLOB = re.compile(r"[*~\[?]")
_ASSIGN = re.compile(r"[A-Za-z_]\w*(?:\[[^\]]*\])?\+?=")
_REDIRECT = re.compile(r"&>>?|<<<|<<-?|<&|<>|<|>>|>&|>\||>")
# After one of these a NEW command starts (`do (cd x && …)`, `then {`, `time ((…))`), so they are dropped on sight.
_OPENERS = {"if", "then", "else", "elif", "do", "while", "until", "!", "time", "coproc"}
# `coproc NAME { …; }`: bash takes a NAME only in front of a compound command.
_COMPOUND = r"(?:if|while|until|for|case|select)"
_COPROC_NAME = re.compile(r"[ \t]+(?!%s\s)[A-Za-z_]\w*[ \t]*(?=\(|(?<=[ \t])(?:\{|\[\[|%s)\s)" % (_COMPOUND, _COMPOUND))
_CLOSERS = {"fi", "done", "}"}      # what follows is a redirection or a pipe
_ESAC = re.compile(r"esac(?![^\s;&|()<>])")
_FUNCTION = re.compile(r"[ \t]+[^\s;&|()<>]+(?:[ \t]*\(\s*\))?")


class TooDeep(ValueError):
    pass


class Word(object):
    """text: the word after quote removal. pat: the same, with quoted specials replaced by LIT, so `*` in
    pat is a real glob and `$HOME` a real expansion; a substitution is one LIT. subs: the parsed commands
    of its $(…), `…` and <(…)."""
    __slots__ = ("text", "pat", "subs")

    def __init__(self, text, pat=None, subs=()):
        self.text, self.pat, self.subs = text, text if pat is None else pat, list(subs)


class Cmd(object):
    """A simple command (words) or a group (its commands). bodies: its heredocs / here-strings, None if it
    has none. subs: every substitution in it, redirect targets included."""
    __slots__ = ("words", "group", "subshell", "bodies", "infile", "subs", "piped")

    def __init__(self, piped):
        self.words, self.group, self.subshell = [], None, False
        self.bodies, self.infile, self.subs, self.piped = None, None, [], piped

    def body(self, text):
        self.bodies = (self.bodies or []) + [text]


class Parser(object):
    def __init__(self, source):
        self.s, self.n = source, len(source)
        self.pending = []                            # heredocs announced, body not reached yet

    # -- words ------------------------------------------------------------------------------------------
    def arithmetic(self, i):
        """`((` at i: the index after `))` if this is arithmetic, else None (nested subshells)."""
        depth = 1
        for m in re.compile(r"[()]").finditer(self.s, i + 2):
            depth += 1 if m.group() == "(" else -1
            if not depth:
                return m.end() + 1 if self.s.startswith(")", m.end()) else None
        return None

    def dollar(self, i, text, pat, subs, nest, quoted):
        """`$…` or a backtick at i; appends to text/pat/subs, returns the next index."""
        s = self.s
        if s[i] == "`":
            j = i + 1
            while j < self.n and s[j] != "`":
                j += 2 if s[j] == "\\" else 1
            subs.append(Parser(re.sub(r"\\([`\\$])", r"\1", s[i + 1:j])).script(0, "", nest + 1)[0])
            end = min(j + 1, self.n)
        elif s.startswith("$((", i) and self.arithmetic(i + 1):
            end = self.arithmetic(i + 1)
        elif s.startswith("$(", i):
            cmds, end = self.script(i + 2, ")", nest + 1)
            subs.append(cmds)
        elif s.startswith("${", i):
            end = self.brace(i + 2, subs, nest + 1, quoted)
            text.append(s[i:end])
            pat.append(s[i:end])
            return end
        else:
            text.append("$")
            pat.append("$")
            return i + 1
        text.append(s[i:end])
        pat.append(LIT)
        return end

    def brace(self, i, subs, nest, quoted):
        """After `${`: the index after its `}`. Quotes and nested expansions inside it are read."""
        if nest > MAX_NEST:
            raise TooDeep()
        s, sink = self.s, []
        while i < self.n and s[i] != "}":
            m = _BRACE_PLAIN.match(s, i)
            if m:
                i = m.end()
            elif s[i] == "\\":
                i += 2
            elif s[i] == "'":
                j = -1 if quoted else s.find("'", i + 1)
                i = i + 1 if quoted else (self.n if j < 0 else j + 1)
            elif s[i] == '"':
                i = self.double(i + 1, sink, sink, subs, nest)
            else:
                i = self.dollar(i, sink, sink, subs, nest, quoted)
        return min(i + 1, self.n)

    def double(self, i, text, pat, subs, nest):
        s = self.s
        while i < self.n and s[i] != '"':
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
                i = self.dollar(i, text, pat, subs, nest, True)
        return min(i + 1, self.n)

    def word(self, i, nest):
        s, text, pat, subs = self.s, [], [], []
        while i < self.n:
            c = s[i]
            m = _PLAIN.match(s, i)
            if m:
                text.append(m.group())
                pat.append(m.group())
                i = m.end()
            elif c == "\\":
                if not s.startswith("\\\n", i):
                    text.append(s[i + 1:i + 2])
                    pat.append(_SPECIAL.sub(LIT, s[i + 1:i + 2]))
                i += 2
            elif c == "'" or s.startswith("$'", i):
                k = i + 1 if c == "'" else i + 2
                j = k
                while j < self.n and s[j] != "'":
                    if c == "'":
                        j = s.find("'", j)
                        j = self.n if j < 0 else j
                        break
                    j += 2 if s[j] == "\\" else 1
                text.append(s[k:j])
                pat.append(_SPECIAL.sub(LIT, s[k:j]))
                i = j + 1
            elif c == '"' or s.startswith('$"', i):
                i = self.double(i + (1 if c == '"' else 2), text, pat, subs, nest)
            elif c in "$`":
                i = self.dollar(i, text, pat, subs, nest, False)
            else:
                break
        return Word("".join(text), "".join(pat), subs), min(i, self.n)

    # -- commands ---------------------------------------------------------------------------------------
    def heredocs(self, i, nested):
        """The bodies that start on the line at i, in order. Returns the index after the last one."""
        pending, self.pending = self.pending, []
        for cmd, delim, dash in pending:
            body = []
            while i < self.n:
                j = self.s.find("\n", i)
                j = self.n if j < 0 else j
                line = self.s[i:j]
                line = line.lstrip("\t") if dash else line
                if line.rstrip() == delim:
                    i = j + 1
                    break
                if nested and delim and line.startswith(delim) and line[len(delim):].lstrip()[:1] == ")":
                    i = j - len(line) + len(delim)   # `EOF)`: bash ends the body here too
                    break
                body.append(line)
                i = j + 1
            cmd.body("\n".join(body))
        return min(i, self.n)

    def flat(self, i, nest, array=False):
        """Inside brackets that hold WORDS, not commands (an array, a pattern): from after `(` to after its `)`.
        array: a `#` right after the `(` is a comment too; in a pattern it is a character.
        -> (its substitutions, index)."""
        if nest > MAX_NEST:
            raise TooDeep()
        subs, first = [], i
        while i < self.n:
            c = self.s[i]
            if c == ")":
                return subs, i + 1
            if c == "(":
                more, i = self.flat(i + 1, nest + 1)
                subs.extend(more)
            elif c == "#" and (self.s[i - 1].isspace() or (array and i == first)):
                j = self.s.find("\n", i)
                i = self.n if j < 0 else j
            else:
                w, j = self.word(i, nest)
                subs.extend(w.subs)
                i = max(j, i + 1)
        return subs, i

    def blank(self, i):
        """The next index that is not whitespace or a comment."""
        while i < self.n and (self.s[i].isspace() or self.s[i] == "#" or self.s.startswith("\\\n", i)):
            if self.s[i] == "#":
                j = self.s.find("\n", i)
                i = self.n if j < 0 else j
            else:
                i += 2 if self.s[i] == "\\" else 1
        return i

    def case(self, i, nest):
        """After the word `case`: the commands of every branch -> ([Cmd], index after `esac`)."""
        out, first = [], True
        while i < self.n:                            # the subject, up to `in`
            i = self.blank(i)
            w, j = self.word(i, nest)
            if w.subs:
                out.append(Cmd(False))
                out[-1].subs.extend(w.subs)
            i = max(j, i + 1)
            if w.pat == "in" and not first:
                break
            first = False
        while True:
            i = self.blank(i)
            if i >= self.n:
                return out, self.n
            m = _ESAC.match(self.s, i)
            if m:
                return out, m.end()
            i = self.flat(i + 1 if self.s[i] == "(" else i, nest + 1)[1]
            body, i = self.script(i, "case", nest + 1)
            out.extend(body)

    def script(self, i, stop, nest):
        """Commands from i up to `stop` (")", "}", "case" = `;;` or `esac`, "" = the end) -> ([Cmd], index
        after it; `esac` itself is left for case())."""
        if nest > MAX_NEST:
            raise TooDeep()
        s, n, out = self.s, self.n, []
        sep, cur, expect, body = ";", None, None, False      # body: the next group is a function's

        def end(op):
            nonlocal cur, sep, expect
            expect = None
            if cur is not None:
                out.append(cur)
                cur = None
            elif op == "\n" and sep in ("|", "&&"):
                return                               # `curl x |⏎ sh`: the pipe goes on
            sep = op

        while i < n:
            c = s[i]
            if c != "\n" and c.isspace():
                i += 1
            elif s.startswith("\\\n", i):
                i += 2
            elif c == "\n":
                end("\n")
                i = self.heredocs(i + 1, nest > 0)
            elif c == "#":
                j = s.find("\n", i)
                i = n if j < 0 else j
            elif c == ")":
                end(";")
                if stop == ")":
                    return out, i + 1
                if stop:
                    return out, i                    # an unclosed `{` or `case` inside `( … )`
                i += 1
            elif c == "(":
                j = self.arithmetic(i) if s.startswith("((", i) else None
                if cur is None:
                    cur = Cmd(sep == "|")
                    if j:
                        i, cur.group = j, []
                    else:
                        cur.group, i = self.script(i + 1, ")", nest + 1)
                        cur.subshell, body = True, False
                elif j and len(cur.words) == 1 and cur.words[0].pat == "for":
                    i = j                            # `for ((i=1<<2; …))`
                elif re.compile(r"\(\s*\)").match(s, i) and len(cur.words) == 1:
                    cur, sep, body, i = None, ";", True, s.index(")", i) + 1        # `name ()`
                else:                                # an array, an extglob or a `[[ … ]]` pattern
                    subs, i = self.flat(i + 1, nest + 1, array=s[i - 1] == "=")
                    cur.subs.extend(subs)
            elif c == ";" or (c in "&|" and not s.startswith("&>", i)):
                two = s[i:i + 2]
                end("|" if two == "|&" or (c == "|" and two != "||") else "&&" if two in ("&&", "||") else ";")
                i += 3 if s.startswith(";;&", i) else 2 if two in ("&&", "||", "|&", ";;", ";&") else 1
                if stop == "case" and two in (";;", ";&"):
                    return out, i
            else:
                fresh = cur is None                  # is a command word expected here?
                if fresh:
                    cur = Cmd(sep == "|")
                start = i
                if s.startswith(("<(", ">("), i):
                    cmds, j = self.script(i + 2, ")", nest + 1)
                    w, i = Word(s[i:j], LIT, [cmds]), j
                elif c in "<>&":
                    m = _REDIRECT.match(s, i)
                    i, expect = m.end(), m.group()
                    continue
                else:
                    w, i = self.word(i, nest)
                    if w.text.isdigit() and s[i:i + 1] in ("<", ">") and s[i:i + 2] not in ("<(", ">("):
                        continue                     # `2>`: a file descriptor, not an argument
                    if fresh and w.pat == s[start:i]:                # unquoted: may be a keyword
                        if w.pat in _OPENERS:
                            cur = None
                            if w.pat == "time":
                                m = re.compile(r"[ \t]+-p(?=\s)").match(s, i)
                                i = m.end() if m else i
                            elif w.pat == "coproc" and _COPROC_NAME.match(s, i):
                                i = _COPROC_NAME.match(s, i).end()
                            continue
                        if w.pat == "function" and _FUNCTION.match(s, i):
                            cur, body, i = None, True, _FUNCTION.match(s, i).end()
                            continue
                        if w.pat == "{":
                            cur.group, i = self.script(i, "}", nest + 1)
                            cur.subshell, body = body, False
                            continue
                        if w.pat == "case":
                            cur.group, i = self.case(i, nest + 1)
                            continue
                        if w.pat == "}" and stop == "}":
                            cur = None
                            return out, i
                        if w.pat == "esac" and stop == "case":
                            cur = None
                            return out, start
                cur.subs.extend(w.subs)
                if expect in ("<<", "<<-"):
                    self.pending.append((cur, w.text, expect == "<<-"))
                elif expect == "<<<":
                    cur.body(w.text)
                elif expect == "<":
                    cur.infile = w
                elif expect is None and cur.group is None:
                    cur.words.append(w)
                expect = None
        for cmd, _, _ in self.pending:               # the text ended before the body: it is empty
            cmd.body("")
        self.pending = []
        end(";")
        return out, n


def parse(source):
    return Parser(source).script(0, "", 0)[0]


# --- from words to what runs ---------------------------------------------------------------------------

# wrapper -> (short options that take a value, long ones that do, positional arguments before the command)
_WRAP = {
    "sudo": ("ugpCThrtURD", {"user", "group", "prompt", "chdir", "host", "role", "type"}, 0),
    "doas": ("uC", set(), 0), "env": ("uC", {"unset", "chdir"}, 0), "nohup": ("", set(), 0),
    "setsid": ("", set(), 0), "command": ("", set(), 0), "builtin": ("", set(), 0),
    "time": ("fo", {"format", "output"}, 0), "exec": ("a", set(), 0), "nice": ("n", {"adjustment"}, 0),
    "ionice": ("cnp", {"class", "classdata"}, 0), "timeout": ("ks", {"kill-after", "signal"}, 1),
    "stdbuf": ("ioe", {"input", "output", "error"}, 0), "flock": ("wE", {"timeout"}, 1),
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


def _joined(words):
    """Arguments glued into one script, as `eval`, `ssh` and `sudo -i` do."""
    return Word(" ".join(w.text for w in words), " ".join(w.pat for w in words), [x for w in words for x in w.subs])


def unwrap(words):
    """-> (argv that really runs, [VAR=value words before it], does xargs take its stdin?)."""
    i, env, xargs = 0, [], False
    while i < len(words):
        t, name = words[i].text, _name(words[i])
        if words[i].pat in _CLOSERS or words[i].pat in _OPENERS:
            i += 1
        elif _ASSIGN.match(t):
            env.append(t)
            i += 1
        elif name in ("uv", "poetry", "pipenv") and i + 1 < len(words) and words[i + 1].text == "run":
            i = _skip_options(words, i + 2, "p", {"with", "python", "directory", "project"})
        elif name in _WRAP:
            if name == "command" and i + 1 < len(words) and words[i + 1].text in ("-v", "-V"):
                return [], env, xargs                # `command -v rm`: a lookup
            short, long_, extra = _WRAP[name]
            start = i + 1
            i = _skip_options(words, start, short, long_)
            if name == "sudo" and any(w.text in ("--login", "--shell") or re.match(r"-[A-Zbknsi]*[is]", w.text)
                                      for w in words[start:i]):
                rest = words[i:]                     # a login shell: runs its arguments, or its stdin
                if len(rest) > 1:
                    continue
                return [Word("sh")] + ([Word("-c"), _joined(rest)] if rest else []), env, xargs
            while name == "env" and i < len(words) and _ASSIGN.match(words[i].text):
                env.append(words[i].text)
                i += 1
            i += extra
            if name == "flock" and i < len(words) and words[i].text in ("-c", "--command"):
                return [Word("sh")] + words[i:], env, xargs
            xargs = xargs or name == "xargs"
        else:
            break
    return words[i:], env, xargs


def _shell_script(argv):
    """argv of a shell -> (`-c` script Word or None, script file Word or None, does it read stdin?)."""
    i, dash_c, dash_s = 1, False, False
    while i < len(argv):
        t = argv[i].text
        if t in ("-", "--"):
            i += 1
            break
        if len(t) < 2 or t[0] not in "-+":
            break
        i += 1
        if t.startswith("--"):
            i += t in ("--rcfile", "--init-file")
        else:
            dash_c = dash_c or (t[0] == "-" and "c" in t)
            dash_s = dash_s or (t[0] == "-" and "s" in t)
            i += t[-1] in "oO"                       # `-euo pipefail`
    word = argv[i] if i < len(argv) else None
    if dash_c:
        return word, None, False
    if dash_s or word is None or word.text in STDIN_FILES:
        return None, None, True
    return None, word, False


def _fetches(cmds):
    for cmd in cmds:
        if cmd.group is not None:
            if _fetches(cmd.group):
                return True
            continue
        argv = unwrap(cmd.words)[0]
        if argv and _name(argv[0]) in FETCH:
            return True
    return False


def _is_fetched_text(word):
    """Does the word BEGIN with a substitution that downloads (`"$(curl …)"`)? As a program that runs
    the download; `"echo $(curl …)"` only uses it as a value."""
    return word.pat.startswith(LIT) and any(_fetches(x) for x in word.subs)


class Stdin(object):
    """What a command would read: text known from the command line, and whether a download is in it."""
    __slots__ = ("texts", "fetched")

    def __init__(self, texts=(), fetched=False):
        self.texts, self.fetched = list(texts), fetched


NOTHING = Stdin()


class Run(object):
    """One command that runs. stdin: see Stdin. fetched_program: it executes a download. remote: on another
    host or in a container. cwd: its directory, None if unknown."""
    __slots__ = ("argv", "env", "name", "stdin", "fetched_program", "remote", "cwd")

    def __init__(self, argv, env, stdin, remote, cwd):
        self.argv, self.env, self.name, self.stdin = argv, env, _name(argv[0]), stdin
        self.fetched_program, self.remote, self.cwd = _is_fetched_text(argv[0]), remote, cwd


class Walk(object):
    def __init__(self, cwd=None):
        self.cwd, self.old = cwd, None

    def go(self, word):
        """cd: follow it, or forget where we are."""
        old, self.old = self.old, self.cwd
        if word is None:
            self.cwd = os.path.expanduser("~")
        elif word.text == "-":
            self.cwd = old
        elif self.cwd is None and not word.text.startswith(("/", "~")):
            pass
        else:
            self.cwd = join(self.cwd, word)

    def commands(self, cmds, stdin=NOTHING, depth=MAX_CODE, remote=False):
        """Yield every Run of these commands, in order."""
        out = NOTHING                                # what the last command writes into a pipe
        for cmd in cmds:
            for sub in cmd.subs:
                for r in self.apart(sub, NOTHING, depth, remote):
                    yield r
            feed = Stdin(cmd.bodies) if cmd.bodies is not None else \
                Stdin((), any(_fetches(x) for x in cmd.infile.subs)) if cmd.infile is not None else \
                out if cmd.piped else stdin
            if cmd.group is not None:
                walk = self.apart if cmd.subshell or cmd.piped else self.commands
                for r in walk(cmd.group, feed, depth, remote):
                    yield r
                out = Stdin((), feed.fetched or _fetches(cmd.group))
                continue
            for r in self.command(cmd.words, feed, depth, remote):
                yield r
            out = self.output(cmd.words, feed)

    def apart(self, cmds, stdin, depth, remote):
        """A subshell: its `cd` does not survive it."""
        cwd, old = self.cwd, self.old
        for r in self.commands(cmds, stdin, depth, remote):
            yield r
        self.cwd, self.old = cwd, old

    @staticmethod
    def output(words, feed):
        argv = unwrap(words)[0]
        name = _name(argv[0]) if argv else ""
        args = [w for w in argv[1:] if w.text[:1] != "-"]
        subs = any(_fetches(x) for w in args for x in w.subs)
        if name in ("echo", "printf"):
            return Stdin([_joined(args).text] + ([w.text for w in args] if name == "printf" else []), subs)
        if name in ("cat", "tee"):
            return Stdin(feed.texts if name == "tee" or not args else (), feed.fetched or subs)
        return Stdin((), feed.fetched or name in FETCH)

    def command(self, words, stdin, depth, remote):
        argv, env, xargs = unwrap(words)
        if not argv:
            return
        if xargs:
            stdin = NOTHING                          # xargs turns its input into arguments
        run = Run(argv, env, stdin, remote, self.cwd)
        name, code, away, feed = run.name, [], remote, NOTHING
        if name in SHELLS or name == "su":
            script, file_, reads = _shell_script(argv) if name in SHELLS else self.su(argv)
            if script is not None:
                code, feed = [script.text], stdin
                run.fetched_program = _is_fetched_text(script)
            elif reads:
                code, run.fetched_program = stdin.texts, stdin.fetched
            elif file_ is not None:
                run.fetched_program = _is_fetched_text(file_)
        elif name in ("eval", "trap", "watch"):
            k = _skip_options(argv, 1, "n", {"interval"}) if name == "watch" else 1
            word = _joined(argv[1:2] if name == "trap" else argv[k:])
            code, run.fetched_program = [word.text], _is_fetched_text(word)
        elif name in (".", "source") and len(argv) > 1:
            reads = argv[1].text in STDIN_FILES
            code = stdin.texts if reads else []
            run.fetched_program = stdin.fetched if reads else _is_fetched_text(argv[1])
        elif name == "ssh":
            k = _skip_options(argv, 1, "bcDEeFIiJLlmOopQRSWw", set()) + 1
            away = True
            code, feed = ([_joined(argv[k:]).text], stdin) if argv[k:] else (stdin.texts, NOTHING)
        elif name in CONTAINERS:
            k = next((k for k, w in enumerate(argv) if k and _name(w) in SHELLS), None)
            if k is not None and _shell_script(argv[k:])[2]:
                away, code = True, stdin.texts
        yield run
        if name in ("cd", "pushd", "popd"):
            args = [w for w in argv[1:] if w.text == "-" or w.text[:1] != "-"]
            self.go(Word("-") if name == "popd" else args[0] if args else None)
        if depth <= 0:
            return
        if name == "find":
            k = 0
            while k < len(argv):
                if argv[k].text in ("-exec", "-execdir", "-ok", "-okdir"):
                    j = k + 1
                    while j < len(argv) and argv[j].text not in (";", "+"):
                        j += 1
                    for r in self.command(argv[k + 1:j], NOTHING, depth - 1, remote):
                        yield r
                    k = j
                k += 1
        for text in code:
            if text.startswith(("$(", "`")) and run.fetched_program:
                continue                             # already judged; its inside was read as a substitution
            walk = self.commands if name == "eval" else self.apart
            for r in walk(parse(text), feed, depth - 1, away):
                yield r

    @staticmethod
    def su(argv):
        for k, w in enumerate(argv[1:], 1):
            if w.text in ("-c", "--command") and k + 1 < len(argv):
                return argv[k + 1], None, False
            if w.text.startswith("--command="):
                return Word(w.text[10:]), None, False
        return None, None, True


def join(base, word):
    """base/word as a directory; None when it cannot be known from the text."""
    if LIT in word.pat or "$" in word.pat or (base and len(base) > 4096):
        return None
    path = os.path.expanduser(word.text)
    return os.path.normpath(os.path.join(base or "/", path)) if base or os.path.isabs(path) else None


# --- the rules -----------------------------------------------------------------------------------------

_RM_TARGET = re.compile(r"(?:/|~|\$(?:HOME|PWD)|\$\{(?:HOME|PWD)[^}]*\}|(?:\.\./+)*\.\.?|\*|\.\[!\.\]\*|\.\*)"
                        r"[/*]*(?:/\.)?/*$")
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


def _runs_download(r):
    """An interpreter whose PROGRAM (not its data) is a download."""
    i = 1
    letters = {"perl": "eEhv", "php": "rfhvim"}.get(r.name) or {"p": "cmVh", "n": "ephv", "r": "eh"}[r.name[0]]
    while i < len(r.argv):
        w = r.argv[i]
        if w.text in STDIN_FILES:
            return r.stdin.fetched
        if w.text[:1] != "-":
            return _is_fetched_text(w)               # a script file: the pipe is its DATA
        if w.text in ("--version", "--help", "--eval", "--print", "--run") or \
                (not w.text.startswith("--") and any(ch in letters for ch in w.text[1:])):
            return any(_is_fetched_text(x) for x in r.argv[i + 1:i + 2])
        i += 2 if w.text in ("-W", "-X", "--require", "-r") else 1
    return r.stdin.fetched


# A NESTED secrets/ folder may be a code package. Only what is known to be source or a project file passes;
# every other name there (no extension, a folder, `*`, an extension nobody listed) is taken for a value.
_SOURCE = re.compile(r"\.(?:pyi?|[cm]?[jt]sx?|go|rs|java|kts?|rb|php|cs|c|h|cc|cpp|hpp|swift|scala|sh|tf|vue|svelte|md|rst|html"
                     r"|s?css|sql|proto|graphql|mod|sum|lock|typed|csproj|gradle)$"
                     r"|^(?:(?:package|package-lock|composer|tsconfig[\w.-]*|jest\.config|\.eslintrc)\.json|(?:Cargo|pyproject)\.toml"
                     r"|requirements[\w-]*\.txt|CMakeLists\.txt|LICENSE(?:\.txt)?|setup\.cfg|(?:pnpm-lock|Chart|kustomization)\.yaml"
                     r"|Dockerfile[\w.-]*|Makefile|Gemfile|README|CHANGELOG|\.(?:docker|npm|eslint)ignore|\.gitattributes)$")


def _secret_path(word):
    """Is this `git add` argument one of the files settings.json denies reading? -> kind or ''."""
    p = word.pat
    if p.startswith((":!", ":^", ":(exclude")):
        return ""                                    # an exclusion keeps it OUT
    parts = [x for x in re.sub(r"^:(?:\([^)]*\)|/)", "", p).split("/") if x not in ("", ".")]
    if not parts:
        return ""
    base = parts[-1]
    if re.match(r"\.env(?:\.[\w-]+)*\*?$", base) and base != ".env.example":
        return "env"
    if re.search(r"\.(?:example|sample|template)$", base) or base in ("README.md", ".gitkeep", ".gitignore"):
        return ""
    if parts[0] == "secrets":
        return "secret"
    if "secrets" in parts and not {"fixtures", "testdata"} & set(parts) and not _SOURCE.search(base):
        return "secret"
    if re.search(r"\.(?:pem|key|p12)$", base, re.I) and not {"fixtures", "testdata"} & set(parts):
        return "secret"
    return ""


def danger(command):
    """-> the reason this command must not run, or ''. The first match wins."""
    for r in Walk().commands(parse(command)):
        if r.name == "rm":
            opts, rest = _positional(r.argv[1:])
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
                            "committed (rules.md §5); in a code folder named secrets, add the source files by name")
        elif _INTERPRETER.match(r.name) and _runs_download(r):
            return "piping remote content into an interpreter (supply-chain risk, docs/security.md)"
        if r.fetched_program:
            return "piping remote content into a shell (supply-chain risk, docs/security.md)"
    return ""


def push_dirs(command, cwd):
    """-> the directory of every real `git push` this command runs on THIS machine; None for a push whose
    directory cannot be known from the text (a variable, --git-dir, GIT_DIR=). `cd` is followed."""
    out = []
    for r in Walk(cwd).commands(parse(command)):
        if r.remote or r.name != "git":
            continue
        sub, args, dirs, other = _git(r.argv)
        if sub != "push" or {o.text for o in _positional(args)[0]} & {"--dry-run", "-n", "--help", "-h"}:
            continue
        where = r.cwd
        for d in dirs:
            where = join(where, d)
        out.append(None if other or any(e.startswith("GIT_DIR=") for e in r.env) else where)
    return out

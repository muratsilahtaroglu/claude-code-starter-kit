#!/usr/bin/env python3
"""bash_input.py — parse a PreToolUse(Bash) payload for block-dangerous.sh.

stdin: the hook JSON. stdout: line 1 = "1" when the call is a FOREGROUND WAIT LOOP (rule 5), else
"0"; the rest = the command. Any parse failure exits non-zero → the hook fails open (documented
there). Stdlib only; `wait_loop()` is importable for tests.

A wait loop = an until/while loop in command position whose OWN body (between its `do` and the
matching `done`) sleeps >= 5 s (or m/h/d), run in the foreground. Field (one team, 7 days): 14
such loops held sessions ~66 min, polling jobs the same agent had started — the harness already
wakes the agent when a background job ends. Not a wait loop: a heredoc BODY (data written to a
file) — unless the heredoc feeds a shell (`bash <<EOF`), then it is code; a quoted string
(`echo 'sleep 9'`) — unless it is a `-c` script; a loop backgrounded with a trailing `&`; a short
poll (1-4 s); a sleep outside the loop's body.
"""
import json
import re
import sys

SHELLS = r"(?:ba|z|da|k)?sh"
_HEREDOC = re.compile(r"(?P<head>[^\n]*?)<<-?[ \t]*(?P<q>['\"]?)(?P<tag>[A-Za-z_]\w*)(?P=q)[^\n]*\n"
                      r"(?P<body>.*?)\n[ \t]*(?P=tag)[ \t]*(?=\n|$)", re.S)
_DASH_C = re.compile(r"(?:^|[\s;&|(])" + SHELLS + r"[ \t]+(?:-[A-Za-z]*[ \t]+)*-[A-Za-z]*c[A-Za-z]*[ \t]+"
                     r"(?P<q>['\"])(?P<body>(?:\\.|(?!(?P=q)).)*)(?P=q)(?P<after>[^;\n]*)", re.S)
_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_LOOP = re.compile(r"(?:^|[;&|({!]|\b(?:then|else|do)\b)\s*(?:until|while)\b[ \t(]")
# a keyword is a whole shell WORD: `done.flag` / `redo` are not `done` / `do`
_WORD = re.compile(r"(?:(?<=^)|(?<=[\s;&|(]))(do|done)(?=[\s;&|)<>]|$)")
_NAP = re.compile(r"(?:^|[;&|({\s])sleep[ \t]+(?:0*(?:[5-9]|[1-9]\d+)(?:\.\d+)?s?(?![\d.\w])|[\d.]+[mhd]\b|infinity\b)")


def _units(command):
    """-> [(code, background_suffix)]: the command itself plus every script it hands a shell
    (`bash -c '…'`, `bash <<EOF … EOF`), each with the text that follows it in its segment."""
    units = []

    def heredoc(m):
        if re.search(r"(?:^|[\s;&|(])" + SHELLS + r"\b", m.group("head")):
            units.append((m.group("body"), ""))  # a heredoc FED TO A SHELL is code
        return m.group("head") + "<<DATA"

    flat = _HEREDOC.sub(heredoc, command)
    for m in _DASH_C.finditer(flat):
        units.append((m.group("body"), m.group("after")))
    units.append((_QUOTED.sub("''", flat), ""))
    return units


def _background(rest):
    """A loop whose segment ends in a lone `&` (not `&&`) does not hold the session."""
    seg = re.split(r";|&&|\|\||\n", rest, maxsplit=1)[0]
    return bool(re.search(r"(?<!&)&\s*$", seg))


def _loop_bodies(code):
    """Yield (body, text after the matching `done`) for each until/while loop in command position."""
    code = _QUOTED.sub("''", code)
    for m in _LOOP.finditer(code):
        pos, depth, body_start = m.end(), 0, None
        for w in _WORD.finditer(code, pos):
            word = w.group(1)
            if word == "do":
                depth += 1
                if body_start is None and depth == 1:
                    body_start = w.end()
            elif word == "done":
                depth -= 1
                if depth == 0 and body_start is not None:
                    yield code[body_start:w.start()], code[w.end():]
                    break


def wait_loop(command, background=False):
    if background or not isinstance(command, str) or not command:
        return False
    for code, after in _units(command):
        if _background(after):
            continue
        for body, rest in _loop_bodies(code.replace("\n", ";\n")):
            if _NAP.search(body) and not _background(rest):
                return True
    return False


def main():
    t = json.load(sys.stdin).get("tool_input", {})
    c = t.get("command", "") or ""
    print("1" if wait_loop(c, bool(t.get("run_in_background"))) else "0")
    print(c)


if __name__ == "__main__":
    main()

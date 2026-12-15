#!/usr/bin/env python3
"""bash_input.py — rule 5 of block-dangerous.sh: is a Bash call a FOREGROUND WAIT LOOP?

Imported by the hook's inline parse ONLY for rule 5: the command itself (rules 1-4) never depends
on this file — if it is missing, raises, or overruns its time budget, rule 5 answers "no" and
rules 1-4 still run. Stdlib only; `wait_loop()` is the API (tests call it directly).

A wait loop = an until/while loop in command position whose CONDITION or OWN body (between its
`do` and the matching `done`) sleeps >= 5 s (or m/h/d/infinity), run in the foreground. Field
(one team, 7 days): 14 such loops held sessions ~66 min, polling jobs the same agent had started
— the harness already wakes the agent when a background job ends. Not a wait loop: a heredoc
BODY (data written to a file) — unless the heredoc feeds a shell (`bash <<EOF`), then it is code;
quoted text (`echo 'sleep 9'`) — unless it is a `-c` script; a loop backgrounded with `&`; a
short poll (1-4 s); a sleep outside the loop. Every regex here is linear (no lazy prefix retried
per start position — a 50 KB one-liner once took 23 s), and commands over MAX_CHARS are not
scanned at all.
"""
import re

MAX_CHARS = 20000
SHELLS = r"(?:ba|z|da|k)?sh"
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1")
_SHELL_WORD = re.compile(r"(?:^|[\s;&|(])" + SHELLS + r"\b")
_DASH_C = re.compile(r"(?:^|[\s;&|(])" + SHELLS + r"[ \t]+(?:-[A-Za-z]+[ \t]+)*-[A-Za-z]*c[A-Za-z]*[ \t]+"
                     r"(?:'(?P<sq>[^']*)'|\"(?P<dq>(?:\\.|[^\"\\])*)\")")
_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_LOOP = re.compile(r"(?:^|[;&|({!\n]|\b(?:then|else|do)\b)[ \t]*(?:until|while)\b[ \t(]")
# do/done count only in COMMAND position (`echo done`, `done.flag`, `case … done)` are words)
_WORD = re.compile(r"(?:^|[;&|(\n])[ \t]*(do|done)(?=[\s;&|)<>]|$)")
_NAP = re.compile(r"(?:^|[;&|({\s])sleep[ \t]+(?:0*(?:[5-9]|[1-9]\d+)(?:\.\d+)?s?(?![\d.\w])|[\d.]+[mhd]\b|infinity\b)")
_BG = re.compile(r"[ \t]*(?:\d*[<>]&?[ \t]*\S+[ \t]*)*&(?!&)")


def _strip_heredocs(command, units):
    """Replace each heredoc body with a marker; a body fed to a SHELL is code → `units`."""
    out, pos = [], 0
    while True:
        m = _HEREDOC.search(command, pos)
        if not m:
            break
        eol = command.find("\n", m.end())
        if eol < 0:
            break  # unterminated: nothing follows the marker line
        end = re.compile(r"\n[ \t]*" + re.escape(m.group(2)) + r"[ \t]*(?=\n|$)").search(command, eol)
        if not end:
            break
        head = command[command.rfind("\n", 0, m.start()) + 1:m.start()]
        if _SHELL_WORD.search(head):
            units.append((command[eol + 1:end.start()], ""))
        out.append(command[pos:eol])
        out.append("\n")
        pos = end.end()
    out.append(command[pos:])
    return "".join(out)


def _units(command):
    """-> [(code, text after it)]: the command plus every script it hands a shell."""
    units = []
    flat = _strip_heredocs(command, units)
    for m in _DASH_C.finditer(flat):
        body = m.group("sq") if m.group("sq") is not None else m.group("dq")
        after = flat[m.end():]
        units.append((body, after[:len(re.split(r";|&&|\|\||\n", after, maxsplit=1)[0]) + 1]))
    units.append((_QUOTED.sub("''", flat), ""))
    return units


def _background(rest):
    """Does the text right after a loop (or a `-c` script) send it to the background with `&`?"""
    return bool(_BG.match(rest))


def _loops(code):
    """Yield (condition + body, text after the matching `done`) for each until/while loop."""
    code = _QUOTED.sub("''", code)
    for m in _LOOP.finditer(code):
        depth, body_start = 0, None
        for w in _WORD.finditer(code, m.end() - 1):
            if w.group(1) == "do":
                depth += 1
                if body_start is None:
                    body_start = w.end()
            else:
                depth -= 1
                if depth == 0 and body_start is not None:
                    yield code[m.end():w.start()], code[w.end():]
                    break


def wait_loop(command, background=False):
    if background or not isinstance(command, str) or not command or len(command) > MAX_CHARS:
        return False
    for code, after in _units(command):
        if _background(after):
            continue
        for span, rest in _loops(code):
            if _NAP.search(span) and not _background(rest):
                return True
    return False

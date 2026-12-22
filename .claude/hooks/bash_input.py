#!/usr/bin/env python3
"""bash_input.py — reads a Bash call for block-dangerous.sh: is it a FOREGROUND WAIT LOOP (rule 5), and
which scripts does it hand a shell (`shell_scripts`, so rules 1-4 judge `bash -c` bodies too)?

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
import bisect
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
# redirections (`>a`, `2>&1`, `&> log`) then a lone `&` — never `&&`, never the `&>` redirect.
# The target excludes < > & so the repetition cannot re-split one token (it went exponential).
_BG = re.compile(r"[ \t]*(?:(?:\d*|&)[<>]&?[ \t]*[^\s<>&]+[ \t]*)*&(?![&>])")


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
    """Does the text right after a loop (or a `-c` script) send it to the background with `&` —
    directly (`done &`, `done &> log &`) or at the end of its pipeline/subshell (`done | tee x &`,
    `( … done ) &`)? Known gap: a later `wait` still holds the session; it is not followed."""
    if _BG.match(rest):
        return True
    seg = re.split(r";|&&|\|\||\n", rest, maxsplit=1)[0]
    return bool(re.search(r"(?<![&<>])&[ \t]*$", seg))


def _loops(code):
    """Yield (condition + body, text after the matching `done`) for each until/while loop."""
    code = _QUOTED.sub("''", code)
    # pair every do with its done ONCE (a stack) — rescanning per loop was quadratic on
    # `while x; do` repeated without a done
    dos, pair, stack = [], {}, []
    for w in _WORD.finditer(code):
        if w.group(1) == "do":
            dos.append((w.start(), w.end()))
            stack.append(len(dos) - 1)
        elif stack:
            pair[stack.pop()] = w
    starts = [d[0] for d in dos]
    for m in _LOOP.finditer(code):
        i = bisect.bisect_left(starts, m.end() - 1)
        if i < len(dos) and i in pair:
            done = pair[i]
            yield code[m.end():done.start()], code[done.end():]


# What may stand before a shell word that still leaves it in COMMAND position: wrappers (and their
# flags), VAR=value assignments, `timeout <n>`. Anything else (`echo bash -c …`) makes it an argument.
_LEAD = re.compile(r"(?:(?:sudo|nohup|time|command|exec|env|xargs)(?:[ \t]+-\S+)*[ \t]+"
                   r"|[A-Za-z_]\w*=\S*[ \t]+|timeout(?:[ \t]+-\S+)*[ \t]+\S+[ \t]+)*")


def shell_scripts(command, depth=2):
    """-> the scripts this command hands a shell: `bash -c '…'` / `sh -lc "…"` in COMMAND position,
    and a heredoc fed to a shell (`bash <<EOF`). Rules 1-4 of block-dangerous.sh re-check each one,
    so `bash -c 'rm -rf /'` is judged like `rm -rf /`. A `-c` that sits INSIDE quoted text (a commit
    message, `echo "… bash -c …"`) or after a non-wrapper word is data, never returned. Nested
    `-c` scripts are followed `depth` levels deep. Linear regexes; over MAX_CHARS nothing is scanned."""
    if not isinstance(command, str) or not command or len(command) > MAX_CHARS:
        return []
    heredocs = []
    flat = _strip_heredocs(command, heredocs)
    out = [body for body, _ in heredocs]
    quoted = [(q.start(), q.end()) for q in _QUOTED.finditer(flat)]
    starts = [q[0] for q in quoted]
    for m in _DASH_C.finditer(flat):
        word = m.start() + (1 if flat[m.start()] in " \t\n;&|(" else 0)
        i = bisect.bisect_right(starts, word) - 1
        if i >= 0 and quoted[i][0] < word < quoted[i][1]:
            continue  # the whole `bash -c …` is text inside a quoted string
        seg_start = max(flat.rfind(ch, 0, word) for ch in ";&|(\n") + 1
        if _LEAD.fullmatch(flat[seg_start:word].lstrip()) is None:
            continue  # `echo bash -c …`: an argument, not a command
        body = m.group("sq") if m.group("sq") is not None else re.sub(r"\\(.)", r"\1", m.group("dq"))
        out.append(body)
        if depth > 0:
            out.extend(shell_scripts(body, depth - 1))
    return out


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

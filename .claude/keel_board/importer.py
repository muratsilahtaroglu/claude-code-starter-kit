"""Fold a Keel project's work surfaces into ONE `Board` (models.py) — read-only, deterministic.

SOURCES, most reliable first (each value keeps the source it came from):
  1. roster        .claude/agents/team-*.md (`Role:`), .claude/project-owner, reports/team/<folders>
  2. PLAN.md       phase table (columns located by HEADER NAME, like the reground hook),
                   `_Current focus` line, Fix log
  3. index         reports/team/README.md lines `- [ ] `<file>` · <id> · <what> · <status>` —
                   grouped by canonical id; the HISTORY lives here (TASKS deletes closed items)
  4. TASKS.md      `## Now`/`## Review`/`## Next`/`## Discovered` + `### <lane>` — the LIVE state
  5. spec/fix      header lines `assigned by:` / `Atayan:` / `Atama:` (the assigner, RECORDED),
                   `origin:` / `Source:` / `Kaynak:`, the opening section (summary), and the
                   `## Comprehension log` authors (contributions)
  6. status files  reports/team/<lane>/status (or `durum`): what each lane is doing right now
  7. board.md      `## Requests …` sections: an agent's own proposals → status `proposed`, origin self
  8. git           (optional, bounded by days) tags = releases; commit subjects naming an item id
                   and `(@lane)` → per-item events

The formats differ per project (English/Turkish tokens, `me137r2` vs `CO-LO r9`, status as the last
` · ` field or inside backticks). Everything is matched defensively and a line that cannot be read
is COUNTED in `stats`/`warnings`, never dropped silently. Unknown status tokens map to `unknown`;
a project extends the token map in `.claude/keel-board.json` (`status_map`).
"""

from __future__ import annotations

import datetime as _dt
import glob
import json
import os
import re
import subprocess  # noqa: S404 — fixed argv, no shell
import time

from models import (
    Artifact,
    Board,
    Contribution,
    Event,
    FixLogEntry,
    Person,
    Phase,
    Provenance,
    Release,
    Stats,
    Warning_,
    WorkItem,
)

# --- tokens ---------------------------------------------------------------------------------------

# Every status word seen on the field surfaces (TASKS tokens · status files · index), EN + TR.
STATUS_MAP = {
    "proposed": "proposed", "oneri": "proposed", "öneri": "proposed",
    "planned": "planned", "todo": "planned",
    "assigned": "assigned", "waiting": "assigned", "bekliyor": "assigned", "queued": "assigned",
    "working": "working", "calisiyor": "working", "çalışıyor": "working", "wip": "working",
    "open": "working", "in-progress": "working",
    "blocked": "blocked", "blokede": "blocked",
    "parked": "parked",
    "delivered": "delivered", "teslim": "delivered",
    "verified": "verified",
    "closed": "closed", "accepted": "closed", "done": "closed", "superseded": "closed",
    "rejected": "rejected", "refuted": "refuted",
}
IDLE_WORDS = {"idle", "bosta", "boşta"}
STATUS_ORDER = ["working", "blocked", "assigned", "delivered", "verified", "parked", "planned",
                "proposed", "unknown", "closed", "rejected", "refuted"]

DATE_RE = re.compile(r"(?<!\d)(20\d\d-\d\d-\d\d)(?!\d)")   # not \b: `_` is a word char
CLOSED_RE = re.compile(r"closed\s+(20\d\d-\d\d-\d\d)\s+(accepted|rejected|refuted)")
INDEX_LINE_RE = re.compile(r"^\s*- \[([ xX])\]\s+`([^`]+)`\s*·\s*(.*)$")
ITEM_START_RE = re.compile(r"^(\s*)- \[([ xX])\]\s*(.*)$")
BASE_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*$")
TIER_RE = re.compile(r"\bT([0-3])\b")
AT_RE = re.compile(r"@([A-Za-z][A-Za-z0-9_.-]*[A-Za-z0-9])")
PATH_RE = re.compile(r"(?:reports|scratch|docs)/[A-Za-z0-9_./@-]+\.(?:md|txt)")
BACKTICK_RE = re.compile(r"`([^`]+)`")
# The assigner, recorded in a spec/fix header: `**assigned by:** …`, `**Atayan:** …`, `Atama: …`,
# and the kit's own skeleton line `**Assigned by:** owner · 2026-12-02 · origin: owner`.
ASSIGNED_RE = re.compile(
    r"(?im)(?:^|·)[\s>*-]*(?:\*\*)?(?:(assigned[ _-]by)(?:\*\*)?\s*(?::|(?=\s*(?:\*\*)?\s*"
    r"(?:the\s+)?(?:@|owner\b|orche|orkes)))|(atayan|atama)(?:\*\*)?\s*:)"
    r"\s*(?:\*\*)?\s*([^\n]+)")
ORIGIN_RE = re.compile(
    r"(?im)(?:^|·)[\s>*-]*(?:\*\*)?(origin|source|kaynak)(?:\*\*)?\s*:\s*(?:\*\*)?\s*([^·\n]+)")
OWNER_WORDS = re.compile(r"(?i)\bowner\b|\bsahib|\bbey\b|\bhan[ıi]m\b")
# the owner decided and the orchestrator relayed it: `orchestrator, on the owner's choice`
RELAY_OWNER = re.compile(r"(?i)on the owner'?s (?:choice|decision|call|request)|"
                         r"owner'?s (?:decision|choice|call)|owner(?:'?[ıi]n)? karar")
ORCH_WORDS = re.compile(r"(?i)orche?strat|orkestrat")
SELF_WORDS = re.compile(r"(?i)\bself\b|\bkendi\b|own proposal|kendi önerisi")
REVIEW_WORDS = re.compile(r"(?i)(?<![A-Za-z])(?:rvf?\d+|rvf(?![A-Za-z])|review|bulgu|finding)")
CANON_ORIGINS = ("owner", "orchestrator", "self", "review_finding", "discovered")
REQUESTED_RE = re.compile(r"(?i)requested[ _-]by\s*:?\s*@([A-Za-z][A-Za-z0-9_.-]*[A-Za-z0-9])")
DISCOVERED_WORDS = re.compile(r"(?i)discovered|keşf|kesf")
# An owner decision quoted on a TASKS line: `owner 11-28`, `owner 2026-12-02`, `(owner «…»)`.
OWNER_QUOTE_RE = re.compile(r"(?i)\bowner\s+(?:20\d\d-)?\d\d-\d\d|\bowner\s*«|«[^»]{3,}»")
SUMMARY_HEADINGS = ("bir satırlık sonuç", "one-line result", "one line result", "summary",
                    "özet", "goal", "amaç", "problem", "what", "context", "bağlam")


def parse_id(token: str, strict: bool = False):
    """`me137r2` → ('me137', None, 'r2') · `CO-LO r9` → ('CO-LO', None, 'r9') ·
    `ka4/1` → ('ka4/1', 'ka4', None) · `E-profil/2` → ('E-profil/2', 'E-profil', None).
    Returns None for anything that is not shaped like an item id (free text in the id column).
    `strict` (free text, e.g. a TASKS line with no id): a digit-less id must be UPPER-case
    (`CO-DO`) or an epic — so `re-run`, `e-mail` are words there, not two items to merge."""
    t = token.strip().strip("*`").strip()
    if not t or len(t) > 32 or re.match(r"^[0-9a-f]{7,40}$", t):   # a git sha is not an item
        return None
    rnd = None
    m = re.match(r"^(.+?)\s+(r\d+[a-z]?)$", t) or re.match(r"^(.*\d)(r\d+[a-z]?)$", t)
    if m:
        t, rnd = m.group(1), m.group(2)
    parent = None
    m = re.match(r"^(.+?)/(\d+)$", t)
    if m:
        parent = m.group(1)
        if not BASE_ID_RE.match(parent):
            return None
    elif not BASE_ID_RE.match(t):
        return None
    base = parent or t
    if not re.search(r"\d", base):
        # no digit: only a short-segment code (`CO-DO`, `co-cb`), an epic (`E-profil`) or a
        # sub-item of an upper-case code (`KD/2`) — `delivered`, `arg-stability` are words
        segs = base.split("-")
        if strict and not (base.upper() == base or re.match(r"^E-[A-Za-z]+$", base)):
            return None
        if not ((len(segs) > 1 and all(len(x) <= 4 for x in segs))
                or re.match(r"^E-[A-Za-z]+$", base)
                or (parent and base.isupper() and len(base) <= 4)):
            return None
    return t, parent, rnd


def first_id(field: str, strict: bool = False):
    """The first id-shaped token of a free-text field: `CO-DO backend half` → CO-DO,
    `**E-abs** (epic body)` → E-abs, `CO-LO r9 (T2)` → CO-LO + round r9."""
    toks = [x.strip("*`()[]{},;:.!?«»\"'") for x in field.split()[:5]]
    for k, tok in enumerate(toks):
        if not tok:
            continue
        nxt = toks[k + 1] if k + 1 < len(toks) else ""
        if re.match(r"^r\d+[a-z]?$", nxt):
            pid = parse_id(tok + " " + nxt, strict)
            if pid:
                return pid
        pid = parse_id(tok, strict)
        if pid:
            return pid
    return None


def map_status(word: str, extra: dict | None = None):
    w = (word or "").strip().strip("`*[]").lower()
    w = w.split()[0] if w.split() else ""
    w = w.rstrip(":;,.")
    if extra and w in extra:
        return extra[w]
    return STATUS_MAP.get(w)


def index_status(line: str, checked: bool, extra=None):
    """(status, raw, date, owner_part) of one index line. Field order differs per project, so:
    a dated `closed … accepted|rejected|refuted` anywhere wins; else the LAST ` · ` field; else
    the last backticked status word; else the checkbox."""
    owner_part = None
    m = re.search(r"owner part:\s*([^·)]+)", line)
    if m:
        owner_part = m.group(1).strip()
    closes = CLOSED_RE.findall(line)
    if closes:
        date, verdict = closes[-1]
        return {"accepted": "closed"}.get(verdict, verdict), "closed %s %s" % (date, verdict), \
            date, owner_part
    last = line.rsplit(" · ", 1)[-1].strip().strip("`").strip()
    st = map_status(last, extra)
    if st:
        return st, last.split(" — ")[0][:60], None, owner_part
    for tok in reversed(BACKTICK_RE.findall(line)):
        st = map_status(tok, extra)
        if st and not tok.endswith(".md"):
            return st, tok[:60], None, owner_part
    return ("closed" if checked else "unknown"), ("[x]" if checked else "no status word"), None, \
        owner_part


def artifact_kind(fname: str) -> str:
    f = fname.lower()
    if "_spec" in f:
        return "spec"
    if "_fix_" in f or f.endswith("_fix.md"):
        return "fix"
    if "_review_" in f or re.match(r"^rvf?\d*_", f):   # rv12_…, rvf_…, rv_…
        return "review"
    return "report"


def review_target(fname: str):
    m = re.search(r"_review_([A-Za-z0-9-]+?(?:r\d+[a-z]?)?)(?:_20\d\d-\d\d-\d\d|_r\d+|\.md|_)",
                  fname)
    return parse_id(m.group(1)) if m else None


def clean(text: str, n: int = 400) -> str:
    t = re.sub(r"\s+", " ", (text or "")).strip()
    t = t.replace("**", "")
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def classify_assigner(raw: str, orch_ids=(), owner_ids=()):
    """(value, origin) from an assigner's raw text — None when it names no actor.
    The FIRST actor named is the assigner; later words are context: `@orch (owner away until …)`
    is the orchestrator. One exception, a relayed decision: `orchestrator, on the owner's
    choice` is the OWNER's. An @tag is resolved against the roster (the orchestrator may be called
    `@lead`); only a non-orchestrator, non-owner @tag is a lane assigning itself."""
    t = (raw or "").strip()
    if not t or t.startswith("<"):   # an unfilled template line is not a record
        return None, "unknown"
    if RELAY_OWNER.search(t):
        return "owner", "owner"
    cands = []
    m = OWNER_WORDS.search(t)
    if m:
        cands.append((m.start(), "owner"))
    for oid in owner_ids:
        m = re.search(r"(?<![\w@])%s(?!\w)" % re.escape(oid), t)
        if m:
            cands.append((m.start(), "owner"))
    m = ORCH_WORDS.search(t)
    if m:
        cands.append((m.start(), "orchestrator"))
    m = AT_RE.search(t)
    if m:
        cands.append((m.start(), "@" + m.group(1)))
    if not cands:
        return ("self", "self") if SELF_WORDS.search(t) else (None, "unknown")
    who = min(cands)[1]
    if who.startswith("@"):
        name = who[1:]
        if name in orch_ids or ORCH_WORDS.search(name):
            return "orchestrator", "orchestrator"
        if name in owner_ids:
            return "owner", "owner"
        return name, "self"
    return who, who


def owner_id_of(fname: str):
    """The item a spec / solution note belongs to, by its file name (`co_lo_spec.md` → CO-LO)."""
    m = re.match(r"^(.+?)_(spec|fix)(?:_|\.md)", fname)
    if not m:
        return None
    for c in (m.group(1), m.group(1).replace("_", "-"), m.group(1).replace("_", "/")):
        pid = parse_id(c)
        if pid:
            return pid
    return None


# --- pure parsers (text in, data out — the unit tests feed these directly) ------------------------

def parse_plan(text: str):
    """→ (phases, current_focus, fix_log). Columns are found by header name (`id`, `phase`,
    `status`, `owner`, `after`, `gate…`, `since`) — a project that adds a column keeps working."""
    phases, fixes, focus = [], [], None
    m = re.search(r"^_?Current focus[^\n]*", text, re.M)
    if m:
        focus = clean(m.group(0).strip("_ ").split(":", 1)[-1], 700)
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        row = lines[i]
        if row.lstrip().startswith("|"):
            head = [c.strip().lower() for c in row.strip().strip("|").split("|")]
            j = i + 1
            if j < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[j]):
                j += 1
            body = []
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                body.append([c.strip() for c in lines[j].strip().strip("|").split("|")])
                j += 1
            col = {h: k for k, h in enumerate(head)}
            if "id" in col and "status" in col:
                gate_k = next((k for h, k in col.items() if h.startswith("gate")), None)
                for cells in body:
                    def cell(name, cells=cells):
                        k = col.get(name)
                        return cells[k].strip() if k is not None and k < len(cells) else ""
                    pid = cell("id").strip("`")
                    if not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", pid):
                        continue
                    after = [a.strip() for a in re.split(r"[,\s]+", cell("after"))
                             if a.strip() and a.strip() != "-"]
                    owners = [o.strip().lstrip("@") for o in re.split(r"[,\s]+", cell("owner"))
                              if o.strip().lstrip("@")]
                    gate = cells[gate_k].strip() if gate_k is not None and gate_k < len(cells) \
                        else ""
                    phases.append(dict(id=pid, title=clean(cell("phase"), 200),
                                       status=cell("status").lower() or "todo", owners=owners,
                                       after=after, gate=clean(gate, 1200) or None,
                                       since=cell("since") or None))
            elif {"date", "fix"} <= set(col):
                for cells in body:
                    d = cells[col["date"]] if col["date"] < len(cells) else ""
                    f = cells[col["fix"]] if col["fix"] < len(cells) else ""
                    p = cells[col["phase"]] if "phase" in col and col["phase"] < len(cells) \
                        else ""
                    if f.strip():
                        fixes.append(dict(date=(DATE_RE.search(d) or [None])[0] if d else None,
                                          fix=clean(f, 400), phase=p.strip() or None))
            i = j
            continue
        i += 1
    ids = {p["id"] for p in phases}
    for p in phases:
        v = re.match(r"^(v\d+)", p["id"])
        p["version"] = v.group(1) if v else None
        if "_" in p["id"]:
            p["parent"] = p["id"].rsplit("_", 1)[0]
        else:
            m2 = re.match(r"^(.*\d)[a-z]$", p["id"])
            p["parent"] = m2.group(1) if m2 and m2.group(1) in ids else None
    return phases, focus, fixes


def parse_tasks(text: str, extra=None):
    """→ list of dicts, one per `- [ ]` item: section, lane, the joined text (an item continues on
    indented lines until a line starting `- [`, `#`, `>` or a blank line)."""
    out, section, lane, cur = [], "", None, None

    def flush():
        if cur is not None:
            out.append(cur)

    for raw in text.splitlines():
        if raw.startswith("## "):
            flush()
            cur = None
            section, lane = raw[3:].strip(), None
            continue
        if raw.startswith("### "):
            flush()
            cur = None
            lane = raw[4:].strip()
            continue
        m = ITEM_START_RE.match(raw)
        if m:
            flush()
            cur = dict(section=section, lane=lane, checked=m.group(2) != " ", text=m.group(3))
            continue
        # `## Discovered` is an inbox of PLAIN bullets (`- <date> — <what>`), not checkboxes
        d = re.match(r"^- (?!\[)(.+)$", raw)
        if d and section_kind(section) == "discovered":
            flush()
            cur = dict(section=section, lane=lane, checked=False, text=d.group(1))
            continue
        if cur is not None:
            s = raw.strip()
            if not s or s.startswith(("#", ">")) or not raw[:1].isspace():
                flush()
                cur = None
            else:
                cur["text"] += " " + s
    flush()
    return [dict(t, **parse_task_text(t["text"], extra)) for t in out]


def section_kind(section: str) -> str:
    s = section.lower()
    for key, words in (("now", ("now", "şimdi")), ("review", ("review",)),
                       ("next", ("next", "sonra", "backlog")),
                       ("discovered", ("discovered", "keşf")),
                       ("waiting", ("waiting", "bekle", "owner"))):
        if any(s.startswith(w) or (" " + w) in s for w in words):
            return key
    return "other"


def parse_task_text(text: str, extra=None) -> dict:
    t = text.strip()
    token = None
    m = re.match(r"^\[([^\]]+)\]\s*", t)
    if m:
        token, t = m.group(1), t[m.end():]
    bold = re.match(r"^\*\*(.+?)\*\*", t)
    head = bold.group(1) if bold else t
    m = re.match(r"^\W*([A-Za-z][A-Za-z0-9/_-]*(?:\s?r\d+[a-z]?)?)", head)
    pid = parse_id(m.group(1), strict=True) if m else None
    if pid is None:
        pid = first_id(head.split(":")[0], strict=True)
    title = None
    if bold:
        parts = re.split(r"\s[—–-]\s", bold.group(1), maxsplit=1)
        title = parts[1] if len(parts) > 1 else bold.group(1)
    else:
        rest = head[m.end():] if (m and pid) else head
        rest = re.sub(r"^\s*@\S+", "", rest)
        rest = re.sub(r"^\s*\(?T[0-3]\)?", "", rest)
        rest = re.sub(r"^\s*(PARKED)?\s*(\([^)]*\))?\s*[:—–-]?\s*", "", rest)
        title = rest.split(" · ")[0]
    tier = TIER_RE.search(t)
    due = re.search(r"due:?\s*(20\d\d-\d\d-\d\d)", t)
    dw = re.search(r"done-when:\s*(.+)$", t)
    op = re.search(r"owner part:\s*([^)·]+)", t)
    at = AT_RE.search(t)
    return dict(
        token=token,
        id=pid,
        title=clean(title or t, 180),
        tier=("T" + tier.group(1)) if tier else None,
        due=due.group(1) if due else None,
        done_when=clean(dw.group(1), 500) if dw else None,
        owner_part=clean(op.group(1), 200) if op else None,
        assignee=at.group(1) if at else None,
        parked=bool(re.search(r"\bPARKED\b|\bpark(ed)?\b", t, re.I)),
        blocked=bool(re.search(r"\bblocked\b|\bblokede\b", t, re.I)),
        verified="verified" in t.lower(),
        owner_quote=(OWNER_QUOTE_RE.search(t).group(0) if OWNER_QUOTE_RE.search(t) else None),
        token_status=map_status(token, extra) if token else None,
        fields=[f.strip() for f in t.split(" · ")],
        paths=PATH_RE.findall(t) + [b for b in BACKTICK_RE.findall(t) if b.endswith(".md")],
    )


def parse_index(text: str, extra=None):
    """→ (entries, total_lines, unparsed). An entry = one index line (one REPORT file)."""
    entries, total, unparsed, author = [], 0, 0, None
    for raw in text.splitlines():
        if raw.startswith("## "):
            m = re.match(r"^##\s+@?([A-Za-z0-9_.-]+)/?", raw)
            author = m.group(1) if m else None
            continue
        m = INDEX_LINE_RE.match(raw)
        if not m:
            continue
        total += 1
        checked, path, rest = m.group(1) != " ", m.group(2).strip(), m.group(3)
        parts = [p.strip() for p in rest.split(" · ")]
        first = re.split(r"\s[—–]\s", parts[0], maxsplit=1)[0] if parts else ""
        pid = first_id(first)
        if pid is None:   # the id may be the file's own prefix (`ka2_plan_…md` → ka2)
            fm = re.match(r"^([A-Za-z]+\d+(?:r\d+[a-z]?)?)_", os.path.basename(path))
            pid = parse_id(fm.group(1)) if fm else None
        if pid is None:
            unparsed += 1
            continue
        status, raw_status, date, owner_part = index_status(raw, checked, extra)
        tier = TIER_RE.search(rest[:120])
        what = parts[1] if len(parts) > 1 else rest
        what = re.sub(r"^T[0-3]\s*[—–-]\s*", "", what)
        entries.append(dict(id=pid, path=path, section=author, status=status,
                            status_raw=raw_status, date=date, owner_part=owner_part,
                            tier=("T" + tier.group(1)) if tier else None,
                            what=clean(what, 300)))
    return entries, total, unparsed


def parse_status_line(line: str, extra=None):
    """One lane's `status`/`durum` first line → dict(id, state, at, text) — tolerant of the field
    variants (`<id> · <state> · <time> · <text>`, `<state> · <date> · <text>`, free text)."""
    parts = [p.strip() for p in line.strip().split(" · ")]
    out = dict(id=None, state=None, at=None, text=clean(line, 240))
    for k, p in enumerate(parts):
        w = p.split()[0].lower() if p.split() else ""
        if out["state"] is None and (w in IDLE_WORDS or map_status(w, extra)):
            out["state"] = "idle" if w in IDLE_WORDS else map_status(w, extra)
            if k > 0 and parse_id(parts[0]):
                out["id"] = parts[0]
            continue
        if out["at"] is None and DATE_RE.search(p):
            out["at"] = p[:20]
    if out["id"] is None and parts and parse_id(parts[0].split(" ")[0]):
        out["id"] = parts[0].split(" ")[0]
    return out


def parse_spec(text: str) -> dict:
    """Header facts of a spec / solution note."""
    head = text[:16000]
    title = re.search(r"^#\s+(.+)$", head, re.M)
    a = ASSIGNED_RE.search(head)
    assigned_raw = a.group(3).split(" · ")[0].strip(" *") if a else None
    if assigned_raw and assigned_raw.startswith("<"):
        assigned_raw = None
    o = ORIGIN_RE.search(head)
    origin_raw = o.group(2).strip(" *") if o else None
    if origin_raw and origin_raw.startswith("<"):
        origin_raw = None
    rq = REQUESTED_RE.search(head)
    summary = None
    for sm in re.finditer(r"^##\s+([^\n]+)\n(.*?)(?=^##\s|\Z)", head, re.M | re.S):
        if sm.group(1).strip().lower().startswith(SUMMARY_HEADINGS):
            summary = clean(sm.group(2), 600)
            break
    if summary is None and title:
        after = head[title.end():]
        paras = [p for p in re.split(r"\n\s*\n", after) if p.strip()]
        for p in paras:
            s = p.strip()
            if s.startswith("#") or re.match(r"^[-*]\s+\*\*", s) or s.startswith("|"):
                continue
            summary = clean(s.lstrip("> "), 600)
            break
    comp = []
    cm = re.search(r"^##\s+(?:Comprehension log|Kavrama[^\n]*)$(.*?)(?=^##\s|\Z)", text,
                   re.M | re.S | re.I)
    if cm:
        for d, who in re.findall(r"^###\s+(20\d\d-\d\d-\d\d)[^@\n]*@([A-Za-z0-9_.-]+)",
                                 cm.group(1), re.M):
            comp.append((who.rstrip("."), d))
    return dict(title=clean(title.group(1), 200) if title else None, assigned_raw=assigned_raw,
                requested_by=rq.group(1) if rq else None,
                origin_raw=clean(origin_raw, 200) if origin_raw else None, summary=summary,
                comprehension=comp)


ID_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9/-]*\d[A-Za-z0-9/-]*")


def mentions_known(text: str, items: dict) -> bool:
    """A board line naming an item the board already knows is a note ABOUT existing work (a
    delivery log, a follow-up) — not a proposal for new work."""
    for tok in ID_TOKEN_RE.findall(text):
        pid = parse_id(tok)
        if pid and (pid[0].lower() in items or (pid[1] or "").lower() in items):
            return True
    return False


PROPOSAL_TAG_RE = re.compile(r"(?i)^\s*(?:\[proposal\]|\[öneri\]|proposal:|öneri:)\s*")
PROPOSAL_WORDS = re.compile(r"(?i)\bpropos|\böner|\bsuggest|\bepic\b|\bepik\b|\bnew item|"
                            r"\byeni kalem")
LOG_WORDS = re.compile(r"(?i)\b(delivered|delivery|merged|ack|teslim|closed|done|go|pass|fail|"
                       r"wip|refuted)\b")


def parse_requests(text: str, limit: int = 10):
    """A worker's PROPOSALS for new work, from its board's `## Requests …` section(s) →
    [(text, confidence)]. The kit convention is an explicit tag — `- [proposal] <what + why>` —
    which is RECORDED. Older boards used the section as a running log too (deliveries, acks), so
    an untagged line counts only if it reads like a proposal and not like a log entry
    (INFERRED)."""
    out = []
    for sm in re.finditer(r"^##\s+[^\n]*(?:request|istek|talep)[^\n]*$(.*?)(?=^##\s|\Z)", text,
                          re.M | re.S | re.I):
        for line in sm.group(1).splitlines():
            m = re.match(r"^\s*- (?!\[x\])(.+)$", line)
            if not m or len(m.group(1).strip()) <= 3:
                continue
            body = m.group(1).strip()
            tag = PROPOSAL_TAG_RE.match(body)
            if tag:
                out.append((body[tag.end():], "recorded"))
            elif PROPOSAL_WORDS.search(DATE_RE.sub("", body, 1).strip()[:40]) \
                    and not LOG_WORDS.search(body):
                out.append((body, "inferred"))
    return out[-limit:]


# --- the filesystem layer -------------------------------------------------------------------------

def _read(path: str, limit: int | None = None):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(limit) if limit else fh.read()
    except OSError:
        return None


def load_config(root: str) -> dict:
    cfg = {"lang": "en", "port": 8765, "status_map": {}, "proposals_per_board": 10,
           "git_days": 30, "reserved_ports": []}
    raw = _read(os.path.join(root, ".claude", "keel-board.json"))
    if raw:
        try:
            user = json.loads(raw)
            if isinstance(user, dict):
                cfg.update({k: v for k, v in user.items() if k in cfg})
        except ValueError:
            cfg["_error"] = ".claude/keel-board.json is not valid JSON — defaults used"
    cfg["status_map"] = {str(k).lower(): v for k, v in (cfg.get("status_map") or {}).items()
                         if v in set(STATUS_MAP.values())}
    return cfg


def _git(root: str, *args: str):
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,  # noqa: S603,S607
                           timeout=20)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def resolve_report_path(root: str, path: str, section: str | None):
    """Index paths come in three spellings: `reports/team/x/f.md`, `x/f.md`, bare `f.md` (relative
    to the section's folder). A closed report may have been swept into `done/` — check there too."""
    if path.startswith("reports/"):
        rel = path
    elif "/" in path:
        rel = "reports/team/" + path
    elif section:
        rel = "reports/team/%s/%s" % (section, path)
    else:
        rel = path
    if os.path.isfile(os.path.join(root, rel)):
        return rel, True
    d, f = os.path.split(rel)
    alt = os.path.join(d, "done", f)
    if os.path.isfile(os.path.join(root, alt)):
        return alt, True
    return rel, False


def _author_of(rel: str, fallback):
    parts = rel.split("/")
    if len(parts) >= 4 and parts[0] == "reports" and parts[1] == "team":
        return parts[2]
    return fallback


def build_board(root: str, git_days: int | None = None, cfg: dict | None = None) -> Board:
    t0 = time.time()
    root = os.path.abspath(root)
    cfg = cfg or load_config(root)
    extra = cfg.get("status_map") or {}
    if git_days is None:
        git_days = int(cfg.get("git_days") or 0)
    warnings: list[Warning_] = []
    if cfg.get("_error"):
        warnings.append(Warning_(source=".claude/keel-board.json", message=cfg["_error"]))

    # 1. people
    people: dict[str, Person] = {}
    owner_id = (_read(os.path.join(root, ".claude", "project-owner")) or "").strip() or None
    for f in sorted(glob.glob(os.path.join(root, ".claude", "agents", "team-*.md"))):
        name = os.path.basename(f)[5:-3]
        role_m = re.search(r"^Role:\s*(.+)$", _read(f, 8000) or "", re.M)
        role = role_m.group(1).strip() if role_m else None
        kind = "orchestrator" if role and role.lower().startswith("orchestrator") else "worker"
        people[name] = Person(id=name, kind=kind, display_name=name, role=role)
    team_dir = os.path.join(root, "reports", "team")
    for d in sorted(glob.glob(os.path.join(team_dir, "*", ""))):
        name = os.path.basename(os.path.dirname(d))
        if name not in people:
            people[name] = Person(id=name, kind="owner" if name == owner_id else "human",
                                  display_name=name)
    if owner_id and owner_id not in people:
        people[owner_id] = Person(id=owner_id, kind="owner", display_name=owner_id)
    orch = next((p.id for p in people.values() if p.kind == "orchestrator"), None)
    orch_ids = {p.id for p in people.values() if p.kind == "orchestrator"}
    owner_ids = {p.id for p in people.values() if p.kind == "owner"}

    # 2. plan
    plan_text = _read(os.path.join(root, "PLAN.md")) or ""
    raw_phases, focus, fixes = parse_plan(plan_text)
    phases = [Phase(**p) for p in raw_phases]
    phase_ids = {p.id for p in phases}
    current_versions = sorted({p.version for p in phases if p.version and p.status == "wip"})

    items: dict[str, WorkItem] = {}

    def item(pid, title=None) -> WorkItem:
        disp, parent, rnd = pid
        key = disp.lower()
        it = items.get(key)
        if it is None:
            it = WorkItem(id=disp, title=title or disp, parent=parent)
            if disp.startswith("E-"):
                it.epic = (parent or disp).split("/")[0]
            items[key] = it
        if rnd and rnd not in it.rounds:
            it.rounds.append(rnd)
        return it

    # 3. index (history)
    idx_text = _read(os.path.join(team_dir, "README.md")) or ""
    stamps: dict = {}
    review_links: list = []
    entries, idx_total, idx_unparsed = parse_index(idx_text, extra)
    missing_files = []
    for e in entries:
        rel, exists = resolve_report_path(root, e["path"], e["section"])
        if not exists:
            missing_files.append(rel)
        author = _author_of(rel, e["section"])
        it = item(e["id"], e["what"])
        kind = artifact_kind(os.path.basename(rel))
        date = e["date"] or (DATE_RE.search(os.path.basename(rel)) or [None])[0]
        it.artifacts.append(Artifact(path=rel, kind=kind, author=author,
                                     status_raw=e["status_raw"], date=date, exists=exists))
        if e["tier"] and not it.tier:
            it.tier = e["tier"]
        if e["owner_part"]:
            it.owner_part = clean(e["owner_part"], 200)
        role = {"spec": "spec", "fix": "implement", "review": "review"}.get(kind, "report")
        if author:
            it.contributions.append(Contribution(who=author, role=role, artifact=rel, at=date,
                                                 confidence="inferred" if role == "spec"
                                                 else "recorded"))
        if kind == "review":
            tgt = review_target(os.path.basename(rel))
            if tgt and tgt[0].lower() != it.id.lower():
                review_links.append((tgt, rel, author, date, e["status_raw"], exists))
        it.events.append(Event(at=date, by=author, kind="report",
                               text="%s · %s" % (os.path.basename(rel), e["status_raw"] or "?"),
                               source="reports/team/README.md"))
        # history status: the newest-dated line wins. On the SAME date a terminal verdict
        # (closed/rejected/refuted) outranks a plain status, which outranks a status-less line —
        # an evidence file filed the day an item closed must not reopen it. Then file order.
        rank = 2 if e["status"] in ("closed", "rejected", "refuted") else \
            (0 if e["status"] == "unknown" else 1)
        stamp = (date or "", rank, len(it.events))
        if stamp >= stamps.get(it.id.lower(), ("", -1, -1)):
            stamps[it.id.lower()] = stamp
            it.status, it.status_raw = e["status"], e["status_raw"]
            it.status_source = "reports/team/README.md"
            it.closed_at = e["date"] if e["status"] in ("closed", "rejected", "refuted") else None
    if missing_files:
        warnings.append(Warning_(source="reports/team/README.md",
                                 message="%d index line(s) point at a file that is not on disk, "
                                         "e.g. %s" % (len(missing_files), missing_files[0])))
    if idx_unparsed:
        warnings.append(Warning_(source="reports/team/README.md",
                                 message="%d index line(s) carry no readable item id in their "
                                         "second field — not on the board" % idx_unparsed))

    # 4. TASKS (live)
    tasks = parse_tasks(_read(os.path.join(root, "TASKS.md")) or "", extra)
    seen_on_tasks: set = set()
    for t in tasks:
        if t["text"].lstrip().startswith(("<", "_(")):   # template placeholder / "(empty)"
            continue
        if t["id"] is None:
            if section_kind(t["section"]) == "discovered" and len(t["text"]) > 3:
                key = "discovered-%d" % (sum(1 for k in items if k.startswith("discovered-")) + 1)
                items[key] = WorkItem(id=key, title=clean(t["text"], 180), status="proposed",
                                      origin="discovered", status_source="TASKS.md",
                                      on_board=True)
            elif t["text"].strip() and not t["text"].startswith("<"):
                warnings.append(Warning_(source="TASKS.md",
                                         message="item without a readable id: " +
                                                 clean(t["text"], 90)))
            continue
        if t["id"][0].lower() in seen_on_tasks:
            warnings.append(Warning_(source="TASKS.md",
                                     message="two TASKS lines share id %s — shown as ONE item"
                                             % t["id"][0]))
        seen_on_tasks.add(t["id"][0].lower())
        it = item(t["id"])
        it.on_board = True
        it.title = t["title"] or it.title
        lane = (t["lane"] or "").split()[0].lstrip("@") if t["lane"] else None
        it.lane = lane
        it.assignee = t["assignee"] or (owner_id if lane == "owner" else lane) or it.assignee
        for k in ("tier", "due", "done_when"):
            if t[k]:
                setattr(it, k, t[k])
        if t["owner_part"]:
            it.owner_part = t["owner_part"]
        kind = section_kind(t["section"])
        if t["token_status"]:
            st = t["token_status"]
        elif t["checked"]:
            st = "closed"
        elif kind == "review":
            st = "verified" if t["verified"] else "delivered"
        elif kind == "next":
            st = "planned"
        elif kind == "discovered":
            st = "proposed"
        elif kind == "waiting":
            st = "blocked"
        else:
            st = "assigned"
        if t["parked"]:
            st = "parked"
        elif t["blocked"] and st in ("assigned", "working"):
            st = "blocked"
        it.status, it.status_raw = st, t["token"] or t["section"][:40]
        it.status_source = "TASKS.md"
        if kind == "discovered":
            it.origin = "discovered"
        for f in t["fields"][1:]:
            if f in phase_ids:
                it.phase = f
        for p in t["paths"]:
            rel = p if p.startswith(("reports/", "scratch/", "docs/")) else "reports/team/" + p
            kind = artifact_kind(os.path.basename(rel)) if rel.endswith(".md") else "evidence"
            own = owner_id_of(os.path.basename(rel))
            if kind in ("spec", "fix") and own and own[0].lower() not in (
                    it.id.lower(), (it.parent or "").lower()):
                kind = "evidence"   # ANOTHER item's spec, cited — its header is not this item's
            if not any(a.path == rel for a in it.artifacts):
                it.artifacts.append(Artifact(path=rel, kind=kind,
                                             author=_author_of(rel, None),
                                             exists=os.path.isfile(os.path.join(root, rel))))
        if it.assigned_by.confidence == "unknown":
            lane_hdr = (t["lane"] or "").lower()
            if t["owner_quote"] or "assigned by the owner" in lane_hdr:
                it.assigned_by = Provenance(value="owner", confidence="inferred",
                                            source="TASKS.md · " + it.id,
                                            note=t["owner_quote"] or t["lane"])
            else:
                it.assigned_by = Provenance(value=orch or "orchestrator", confidence="inferred",
                                            source="TASKS.md · " + it.id,
                                            note="on the orchestrator-written board "
                                                 "(ids are orchestrator-allocated, rules §9.32)")

    # a review names its target in the file name; credit it only to an item the board knows (index OR TASKS) —
    # a target with no line of its own would be a status-less ghost
    for tgt, rel, author, date, st_raw, exists in review_links:
        t_it = items.get(tgt[0].lower())
        if t_it is None:
            continue
        t_it.contributions.append(Contribution(who=author or "?", role="review", artifact=rel,
                                               at=date))
        if not any(a.path == rel for a in t_it.artifacts):
            t_it.artifacts.append(Artifact(path=rel, kind="review", author=author,
                                           status_raw=st_raw, date=date, exists=exists))

    # 4b. specs / solution notes the index does not list (it holds only LIVE or CITED reports —
    #     rules §10.40), found by their file name `<id>_spec*.md` / `<id>_fix_<date>.md`
    for f in sorted(glob.glob(os.path.join(team_dir, "*", "*.md")) +
                    glob.glob(os.path.join(team_dir, "*", "done", "*.md"))):
        name = os.path.basename(f)
        pid = owner_id_of(name)
        it = items.get(pid[0].lower()) if pid else None
        if it is None:
            continue
        rel = os.path.relpath(f, root)
        if any(a.path == rel for a in it.artifacts):
            continue
        kind = artifact_kind(name)
        author = _author_of(rel, None)
        date = (DATE_RE.search(name) or [None])[0]
        it.artifacts.append(Artifact(path=rel, kind=kind, author=author, date=date))
        if author:
            it.contributions.append(Contribution(who=author, role="implement" if kind == "fix"
                                                 else "spec", artifact=rel, at=date,
                                                 confidence="recorded" if kind == "fix"
                                                 else "inferred"))

    # 5. spec / fix headers (the RECORDED assigner + summary + comprehension authors)
    for it in items.values():
        for a in sorted(it.artifacts, key=lambda a: (a.kind != "spec", a.kind != "fix")):
            if a.kind not in ("spec", "fix") or not a.exists:
                continue
            text = _read(os.path.join(root, a.path), 60000)
            if not text:
                continue
            s = parse_spec(text)
            if s["summary"] and not it.summary and a.kind == "spec":
                it.summary = s["summary"]
            if s["title"] and it.title == it.id:
                it.title = s["title"]
            if s["assigned_raw"] and it.assigned_by.confidence != "recorded":
                val, origin = classify_assigner(s["assigned_raw"], orch_ids, owner_ids)
                if val:   # a line that names no actor is not a record of one
                    it.assigned_by = Provenance(value=val, confidence="recorded", source=a.path,
                                                note=clean(s["assigned_raw"], 200))
                    if origin != "unknown" and it.origin in ("unknown", "orchestrator", "owner"):
                        it.origin = origin
                    if origin == "self":
                        it.requested_by = val
            if s["requested_by"]:
                it.requested_by = s["requested_by"]
            if s["origin_raw"]:
                o = s["origin_raw"]
                tok = o.strip().strip(".,;:`*").strip().lower()
                if tok in CANON_ORIGINS:   # exactly `origin: <token>` — the kit's own line, wins
                    # (free text that merely STARTS with a canonical word is evidence, not a record)
                    it.origin = tok
                elif REVIEW_WORDS.search(o):
                    it.origin = "review_finding"
                elif DISCOVERED_WORDS.search(o):
                    it.origin = "discovered"
                elif SELF_WORDS.search(o):
                    it.origin = "self"
                elif OWNER_WORDS.search(o) and it.origin == "unknown":
                    it.origin = "owner"
                elif ORCH_WORDS.search(o) and it.origin == "unknown":
                    it.origin = "orchestrator"   # free text — evidence, only fills a gap
                it.events.append(Event(kind="origin", text=o, source=a.path))
            for who, d in s["comprehension"]:
                if not any(c.who == who and c.role == "comprehension" and c.at == d
                           for c in it.contributions):
                    it.contributions.append(Contribution(who=who, role="comprehension",
                                                         artifact=a.path, at=d))
        if it.origin == "unknown" and it.assigned_by.value:
            v = it.assigned_by.value
            it.origin = "owner" if v == "owner" else (
                "orchestrator" if v in ("orchestrator", orch) else it.origin)
        if not it.assignee:
            impl = [c for c in it.contributions if c.role == "implement"]
            if impl:
                it.assignee = impl[-1].who
            else:
                specs = [a for a in it.artifacts if a.kind == "spec" and a.author]
                if specs:
                    it.assignee = specs[0].author
        dates = sorted(a.date for a in it.artifacts if a.date)
        it.created_at = dates[0] if dates else None
        if it.phase is None and it.parent and it.parent.lower() in items:
            it.phase = items[it.parent.lower()].phase

    # 6. lane status lines
    for f in sorted(glob.glob(os.path.join(team_dir, "*", "status")) +
                    glob.glob(os.path.join(team_dir, "*", "durum"))):
        lane = os.path.basename(os.path.dirname(f))
        line = ((_read(f, 4000) or "").strip().splitlines() or [""])[0]
        if not line:
            continue
        st = parse_status_line(line, extra)
        if lane not in people:
            people[lane] = Person(id=lane, kind="human", display_name=lane)
        p = people[lane]
        p.now_item, p.now_state, p.now_at, p.now_text = st["id"], st["state"], st["at"], st["text"]
        if st["id"]:
            pid = parse_id(st["id"])
            if pid and pid[0].lower() in items:
                it = items[pid[0].lower()]
                it.events.append(Event(at=st["at"], by=lane, kind="status", text=st["text"],
                                       source=os.path.relpath(f, root)))
                if it.on_board and st["state"] == "working" and it.status == "assigned":
                    it.status, it.status_source = "working", os.path.relpath(f, root)

    # 7. board requests → proposals (an agent's own ask — never an item until the orchestrator
    #    accepts it; rules §10.42 keeps assignment with the orchestrator)
    keep = int(cfg.get("proposals_per_board") or 10)
    for f in sorted(glob.glob(os.path.join(team_dir, "*", "board.md"))):
        lane = os.path.basename(os.path.dirname(f))
        src = os.path.relpath(f, root)
        fresh = [r for r in parse_requests(_read(f) or "", 500)
                 if r[1] == "recorded" or not mentions_known(r[0], items)]
        for n, (req, conf) in enumerate(fresh[-keep:] if keep > 0 else [], 1):
            d = DATE_RE.search(req)
            items["req-%s-%d" % (lane, n)] = WorkItem(
                id="req-%s-%d" % (lane, n), title=clean(req, 180), status="proposed",
                status_raw="board request", status_source=src, origin="self",
                requested_by=lane, lane=lane, created_at=d.group(1) if d else None,
                assigned_by=Provenance(value=lane, confidence=conf, source=src,
                                       note="the lane's own proposal to the orchestrator"))

    # 8. git: releases + commit events
    releases = []
    out = _git(root, "tag", "--sort=-creatordate", "--format=%(refname:short)\t%(creatordate:short)")
    for line in (out or "").splitlines()[:30]:
        tag, _, date = line.partition("\t")
        if tag:
            releases.append(Release(tag=tag, date=date or None))
    if git_days and items:
        out = _git(root, "log", "--since=%d.days" % git_days, "--date=short",
                   "--format=%ad\t%s", "-n", "3000")
        tok_re = re.compile(r"[A-Za-z][A-Za-z0-9-]*\d[A-Za-z0-9/-]*")
        for line in (out or "").splitlines():
            date, _, subj = line.partition("\t")
            lane_m = re.search(r"\(@([A-Za-z0-9_.-]+)\)", subj)
            seen = set()
            for tok in tok_re.findall(subj):
                pid = parse_id(tok)
                if not pid:
                    continue
                key = pid[0].lower()
                if key in items and key not in seen and len(items[key].events) < 60:
                    seen.add(key)
                    items[key].events.append(Event(at=date, by=lane_m.group(1) if lane_m else None,
                                                   kind="commit", text=clean(subj, 200),
                                                   source="git log"))

    # finish
    for it in items.values():
        it.events.sort(key=lambda e: e.at or "")
        if it.status == "unknown" and it.status_raw:
            warnings.append(Warning_(source=it.status_source or "?",
                                     message="unknown status token %r on %s" % (it.status_raw,
                                                                                it.id)))
    ordered = sorted(items.values(), key=lambda i: (not i.on_board,
                                                    STATUS_ORDER.index(i.status),
                                                    -(int(re.sub(r"\D", "", i.closed_at or "0")
                                                          or 0)),
                                                    i.id.lower()))
    stats = Stats(items=len(ordered), index_lines=idx_total, index_lines_unparsed=idx_unparsed)
    for it in ordered:
        stats.by_status[it.status] = stats.by_status.get(it.status, 0) + 1
        stats.assigner_confidence[it.assigned_by.confidence] = \
            stats.assigner_confidence.get(it.assigned_by.confidence, 0) + 1
    stats.build_seconds = round(time.time() - t0, 3)
    board = Board(project=os.path.basename(root),
                  generated_at=_dt.datetime.now().isoformat(timespec="seconds"),
                  kit_version=(_read(os.path.join(root, "VERSION")) or "").strip() or None,
                  current_focus=focus, current_versions=current_versions, releases=releases,
                  phases=phases, fix_log=[FixLogEntry(**f) for f in fixes],
                  people=sorted(people.values(), key=lambda p: (p.kind != "owner",
                                                                p.kind != "orchestrator", p.id)),
                  items=ordered, warnings=warnings, stats=stats)
    return board

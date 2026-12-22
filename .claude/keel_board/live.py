#!/usr/bin/env python3
"""Live rounds — the owner's hands-on test rounds as DATA, not a box-drawn Markdown recipe.

    python3 .claude/keel_board/live.py new DRAFT.json --author @review   # validate, allocate, write
    python3 .claude/keel_board/live.py status CT-1023-1                  # verdicts + the git add line
    python3 .claude/keel_board/live.py list                              # every round, open first
    python3 .claude/keel_board/live.py schema [--profile]                # JSON schema of a draft
    python3 .claude/keel_board/live.py profile                           # this project's scenario

WHY. A reviewing session wrote each round as Markdown, the owner typed "T1: GEÇTİ — …" back in chat,
and the orchestrator transcribed it: open and finished rounds lived in different places, a verdict
existed only as a transcription, and rules the field learned ("a ✅ string must not also be on the
defect path", "an owner step must be able to FAIL", "never rehearse on the owner's own input") were
checked by eye. Here they are checked by the model, and the owner marks results on the board page.

TWO FILES PER ROUND, ONE WRITER EACH (rules §10.42 by construction):
    reports/live/<YYYY-MM-DD>_<CT-MMDD-n>/round.json      written ONCE by `new` (the author's session)
    reports/live/<YYYY-MM-DD>_<CT-MMDD-n>/verdicts.jsonl  appended ONLY by the board server (owner)
A round is FROZEN once written — a correction or a re-run is a NEW round with `parent`. Lanes and the
orchestrator only read; the orchestrator flips items from the verdicts (no auto-flip) and commits the
verdicts file at sync (`status` prints the exact `git add` line: a commit that names only a folder skips new files).

THE SCENARIO IS THE PROJECT'S. Not every product is a chatbot: what an owner step IS (a message, a
command, a page, a report, a device), the label of its copy boxes and whether rehearsal applies are
designed ONCE per project with the owner and kept as `live_profile` (`live.py schema --profile`);
`new` refuses to write a round until it exists. The engine below is the same everywhere.

Project settings (.claude/keel-board.json; live_profile required for `new`, the rest optional):
    live_profile    {product, step_kinds, context_label, copy_label, rehearsal, …, approved}
    live_authors    ["orchestrator", "@review"]   who may run `new` (empty = anyone)
    live_prewrite   "<command>"   run on the candidate round before writing; FAIL-CLOSED (a held-out
                    leak scan, …): rc != 0 or not runnable -> nothing is written
    live_app_paths  ["src/app"]   the paths whose dirtiness a verdict records with its commit
    live_freshness  "<command>"   CONTRACT: called with a round.json path as its last argument, prints
                    one stale test id per line on stdout, exits 0 (non-zero or unrunnable =
                    nothing stale) — e.g. items re-delivered since the round was written
    reserved_ports  [8035]        ports the board server never binds
Needs pydantic (requirements/tools.txt).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
from typing import Dict, List, Literal, Optional  # noqa: UP035 — runtime-evaluated, 3.8-safe

from pydantic import (BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator,
                      model_validator)

LIVE_DIR = os.path.join("reports", "live")
ROUND_ID = re.compile(r"^CT-(\d{4})-(\d+)$")
DIR_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})_(CT-\d{4}-\d+)$")
QUOTED = re.compile(r'«([^»]+)»|“([^”]+)”|"([^"]+)"')
BAD_TYPE_CHARS = set("«»│`\n\r")
VERDICTS = ("pass", "fail", "void", "skip")
MAX_TEXT = 4000


def norm(s: str) -> str:
    """Case-, width- and whitespace-folded text with invisible format characters (zero-width
    space, soft hyphen, bidi marks) removed: the ✅-vs-defect check must not miss trivial variants."""
    s = unicodedata.normalize("NFKC", s or "").casefold()
    s = "".join(c for c in s if unicodedata.category(c) != "Cf")
    return re.sub(r"\s+", " ", s).strip()


def _contains(hay: str, needle: str) -> bool:
    """`needle` as a whole token run inside `hay` — «OK» is not inside "broken"."""
    pre = r"(?<![^\W_])" if re.match(r"[^\W_]", needle) else ""
    post = r"(?![^\W_])" if re.search(r"[^\W_]$", needle) else ""
    return bool(re.search(pre + re.escape(needle) + post, hay))


def _lenient(info: Optional[ValidationInfo]) -> bool:
    """Reading a round that is ALREADY written: authoring rules tightened later must not make a
    frozen round unreadable — only the structure is checked then (`new` checks everything)."""
    return bool(info is not None and info.context and info.context.get("lenient"))


READ = {"lenient": True}


def _filled(v: str, what: str) -> str:
    if not norm(v):
        raise ValueError("%s is blank" % what)
    return v


def _clean_line(v: Optional[str], what: str) -> Optional[str]:
    """One copyable line: no decoration the page would copy, no control/format/line-separator
    character (tab, NUL, U+2028, bidi override, zero-width) that the owner cannot see."""
    if v is None:
        return v
    bad = sorted({c for c in v if c in BAD_TYPE_CHARS or unicodedata.category(c)[0] == "C"
                  or unicodedata.category(c) in ("Zl", "Zp")})
    if bad:
        raise ValueError("%s must be one clean line — remove %s" % (what, " ".join(map(ascii, bad))))
    v = v.strip()
    if not v:
        raise ValueError("%s is empty" % what)
    return v


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _profile(info: Optional[ValidationInfo]) -> Optional["LiveProfile"]:
    p = info.context.get("profile") if (info is not None and info.context) else None
    return p if isinstance(p, LiveProfile) else None


def _outcomes(where: str, pass_when: Optional[str], fail_when: Optional[str],
              void_when: Optional[str]) -> None:
    """The owner-step rules, for a test AND for a step that carries its own outcome:
    it must be able to FAIL, and a ✅ literal may not also sit on the fail/void path."""
    if len(re.findall(r"\w", norm(fail_when or ""))) < 2:
        raise ValueError("%s: fail_when names nothing to see — an owner step must be able to FAIL"
                         % where)
    if len(re.findall(r"\w", norm(pass_when or ""))) < 2:
        raise ValueError("%s: pass_when names nothing to see" % where)
    if norm(pass_when) == norm(fail_when):
        raise ValueError("%s: pass_when and fail_when say the same thing" % where)
    others = norm(fail_when) + " | " + norm(void_when or "")
    for lit in ("".join(g) for g in QUOTED.findall(pass_when or "")):
        if norm(lit) and _contains(others, norm(lit)):
            raise ValueError("%s: the ✅ string «%s» also appears on the fail/void path — the owner "
                             "cannot tell them apart" % (where, lit))


def _refkey(r: "InputRef") -> tuple:
    """Two refs are the same input when the SOURCE and the id match — whitespace never matters,
    and the same id in two different sets is two different inputs."""
    path = re.sub(r"\s+", "", norm(r.path)).replace("\\", "/")
    if path:
        path = posixpath.normpath(path)          # ./a, a//b, a/../a/b and a\b are one file
        path = "" if path == "." else path
    return (path, re.sub(r"\s+", "", norm(r.id)))


class InputRef(_M):
    """An input named by REFERENCE — its text stays where it lives (a held-out set, a fixture), so a
    tracked round file never burns it."""
    id: str = Field(..., description="the input's id in its source, e.g. 'rv3:D1c'")
    path: str = Field("", description="where the text lives (read by the owner, never copied here)")

    @field_validator("id", "path")
    @classmethod
    def _line(cls, v, info: ValidationInfo):
        if _lenient(info) or (info.field_name == "path" and not v):
            return v
        return _clean_line(v, info.field_name)


class StepKind(_M):
    name: str = Field(..., description="a word the rounds use, e.g. 'message', 'command', 'page'")
    means: str = Field(..., description="what the owner does for it in THIS product")

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return _clean_line(v, "step kind name")

    @field_validator("means")
    @classmethod
    def _means(cls, v):
        return _filled(v, "step kind means")


class LiveProfile(_M):
    """THIS project's live-round scenario — designed once with the owner (/keel-live-round step 0)
    and kept in `.claude/keel-board.json` as `live_profile`. The kit's engine is generic; what an
    owner step IS (a chat message, a CLI command, a page, a report, a device) is the project's."""
    product: str = Field(..., description="one line: the product, and what the owner does live")
    step_kinds: List[StepKind] = Field(..., min_length=1)
    context_label: Optional[str] = Field(None, description="label of a test's copyable context "
                                         "(e.g. 'chat name', 'session'); null = tests carry none")
    copy_label: str = Field("type", description="label of a step's copy box: type / run / open")
    rehearsal: Literal["text", "ref", "not_applicable"] = Field(
        ..., description="text: two rehearsal inputs as text · ref: by reference (held-out sets; "
        "`new` then REQUIRES a live_prewrite leak scan — only a scan that reads the set can keep "
        "its text out of every field) · not_applicable: nothing learns or varies by input")
    rehearsal_reason: str = Field("", description="required when rehearsal is not_applicable")
    preconditions: List[str] = Field(default_factory=list, description="added to every round")
    approved: str = Field(..., description="'<owner> <YYYY-MM-DD>' — the owner approved this scenario")

    @field_validator("copy_label", "context_label")
    @classmethod
    def _label(cls, v, info: ValidationInfo):
        return None if v is None else _clean_line(v, info.field_name)

    @field_validator("preconditions")
    @classmethod
    def _pre(cls, v):
        return [_clean_line(x, "a profile precondition") for x in v]

    @model_validator(mode="after")
    def _ok(self):
        for name in ("product", "approved"):
            _filled(getattr(self, name), name)
        m = re.match(r"(\S.*?)\s+(\d{4}-\d{2}-\d{2})(?:\s|$)", self.approved.strip())
        try:
            if not m:
                raise ValueError
            _dt.date.fromisoformat(m.group(2))
        except ValueError:
            raise ValueError("approved must be '<owner> <YYYY-MM-DD>' (a real date) — who approved "
                             "this scenario, when") from None
        names = [norm(k.name) for k in self.step_kinds]
        if not all(names) or len(set(names)) != len(names):
            raise ValueError("step_kinds need distinct, non-blank names")
        if self.rehearsal == "not_applicable" and not norm(self.rehearsal_reason):
            raise ValueError("rehearsal not_applicable needs rehearsal_reason — why nothing here "
                             "learns from or varies with the input")
        return self


class Step(_M):
    do: str = Field(..., description="what the owner does, in plain words")
    type_text: Optional[str] = Field(None, description="the exact text the owner types/runs/opens: "
                                     "one line, no «» │ or backticks — the page copies it verbatim")
    input_ref: Optional[InputRef] = Field(None, description="the owner's input by reference, when "
                                          "its text may not be in the repo")
    owner_fills: Optional[str] = Field(None, description="what the OWNER supplies here that the "
                                       "file may not hold (a real account, a secret) — shown as a slot")
    kind: Optional[str] = Field(None, description="one of the profile's step_kinds names")
    look: str = Field("", description="where to look")
    pass_when: Optional[str] = Field(None, description="optional ✅ for THIS step (multi-turn tests)")
    fail_when: Optional[str] = Field(None, description="❌ for this step — required with pass_when")
    void_when: Optional[str] = None

    @field_validator("type_text", "owner_fills")
    @classmethod
    def _one_clean_line(cls, v, info: ValidationInfo):
        return v if _lenient(info) else _clean_line(v, info.field_name)

    @field_validator("do")
    @classmethod
    def _do(cls, v, info: ValidationInfo):
        return v if _lenient(info) else _filled(v, "do")

    @model_validator(mode="after")
    def _step_outcome(self, info: ValidationInfo):
        if _lenient(info):
            return self
        if self.pass_when or self.fail_when or self.void_when:
            _outcomes("step %r" % self.do[:40], self.pass_when, self.fail_when, self.void_when)
        return self


class Rehearsal(_M):
    inputs: List[str] = Field(default_factory=list, description="TWO different inputs of the same "
                              "shape as TEXT, never the owner's own — caches learn from rehearsals")
    input_refs: List[InputRef] = Field(default_factory=list, description="the same two, by REFERENCE")
    outcome: Literal["produced", "not_produced", "not_applicable"]
    reason: str = Field("", description="required for not_applicable")
    at: Optional[str] = None

    @model_validator(mode="after")
    def _shape(self, info: ValidationInfo):
        if _lenient(info):
            return self
        if self.outcome == "not_applicable":
            if self.inputs or self.input_refs or not norm(self.reason):
                raise ValueError("rehearsal not_applicable takes no inputs and needs a reason")
            return self
        if bool(self.inputs) == bool(self.input_refs):
            raise ValueError("rehearsal needs exactly two DIFFERENT inputs — as text (inputs) OR by "
                             "reference (input_refs), not both")
        keys = [norm(x) for x in self.inputs] or [_refkey(r) for r in self.input_refs]
        if len(keys) != 2 or len(set(keys)) != 2 or not all(keys):
            raise ValueError("rehearsal needs exactly two DIFFERENT non-empty inputs")
        return self


class LiveTest(_M):
    id: str = Field(..., description="'T1' in a draft; '<round id>-T1' once written")
    title: str
    context: Optional[str] = Field(None, description="the copyable context the profile labels "
                                   "(context_label) — e.g. the name of the chat/session to open")
    continues: Optional[str] = Field(None, description="the id of an EARLIER test in this round "
                                     "whose context this one continues (same chat/session, after it)")
    why: str = Field(..., description="the item and what was wrong — why this is being tested")
    item_refs: List[str] = Field(default_factory=list)
    steps: List[Step] = Field(..., min_length=1)
    pass_when: str = Field(..., description="✅ what the owner SEES when it works (quote literals «…»)")
    fail_when: str = Field(..., description="❌ what the owner SEES when it is broken — required")
    void_when: Optional[str] = Field(None, description="⚪ when the result does not count, and why")
    rehearsal: Optional[Rehearsal] = Field(None, description="required unless the profile says "
                                           "not_applicable")

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data):
        # rounds written before the profile carried a chat-specific `chat_name`
        if isinstance(data, dict) and "chat_name" in data:
            data = dict(data)
            cn = data.pop("chat_name")
            if cn and not data.get("context"):
                data["context"] = cn
        return data

    @field_validator("context")
    @classmethod
    def _ctx_line(cls, v, info: ValidationInfo):
        if _lenient(info):
            return v
        return _clean_line(v, "context") if v else None

    @field_validator("title", "why")
    @classmethod
    def _texts(cls, v, info: ValidationInfo):
        return v if _lenient(info) else _filled(v, info.field_name)

    @field_validator("item_refs")
    @classmethod
    def _refs(cls, v, info: ValidationInfo):
        return v if _lenient(info) else [_filled(x, "item_refs entry").strip() for x in v]

    @model_validator(mode="after")
    def _checks(self, info: ValidationInfo):
        if _lenient(info):
            return self
        _outcomes(self.id, self.pass_when, self.fail_when, self.void_when)
        # A step's outcomes and the test's are checked each in its OWN scope: they belong to
        # different turns, and a string that means PASS after turn 1 may rightly mean FAIL after
        # turn 2 ("1 item" → then "2 items").
        prof = _profile(info)
        if prof is not None:
            kinds = {norm(k.name) for k in prof.step_kinds}
            for st in self.steps:
                if st.kind and norm(st.kind) not in kinds:
                    raise ValueError("%s: step kind %r is not in this project's live_profile "
                                     "step_kinds (%s)" % (self.id, st.kind,
                                                          ", ".join(k.name for k in prof.step_kinds)))
        if prof is not None and self.context and not prof.context_label:
            raise ValueError("%s: this project's live_profile has no context_label — drop `context` "
                             "or add the label to the profile (with the owner)" % self.id)
        mode = prof.rehearsal if prof is not None else None
        r = self.rehearsal
        if r is None:
            if mode != "not_applicable":
                raise ValueError("%s: rehearsal is required — rehearse on two inputs first (or the "
                                 "profile must say not_applicable)" % self.id)
            return self
        if mode == "text" and r.outcome != "not_applicable" and r.input_refs:
            raise ValueError("%s: this profile rehearses with TEXT inputs" % self.id)
        if mode == "ref" and r.inputs:
            raise ValueError("%s: this profile rehearses by REFERENCE (input_refs) — input text "
                             "must not land in a tracked round file" % self.id)
        if mode in ("text", "ref") and r.outcome == "not_applicable":
            raise ValueError("%s: this profile requires a rehearsal — not_applicable is the "
                             "profile's call, not a test's" % self.id)
        typed = {norm(s.type_text) for s in self.steps if s.type_text}
        for x in r.inputs:
            if norm(x) in typed:
                raise ValueError("%s: a rehearsal input equals the owner's type_text — rehearse on "
                                 "two OTHER inputs of the same shape" % self.id)
        owner_refs = [_refkey(s.input_ref) for s in self.steps if s.input_ref]
        for ref in r.input_refs:
            rp, rid = _refkey(ref)
            # same id + same source; a ref without a path could be from either set: treat as same
            if any(oid == rid and (op == rp or not op or not rp) for op, oid in owner_refs):
                raise ValueError("%s: a rehearsal input_ref is the owner's own input — rehearse on "
                                 "two OTHER inputs" % self.id)
        return self


class LiveRound(_M):
    schema_version: Literal[1] = 1
    id: str = Field("", description="CT-MMDD-n — allocated by `new`; leave empty in a draft")
    date: str = Field("", description="YYYY-MM-DD — `new` fills today when empty")
    title: str
    what: str = Field(..., description="what this round tests — one paragraph")
    author: str = ""
    serving_commit: str = Field("", description="the commit the server under test runs")
    est_minutes: int = Field(..., ge=1, le=600)
    preconditions: List[str] = Field(default_factory=list)
    parent: Optional[str] = Field(None, description="the round this one re-runs or corrects")
    labels: Dict[str, Optional[str]] = Field(default_factory=dict, description="the profile's labels "
                                             "when written (context_label, copy_label) — frozen with "
                                             "the round, so a later profile edit never relabels it")
    tests: List[LiveTest] = Field(..., min_length=1)

    @field_validator("title", "what")
    @classmethod
    def _texts(cls, v, info: ValidationInfo):
        return v if _lenient(info) else _filled(v, info.field_name)

    @field_validator("preconditions")
    @classmethod
    def _pre(cls, v, info: ValidationInfo):
        return v if _lenient(info) else [_filled(x, "a precondition") for x in v]

    @model_validator(mode="after")
    def _ids(self):
        seen = set()
        for t in self.tests:
            if t.id in seen:
                raise ValueError("duplicate test id %s" % t.id)
            if t.continues and t.continues not in seen:
                raise ValueError("%s continues %r — not an earlier test of this round" % (t.id,
                                                                                       t.continues))
            seen.add(t.id)
            if self.id and not t.id.startswith(self.id + "-T"):
                raise ValueError("test id %s does not start with %s-T" % (t.id, self.id))
        if self.parent and not ROUND_ID.match(self.parent):
            raise ValueError("parent %r is not a round id (CT-MMDD-n)" % self.parent)
        return self


class Verdict(_M):
    round: str
    test: str = Field(..., description="a test id, or 'pre:<n>' for a precondition checkbox")
    verdict: Literal["pass", "fail", "void", "skip", "checked", "unchecked"]
    observed: str = Field("", max_length=MAX_TEXT, description="what the owner saw on screen")
    comment: str = Field("", max_length=MAX_TEXT)
    reason: str = Field("", max_length=40, description="skip: one word")
    at: str = ""
    by: str = ""
    serving_commit: str = ""
    serving_dirty: Optional[bool] = None

    @model_validator(mode="after")
    def _required(self):
        pre = self.test.startswith("pre:")
        if pre != (self.verdict in ("checked", "unchecked")):
            raise ValueError("a precondition takes checked/unchecked, a test pass/fail/void/skip")
        if self.verdict in ("fail", "void") and not norm(self.observed):
            raise ValueError("fail / void need what you saw on screen (observed)")
        if self.verdict == "skip" and not re.fullmatch(r"\S{1,40}", self.reason.strip()):
            raise ValueError("skip needs a one-word reason")
        return self


# ---------------------------------------------------------------------------------------------
# config, git, store

def load_cfg(root: str) -> dict:
    try:
        with open(os.path.join(root, ".claude", "keel-board.json"), encoding="utf-8") as fh:
            c = json.load(fh)
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def _git(root, *args):
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=20,
                           env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def app_changed(root: str, cfg: dict, a: str, b: str, cache: Optional[dict] = None):
    """Did the APP change between commits a and b? False when they are the same commit or the
    live_app_paths are identical in both; True when they differ; None when it cannot be told (no
    app paths configured, an unknown commit). A round committed after it was written moves HEAD
    without touching the app — comparing commits alone would make the red banner fire on every
    round and teach the owner to ignore it."""
    if not a or not b:
        return None
    if a.startswith(b[:7]) or b.startswith(a[:7]):
        return False
    paths = [p for p in (cfg.get("live_app_paths") or []) if isinstance(p, str) and p]
    if not paths:
        return None
    key = (a, b)
    if cache is not None and key in cache:
        return cache[key]
    try:
        rc = subprocess.run(["git", "-C", root, "diff", "--quiet", a, b, "--", *paths],
                            capture_output=True, timeout=20,
                            env=dict(os.environ, GIT_OPTIONAL_LOCKS="0")).returncode
        out = {0: False, 1: True}.get(rc)
    except (OSError, subprocess.SubprocessError):
        out = None
    if cache is not None:
        cache[key] = out
    return out


def serving_state(root: str, cfg: dict):
    """(short HEAD, dirty?) — dirty only over the configured app paths (a team tree is never
    clean, so the whole-tree flag would always say yes); None when no paths are configured."""
    head = _git(root, "rev-parse", "--short=12", "HEAD")
    paths = [p for p in (cfg.get("live_app_paths") or []) if isinstance(p, str) and p]
    dirty = bool(_git(root, "status", "--porcelain", "--", *paths)) if paths else None
    return head, dirty


def owner_tag(root: str) -> str:
    try:
        with open(os.path.join(root, ".claude", "project-owner"), encoding="utf-8") as fh:
            v = fh.read().split()
            if v:
                return v[0]
    except OSError:
        pass
    return _git(root, "config", "user.name") or "owner"


class NoProfile(ValueError):
    """The project has not designed its live-round scenario yet."""


def load_profile(root: str, cfg: Optional[dict] = None) -> LiveProfile:
    cfg = load_cfg(root) if cfg is None else cfg
    raw = cfg.get("live_profile")
    if not raw:
        raise NoProfile("no live_profile in .claude/keel-board.json — design THIS project's live-round "
                        "scenario with the owner first (/keel-live-round step 0; "
                        "`live.py schema --profile`)")
    try:
        return LiveProfile.model_validate(raw)
    except ValidationError as exc:
        raise NoProfile("live_profile in .claude/keel-board.json is invalid: %s"
                        % "; ".join(e.get("msg", "") for e in exc.errors())) from None


def live_root(root: str) -> str:
    return os.path.join(root, LIVE_DIR)


def round_dirs(root: str) -> List[str]:
    lr = live_root(root)
    if not os.path.isdir(lr):
        return []
    return sorted(d for d in os.listdir(lr) if DIR_NAME.match(d)
                  and os.path.isfile(os.path.join(lr, d, "round.json")))


def find_dir(root: str, round_id: str) -> Optional[str]:
    hits = [d for d in round_dirs(root) if DIR_NAME.match(d).group(2) == round_id]
    if len(hits) > 1:   # ids are unique by allocation; two hits = a hand-made copy — never guess
        raise LookupError("round id %s is ambiguous: %s" % (round_id, ", ".join(hits)))
    return os.path.join(live_root(root), hits[0]) if hits else None


def read_verdicts(path: str) -> List[dict]:
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for ln in fh:
                try:
                    out.append(Verdict.model_validate_json(ln).model_dump())
                except (ValidationError, ValueError):
                    continue
    except OSError:
        pass
    return out


def _allocate(root: str, date: str) -> (str, str):
    """`CT-MMDD-n` carries no year, so n counts over EVERY round with that MMDD (any year): an id
    names one round forever — a verdict can never land in last year's round. Scan + mkdir run
    under one lock file, so two authors (or a back-dated draft) never share an id."""
    mmdd = date[5:7] + date[8:10]
    lr = live_root(root)
    os.makedirs(lr, exist_ok=True)
    lock = None
    try:
        try:   # lock the folder itself (no lock file to commit); POSIX only — Windows cannot open a
            import fcntl          # directory, and keeps the per-name mkdir guard alone
            lock = os.open(lr, os.O_RDONLY)
            fcntl.flock(lock, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        taken = []
        for name in os.listdir(lr):
            m = DIR_NAME.match(name)
            if m:
                rm = ROUND_ID.match(m.group(2))
                if rm.group(1) == mmdd:
                    taken.append(int(rm.group(2)))
        n = max(taken, default=0) + 1
        for _ in range(100):
            rid = "CT-%s-%d" % (mmdd, n)
            d = os.path.join(lr, "%s_%s" % (date, rid))
            try:
                os.mkdir(d)
                return rid, d
            except FileExistsError:
                n += 1
    finally:
        if lock is not None:
            os.close(lock)                   # closing the fd releases the flock
    raise RuntimeError("could not allocate a round id")


def _prewrite(root: str, cfg: dict, payload: str) -> Optional[str]:
    """None = go ahead; otherwise the reason NOTHING may be written (fail-closed)."""
    cmd = cfg.get("live_prewrite")
    if not cmd:
        return None
    fd, tmp = tempfile.mkstemp(prefix="keel-live-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        args = (shlex.split(cmd) if isinstance(cmd, str) else list(cmd)) + [tmp]
        r = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            return "live_prewrite refused (rc %d): %s" % (r.returncode,
                                                         (r.stdout + r.stderr).strip()[-600:])
        return None
    except Exception as exc:  # noqa: BLE001 — any failure to run is a refusal
        return "live_prewrite could not run (%s) — nothing written" % exc
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def new_round(root: str, draft: dict, author: str, today: Optional[str] = None) -> str:
    cfg = load_cfg(root)
    allowed = [a.lstrip("@") for a in (cfg.get("live_authors") or [])]
    if allowed and author.lstrip("@") not in allowed:
        raise PermissionError("%s may not author live rounds here (live_authors: %s)"
                              % (author, ", ".join(cfg["live_authors"])))
    if draft.get("id"):
        raise ValueError("leave `id` empty — `new` allocates it")
    prof = load_profile(root, cfg)
    if prof.rehearsal == "ref" and not cfg.get("live_prewrite"):
        # the model cannot know which text is held-out; only a scan that reads the set can. In
        # `ref` mode the scan is what keeps the set's text out of every field of a tracked round.
        raise PermissionError("live_profile rehearses by reference (held-out inputs), so a "
                              "live_prewrite leak scan is required — nothing written")
    ctx = {"profile": prof}
    pre = list(draft.get("preconditions") or [])
    have = {norm(x) for x in pre if isinstance(x, str)}
    pre = [x for x in prof.preconditions if norm(x) not in have] + pre   # the profile's come first
    draft = dict(draft, preconditions=pre,
                 labels={"context_label": prof.context_label, "copy_label": prof.copy_label})
    draft = dict(draft, author=author, date=draft.get("date") or today
                 or _dt.date.today().isoformat())
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", draft["date"]):
            raise ValueError
        _dt.date.fromisoformat(draft["date"])
    except (ValueError, TypeError):
        raise ValueError("date must be a real YYYY-MM-DD date, got %r" % draft["date"]) from None
    draft["serving_commit"] = draft.get("serving_commit") or serving_state(root, cfg)[0]
    LiveRound.model_validate(draft, context=ctx).model_dump_json()   # validate AND serialise BEFORE
                                                              # anything exists (a lone surrogate
                                                              # passes the model, not the dump)
    if draft.get("parent") and not find_dir(root, draft["parent"]):
        raise ValueError("parent %s does not exist" % draft["parent"])
    # the scan sees the VALIDATED round (the same strings the file will hold), not the raw draft
    refusal = _prewrite(root, cfg, LiveRound.model_validate(draft, context=ctx).model_dump_json())
    if refusal:
        raise PermissionError(refusal)
    rid, d = _allocate(root, draft["date"])
    final, tmp = os.path.join(d, "round.json"), os.path.join(d, ".round.json.tmp")
    try:
        draft["id"] = rid
        pref = lambda x: x if (x is None or str(x).startswith(rid)) else "%s-%s" % (rid, x)  # noqa: E731
        draft["tests"] = [dict(t, id=pref(t["id"]),
                               **({"continues": pref(t["continues"])} if t.get("continues") else {}))
                          for t in draft["tests"]]
        body = LiveRound.model_validate(draft, context=ctx).model_dump_json(indent=1) + "\n"
        with open(tmp, "x", encoding="utf-8") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, final)      # appears whole or not at all, and never over an existing file
        except FileExistsError:
            raise
        except OSError:              # no hard links (exFAT, some network mounts): exclusive create
            with open(final, "x", encoding="utf-8") as fh:
                fh.write(body)
        os.remove(tmp)
    except BaseException:
        for f in (tmp, final):
            try:
                os.remove(f)
            except OSError:
                pass
        try:
            os.rmdir(d)
        except OSError:
            pass
        raise
    return final


class StaleTest(Exception):
    """A verdict for a test that is STALE (HTTP 409) — the page greys out the very same set."""


def _load_rounds(root: str):
    """[(dirname, LiveRound)] for every READABLE round + [errors] — one reader for page and server,
    so an unreadable folder is a child for neither."""
    good, errors = [], []
    for name in round_dirs(root):
        try:
            with open(os.path.join(live_root(root), name, "round.json"), encoding="utf-8") as fh:
                good.append((name, LiveRound.model_validate_json(fh.read(), context=READ)))
        except (ValidationError, ValueError, OSError) as exc:
            errors.append({"dir": name, "error": str(exc)[:400]})
    return good, errors


def _latest(verdicts: List[dict]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for v in verdicts:
        out[v["test"]] = v
    return out


def stale_ids(root: str, cfg: dict, round_json: str, rnd: "LiveRound", latest: Dict[str, dict],
              children: List[str]) -> List[str]:
    """THE stale rule, used by the page snapshot AND the write path. An unmarked test is stale when
    a child round re-runs this round, or the project's freshness command lists it. A marked test is
    never stale (its mark may still be corrected)."""
    unmarked = [t.id for t in rnd.tests if latest.get(t.id, {}).get("verdict") not in VERDICTS]
    if not unmarked:
        return []
    if children:
        return unmarked
    # the freshness command is a subprocess: run it only where an unmarked test could go stale
    fresh = set(_freshness(root, cfg, round_json))
    return [t for t in unmarked if t in fresh]


def append_verdict(root: str, v: Verdict) -> dict:
    """The ONE write path (the board server): append-only, locked, to an existing round."""
    d = find_dir(root, v.round)
    if not d:
        raise LookupError("no round %s" % v.round)
    with open(os.path.join(d, "round.json"), encoding="utf-8") as fh:
        rnd = LiveRound.model_validate_json(fh.read(), context=READ)
    ids = {t.id for t in rnd.tests} | {"pre:%d" % i for i in range(len(rnd.preconditions))}
    if v.test not in ids:
        raise LookupError("no test %s in %s" % (v.test, v.round))
    cfg = load_cfg(root)
    latest = _latest(read_verdicts(os.path.join(d, "verdicts.jsonl")))
    if not v.test.startswith("pre:") and latest.get(v.test, {}).get("verdict") not in VERDICTS:
        good, _ = _load_rounds(root)
        children = [r.id for _, r in good if r.parent == v.round]
        if v.test in stale_ids(root, cfg, os.path.join(d, "round.json"), rnd, latest, children):
            # the page greys it out; the server refuses it too (an old tab, a script)
            raise StaleTest("%s is stale — re-run in a newer round or re-delivered; mark the "
                            "current round" % v.test)
    head, dirty = serving_state(root, cfg)
    rec = v.model_copy(update={"at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                               "by": owner_tag(root), "serving_commit": head,
                               "serving_dirty": dirty}).model_dump()
    # U+0085/2028/2029 are line breaks to str.splitlines() (not to this module's reader): escape
    # them so any line-based tool sees one record per line
    line = (json.dumps(rec, ensure_ascii=False).replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029").replace("\x85", "\\u0085") + "\n")
    with open(os.path.join(d, "verdicts.jsonl"), "a", encoding="utf-8") as fh:
        try:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        fh.write(line)
        fh.flush()
    return rec


def _freshness(root: str, cfg: dict, round_json: str) -> List[str]:
    cmd = cfg.get("live_freshness")
    if not cmd:
        return []
    try:
        args = (shlex.split(cmd) if isinstance(cmd, str) else list(cmd)) + [round_json]
        r = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=60)
        return [x.strip() for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []
    except Exception:  # noqa: BLE001 — display-only: a broken command marks nothing stale
        return []


def snapshot(root: str) -> dict:
    """Everything the page shows: rounds, their verdicts, derived state, and errors."""
    cfg = load_cfg(root)
    head, dirty = serving_state(root, cfg)
    good, errors = _load_rounds(root)
    rounds = []
    for name, rnd in good:
        rounds.append({"round": rnd.model_dump(), "_model": rnd,
                       "dir": os.path.join(LIVE_DIR, name).replace(os.sep, "/"),
                       "verdicts": read_verdicts(os.path.join(live_root(root), name,
                                                              "verdicts.jsonl"))})
    by_id = {r["round"]["id"]: r for r in rounds}
    diffs: dict = {}
    seen: Dict[str, List[str]] = {}
    for r in rounds:
        seen.setdefault(r["round"]["id"], []).append(r["dir"])
    for rid, dirs in seen.items():
        if len(dirs) > 1:   # a hand-made copy: the page cannot tell them apart — say so
            errors.append({"dir": ", ".join(dirs), "error": "round id %s is ambiguous — marks on "
                           "it are refused until one folder is removed" % rid})
    for r in rounds:
        rnd = r["round"]
        latest = _latest(r["verdicts"])
        r["latest"] = latest
        children = [o["round"]["id"] for o in rounds if o["round"].get("parent") == rnd["id"]]
        r["superseded_by"] = children
        # STALE = re-run by a child round, or re-delivered per the project's freshness command.
        # A newer round on the same item is NOT enough: two rounds may test different sides.
        stale = stale_ids(root, cfg, os.path.join(root, r["dir"], "round.json"), r.pop("_model"),
                          latest, children)
        r["stale"] = stale
        counts = {k: 0 for k in VERDICTS + ("open", "stale")}
        for t in rnd["tests"]:
            v = latest.get(t["id"], {}).get("verdict")
            counts[v if v in VERDICTS else ("stale" if t["id"] in stale else "open")] += 1
        r["counts"] = counts
        r["state"] = ("open" if counts["open"] else
                      "stale" if counts["stale"] == len(rnd["tests"]) else "done")
        r["parent_known"] = bool(rnd.get("parent") in by_id) if rnd.get("parent") else None
        # the app — not the commit — decides the red banner (and a mark's "served other code")
        r["app_changed"] = app_changed(root, cfg, rnd.get("serving_commit", ""), head or "", diffs)
        for v in r["verdicts"]:
            v["app_changed"] = app_changed(root, cfg, rnd.get("serving_commit", ""),
                                           v.get("serving_commit", ""), diffs)
    def order(r):
        m = ROUND_ID.match(r["round"]["id"])
        return (r["round"]["date"], int(m.group(2)) if m else 0)
    opened = sorted((r for r in rounds if r["state"] == "open"), key=order, reverse=True)
    done = sorted((r for r in rounds if r["state"] != "open"), key=order, reverse=True)
    prof, prof_err = None, ""
    try:
        prof = load_profile(root, cfg).model_dump()
    except NoProfile as exc:
        prof_err = str(exc)
    prof_state = "ok" if prof else ("invalid" if cfg.get("live_profile") else "missing")
    return {"now_commit": head, "now_dirty": dirty, "profile": prof, "profile_error": prof_err,
            "profile_state": prof_state,
            "rounds": opened + done, "errors": errors}


def git_add_line(root: str, d: str) -> Optional[str]:
    rel = os.path.relpath(os.path.join(d, "verdicts.jsonl"), root)
    if not os.path.exists(os.path.join(root, rel)):
        return None
    st = _git(root, "status", "--porcelain", "--", rel)
    return ("git add %s" % shlex.quote(rel)) if st else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("draft")
    n.add_argument("--author", required=True)
    s = sub.add_parser("status")
    s.add_argument("round")
    sub.add_parser("list")
    sc = sub.add_parser("schema")
    sc.add_argument("--profile", action="store_true", help="the live_profile schema instead")
    sub.add_parser("profile", help="validate and show this project's live_profile")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.root)
    if a.cmd == "schema":
        model = LiveProfile if a.profile else LiveRound
        print(json.dumps(model.model_json_schema(), indent=1, ensure_ascii=False))
        return 0
    if a.cmd == "profile":
        try:
            prof = load_profile(root)
        except NoProfile as exc:
            print("[keel] %s" % exc, file=sys.stderr)
            return 1
        print("product:   %s\napproved:  %s\nrehearsal: %s%s\ncontext:   %s · copy box: %s" % (
            prof.product, prof.approved, prof.rehearsal,
            (" — " + prof.rehearsal_reason) if prof.rehearsal_reason else "",
            prof.context_label or "(none)", prof.copy_label))
        for k in prof.step_kinds:
            print("  step %-10s %s" % (k.name, k.means))
        for x in prof.preconditions:
            print("  every round: %s" % x)
        return 0
    if a.cmd == "new":
        try:
            with open(a.draft, encoding="utf-8") as fh:
                draft = json.load(fh)
            path = new_round(root, draft, a.author)
        except (ValidationError, ValueError, PermissionError, OSError, LookupError) as exc:
            print("[keel] round NOT written — %s" % exc, file=sys.stderr)
            return 1
        print("[keel] live round → %s" % os.path.relpath(path, root))
        return 0
    snap = snapshot(root)
    if a.cmd == "list":
        for r in snap["rounds"]:
            c = r["counts"]
            print("%-12s %s  %-5s  ✅%d ❌%d ⚪%d skip%d open%d stale%d  %s" % (
                r["round"]["id"], r["round"]["date"], r["state"], c["pass"], c["fail"], c["void"],
                c["skip"], c["open"], c["stale"], r["round"]["title"][:60]))
        for e in snap["errors"]:
            print("[keel] unreadable round %s: %s" % (e["dir"], e["error"]), file=sys.stderr)
        if snap["profile_error"]:
            print("[keel] %s" % snap["profile_error"], file=sys.stderr)
        return 0
    hits = [x for x in snap["rounds"] if x["round"]["id"] == a.round]
    if len(hits) > 1:
        print("[keel] round id %s is ambiguous: %s" % (a.round, ", ".join(x["dir"] for x in hits)),
              file=sys.stderr)
        return 1
    r = hits[0] if hits else None
    if not r:
        print("[keel] no round %s" % a.round, file=sys.stderr)
        return 1
    print("%s · %s · serving %s · %s" % (r["round"]["id"], r["round"]["title"],
                                         r["round"]["serving_commit"] or "?", r["state"]))
    for t in r["round"]["tests"]:
        v = r["latest"].get(t["id"])
        mark = v["verdict"].upper() if v else ("STALE" if t["id"] in r["stale"] else "open")
        extra = ""
        if v:
            extra = " — %s" % (v.get("observed") or v.get("reason") or "")
            if v.get("app_changed") or (v.get("app_changed") is None and v.get("serving_commit")
                                        and r["round"]["serving_commit"] and not
                                        v["serving_commit"].startswith(r["round"]["serving_commit"][:7])):
                extra += "  [app %s: served %s, round says %s]" % (
                    "changed" if v.get("app_changed") else "may differ", v["serving_commit"],
                    r["round"]["serving_commit"])
            if v.get("serving_dirty"):
                extra += "  [app paths had uncommitted changes]"
            if v.get("comment"):
                extra += "  // %s" % v["comment"]
        print("  %-16s %-6s %s%s" % (t["id"], mark, t["title"][:50], extra[:300]))
    line = git_add_line(root, os.path.join(root, r["dir"]))
    if line:
        print("[keel] verdicts not committed yet — the orchestrator commits them at sync:\n       %s" % line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

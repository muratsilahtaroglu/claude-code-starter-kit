#!/usr/bin/env python3
"""Live rounds — the owner's hands-on test rounds as DATA, not a box-drawn Markdown recipe.

    python3 .claude/keel_board/live.py new DRAFT.json --author @review   # validate, allocate, write
    python3 .claude/keel_board/live.py status CT-1023-1                  # verdicts + the git add line
    python3 .claude/keel_board/live.py list                              # every round, open first
    python3 .claude/keel_board/live.py schema                            # JSON schema of a draft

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
verdicts file at sync (`status` prints the exact `git add` line: a pathspec commit skips untracked files).

Project settings (.claude/keel-board.json, all optional):
    live_authors    ["orchestrator", "@review"]   who may run `new` (empty = anyone)
    live_prewrite   "<command>"   run on the candidate round before writing; FAIL-CLOSED (a held-out
                    leak scan, …): rc != 0 or not runnable -> nothing is written
    live_app_paths  ["src/app"]   the paths whose dirtiness a verdict records with its commit
    live_freshness  "<command>"   prints stale test ids for a round.json path (re-delivered items)
    reserved_ports  [8035]        ports the board server never binds
Needs pydantic (requirements/tools.txt).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
from typing import Dict, List, Literal, Optional  # noqa: UP035 — runtime-evaluated, 3.8-safe

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

LIVE_DIR = os.path.join("reports", "live")
ROUND_ID = re.compile(r"^CT-(\d{4})-(\d+)$")
DIR_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})_(CT-\d{4}-\d+)$")
QUOTED = re.compile(r"«([^»]+)»")
BAD_TYPE_CHARS = set("«»│`\n\r")
VERDICTS = ("pass", "fail", "void", "skip")
MAX_TEXT = 4000


def norm(s: str) -> str:
    """Case- and whitespace-folded text: the ✅-vs-defect check must not miss trivial variants."""
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return re.sub(r"\s+", " ", s).strip()


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Step(_M):
    do: str = Field(..., description="what the owner does, in plain words")
    type_text: Optional[str] = Field(None, description="the exact text the owner types: one line, "
                                     "no «» │ or backticks — the page copies it verbatim")
    look: str = Field("", description="where to look on screen")

    @field_validator("type_text")
    @classmethod
    def _one_clean_line(cls, v):
        if v is None:
            return v
        bad = sorted(set(v) & BAD_TYPE_CHARS)
        if bad:
            raise ValueError("type_text must be one clean line — remove %s" % " ".join(map(repr, bad)))
        v = v.strip()
        if not v:
            raise ValueError("type_text is empty")
        return v


class Rehearsal(_M):
    inputs: List[str] = Field(..., description="TWO different inputs of the same shape, never the "
                              "owner's own — caches learn from rehearsals")
    outcome: Literal["produced", "not_produced"]
    at: Optional[str] = None

    @field_validator("inputs")
    @classmethod
    def _two_distinct(cls, v):
        if len(v) != 2 or len({norm(x) for x in v}) != 2 or not all(norm(x) for x in v):
            raise ValueError("rehearsal needs exactly two DIFFERENT non-empty inputs")
        return v


class LiveTest(_M):
    id: str = Field(..., description="'T1' in a draft; '<round id>-T1' once written")
    title: str
    chat_name: Optional[str] = None
    why: str = Field(..., description="the item and what was wrong — why this is being tested")
    item_refs: List[str] = Field(default_factory=list)
    steps: List[Step] = Field(..., min_length=1)
    pass_when: str = Field(..., description="✅ what the owner SEES when it works (quote literals «…»)")
    fail_when: str = Field(..., description="❌ what the owner SEES when it is broken — required")
    void_when: Optional[str] = Field(None, description="⚪ when the result does not count, and why")
    rehearsal: Rehearsal

    @model_validator(mode="after")
    def _checks(self):
        if not norm(self.fail_when):
            raise ValueError("%s: fail_when is empty — an owner step must be able to FAIL" % self.id)
        if not norm(self.pass_when):
            raise ValueError("%s: pass_when is empty" % self.id)
        others = norm(self.fail_when) + " | " + norm(self.void_when or "")
        for lit in QUOTED.findall(self.pass_when):
            if norm(lit) and norm(lit) in others:
                raise ValueError("%s: the ✅ string «%s» also appears on the fail/void path — the "
                                 "owner cannot tell them apart" % (self.id, lit))
        typed = {norm(s.type_text) for s in self.steps if s.type_text}
        for x in self.rehearsal.inputs:
            if norm(x) in typed:
                raise ValueError("%s: a rehearsal input equals the owner's type_text — rehearse on "
                                 "two OTHER inputs of the same shape" % self.id)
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
    tests: List[LiveTest] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _ids(self):
        seen = set()
        for t in self.tests:
            if t.id in seen:
                raise ValueError("duplicate test id %s" % t.id)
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
        if self.verdict in ("fail", "void") and not self.observed.strip():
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


def live_root(root: str) -> str:
    return os.path.join(root, LIVE_DIR)


def round_dirs(root: str) -> List[str]:
    lr = live_root(root)
    if not os.path.isdir(lr):
        return []
    return sorted(d for d in os.listdir(lr) if DIR_NAME.match(d)
                  and os.path.isfile(os.path.join(lr, d, "round.json")))


def find_dir(root: str, round_id: str) -> Optional[str]:
    for d in round_dirs(root):
        if DIR_NAME.match(d).group(2) == round_id:
            return os.path.join(live_root(root), d)
    return None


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
    """Atomic: the directory IS the lock — two authors on the same day never get the same id."""
    mmdd = date[5:7] + date[8:10]
    lr = live_root(root)
    os.makedirs(lr, exist_ok=True)
    taken = []
    for name in os.listdir(lr):
        m = DIR_NAME.match(name)
        if m and m.group(1) == date:
            taken.append(int(ROUND_ID.match(m.group(2)).group(2)))
    n = max(taken, default=0) + 1
    for _ in range(100):
        rid = "CT-%s-%d" % (mmdd, n)
        d = os.path.join(lr, "%s_%s" % (date, rid))
        try:
            os.mkdir(d)
            return rid, d
        except FileExistsError:
            n += 1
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
    draft = dict(draft, author=author, date=draft.get("date") or today
                 or _dt.date.today().isoformat())
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", draft["date"]):
        raise ValueError("date must be YYYY-MM-DD")
    draft["serving_commit"] = draft.get("serving_commit") or serving_state(root, cfg)[0]
    LiveRound.model_validate(draft)                           # validate BEFORE anything exists
    if draft.get("parent") and not find_dir(root, draft["parent"]):
        raise ValueError("parent %s does not exist" % draft["parent"])
    refusal = _prewrite(root, cfg, json.dumps(draft, ensure_ascii=False))
    if refusal:
        raise PermissionError(refusal)
    rid, d = _allocate(root, draft["date"])
    try:
        draft["id"] = rid
        draft["tests"] = [dict(t, id="%s-%s" % (rid, t["id"]) if not str(t["id"]).startswith(rid)
                               else t["id"]) for t in draft["tests"]]
        rnd = LiveRound.model_validate(draft)
        with open(os.path.join(d, "round.json"), "x", encoding="utf-8") as fh:
            fh.write(rnd.model_dump_json(indent=1))
            fh.write("\n")
    except BaseException:
        try:
            os.rmdir(d)
        except OSError:
            pass
        raise
    return os.path.join(d, "round.json")


class StaleTest(Exception):
    """A verdict for a test that a child round has re-run (HTTP 409)."""


def _parent_of(root: str, dirname: str) -> Optional[str]:
    try:
        with open(os.path.join(live_root(root), dirname, "round.json"), encoding="utf-8") as fh:
            return json.load(fh).get("parent")
    except (OSError, ValueError, AttributeError):
        return None


def append_verdict(root: str, v: Verdict) -> dict:
    """The ONE write path (the board server): append-only, locked, to an existing round."""
    d = find_dir(root, v.round)
    if not d:
        raise LookupError("no round %s" % v.round)
    rnd = LiveRound.model_validate_json(open(os.path.join(d, "round.json"), encoding="utf-8").read())
    ids = {t.id for t in rnd.tests} | {"pre:%d" % i for i in range(len(rnd.preconditions))}
    if v.test not in ids:
        raise LookupError("no test %s in %s" % (v.test, v.round))
    if not v.test.startswith("pre:") and any(
            _parent_of(root, o) == v.round for o in round_dirs(root)):
        prior = [x for x in read_verdicts(os.path.join(d, "verdicts.jsonl"))
                 if x["test"] == v.test and x["verdict"] in VERDICTS]
        if not prior:   # the page greys it out; the server refuses it too (a stale tab, a script)
            raise StaleTest("%s was re-run in a newer round — mark it there" % v.test)
    cfg = load_cfg(root)
    head, dirty = serving_state(root, cfg)
    rec = v.model_copy(update={"at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                               "by": owner_tag(root), "serving_commit": head,
                               "serving_dirty": dirty}).model_dump()
    line = json.dumps(rec, ensure_ascii=False) + "\n"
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
    rounds, errors = [], []
    for name in round_dirs(root):
        d = os.path.join(live_root(root), name)
        try:
            rnd = LiveRound.model_validate_json(open(os.path.join(d, "round.json"),
                                                     encoding="utf-8").read())
        except (ValidationError, ValueError, OSError) as exc:
            errors.append({"dir": name, "error": str(exc)[:400]})
            continue
        vs = read_verdicts(os.path.join(d, "verdicts.jsonl"))
        rounds.append({"round": rnd.model_dump(), "dir": os.path.join(LIVE_DIR, name).replace(os.sep, "/"),
                       "verdicts": vs})
    by_id = {r["round"]["id"]: r for r in rounds}
    for r in rounds:
        rnd = r["round"]
        latest: Dict[str, dict] = {}
        for v in r["verdicts"]:
            latest[v["test"]] = v
        r["latest"] = latest
        children = [o["round"]["id"] for o in rounds if o["round"].get("parent") == rnd["id"]]
        r["superseded_by"] = children
        unmarked = [t for t in rnd["tests"]
                    if latest.get(t["id"], {}).get("verdict") not in VERDICTS]
        # the freshness command is a subprocess: run it only where an unmarked test could go stale
        fresh = set(_freshness(root, cfg, os.path.join(root, r["dir"], "round.json"))
                    if unmarked else ())
        stale = []
        for t in rnd["tests"]:
            if t["id"] in latest and latest[t["id"]]["verdict"] in VERDICTS:
                continue
            # STALE = re-run by a child round, or re-delivered per the project's freshness command.
            # A newer round on the same item is NOT enough: two rounds may test different sides.
            if children or t["id"] in fresh:
                stale.append(t["id"])
        r["stale"] = stale
        counts = {k: 0 for k in VERDICTS + ("open", "stale")}
        for t in rnd["tests"]:
            v = latest.get(t["id"], {}).get("verdict")
            counts[v if v in VERDICTS else ("stale" if t["id"] in stale else "open")] += 1
        r["counts"] = counts
        r["state"] = ("open" if counts["open"] else
                      "stale" if counts["stale"] == len(rnd["tests"]) else "done")
        r["parent_known"] = bool(rnd.get("parent") in by_id) if rnd.get("parent") else None
    opened = sorted((r for r in rounds if r["state"] == "open"),
                    key=lambda r: (r["round"]["date"], r["round"]["id"]), reverse=True)
    done = sorted((r for r in rounds if r["state"] != "open"),
                  key=lambda r: (r["round"]["date"], r["round"]["id"]), reverse=True)
    return {"now_commit": head, "now_dirty": dirty, "rounds": opened + done, "errors": errors}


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
    sub.add_parser("schema")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.root)
    if a.cmd == "schema":
        print(json.dumps(LiveRound.model_json_schema(), indent=1, ensure_ascii=False))
        return 0
    if a.cmd == "new":
        try:
            with open(a.draft, encoding="utf-8") as fh:
                draft = json.load(fh)
            path = new_round(root, draft, a.author)
        except (ValidationError, ValueError, PermissionError, OSError) as exc:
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
        return 0
    r = next((x for x in snap["rounds"] if x["round"]["id"] == a.round), None)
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
            if v.get("serving_commit") and r["round"]["serving_commit"] and not \
                    v["serving_commit"].startswith(r["round"]["serving_commit"][:7]):
                extra += "  [served %s, round says %s]" % (v["serving_commit"], r["round"]["serving_commit"])
            if v.get("comment"):
                extra += "  // %s" % v["comment"]
        print("  %-16s %-6s %s%s" % (t["id"], mark, t["title"][:50], extra[:300]))
    line = git_add_line(root, os.path.join(root, r["dir"]))
    if line:
        print("[keel] verdicts not committed yet — the orchestrator commits them at sync:\n       %s" % line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

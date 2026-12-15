"""Regression matrix for live rounds (`/keel-live-round`, `.claude/keel_board/live.py` + the board
server's one write route).

WHY THIS FILE EXISTS. The owner's hands-on rounds used to be Markdown boxes answered in chat and
transcribed by another session. The rules the field learned for a good owner step were checked by
eye. The page also adds the board server's FIRST write route, so the browser-side guards need pins:
- a step must be able to FAIL;
- a ✅ string must not also sit on the defect path;
- never rehearse on the owner's own input;
- a frozen round is never overwritten;
- the guards are the token, Host/Origin, size, content type, and refusing a mark on a test a newer
  round re-ran.

KIT-OWNED FILE (`/keel-update` TOOLING exception, `tests/unit/test_keel_*.py`).
"""

import http.client
import importlib
import json
import os
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("pydantic", reason="live rounds need pydantic: make tools-install")

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / ".claude" / "keel_board"))
live = importlib.import_module("live")
server = importlib.import_module("server")


def _test(**kw):
    t = {"id": "T1", "title": "multiplier", "why": "ab1 r2 — showed 1", "item_refs": ["ab1"],
         "steps": [{"do": "open a new chat and type", "type_text": "How many times did X grow?",
                    "look": "the explanation line"}],
         "pass_when": "the line says «03-01→07-01 ratio»", "fail_when": "«first→last ratio» or «1x»",
         "void_when": "no calculation (known separate defect)",
         "rehearsal": {"inputs": ["How many times did Y grow?", "How much did Z rise?"],
                       "outcome": "produced"}}
    t.update(kw)
    return t


def _draft(**kw):
    d = {"title": "date reading", "what": "multiplier wording", "est_minutes": 20,
         "preconditions": ["server restarted"], "tests": [_test()]}
    d.update(kw)
    return d


def _git(p, *a):
    subprocess.run(["git", "-C", str(p), *a], check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))


@pytest.fixture()
def proj(tmp_path):
    p = tmp_path / "proj"
    (p / "app").mkdir(parents=True)
    (p / ".claude").mkdir()
    (p / "app" / "x.py").write_text("a\n")
    _cfg(p)
    _git(p, "init", "-q")
    _git(p, "add", "-A")
    _git(p, "commit", "-qm", "init")
    return p


PROFILE = {"product": "a test app — the owner types questions and reads the answer",
           "step_kinds": [{"name": "message", "means": "type into a new chat"}],
           "context_label": "chat name", "copy_label": "type", "rehearsal": "text",
           "approved": "owner 2026-12-15"}


def _cfg(p, **kw):
    """A project config — with a designed live_profile unless the test passes its own (or None)."""
    cfg = {"live_profile": PROFILE}
    cfg.update(kw)
    if cfg["live_profile"] is None:
        del cfg["live_profile"]
    (p / ".claude" / "keel-board.json").write_text(json.dumps(cfg))


# --- the model: what a good owner step is --------------------------------------------------------

def test_a_valid_draft_passes():
    live.LiveRound.model_validate(_draft())


@pytest.mark.parametrize("kw,msg", [
    ({"fail_when": "  "}, "must be able to FAIL"),
    ({"fail_when": "the screen shows «03-01→07-01  RATIO»"}, "also appears"),   # case + spaces folded
    ({"void_when": "«03-01→07-01 ratio» but no number"}, "also appears"),
    ({"rehearsal": {"inputs": ["How many times did X grow?", "other"], "outcome": "produced"}},
     "equals the owner's type_text"),
    ({"rehearsal": {"inputs": ["same", " SAME "], "outcome": "produced"}}, "two DIFFERENT"),
    ({"rehearsal": {"inputs": ["only one"], "outcome": "produced"}}, "two DIFFERENT"),
    ({"steps": []}, "at least 1"),
])
def test_bad_tests_are_refused(kw, msg):
    with pytest.raises(Exception) as e:
        live.LiveRound.model_validate(_draft(tests=[_test(**kw)]))
    assert msg in str(e.value)


@pytest.mark.parametrize("txt", ["say «this»", "a │ b", "use `x`", "two\nlines", "cr\rhere"])
def test_type_text_is_one_clean_copyable_line(txt):
    with pytest.raises(Exception, match="one clean line"):
        live.Step(do="type", type_text=txt)


def test_round_level_checks():
    with pytest.raises(Exception, match="duplicate"):
        live.LiveRound.model_validate(_draft(tests=[_test(), _test()]))
    with pytest.raises(Exception, match="not a round id"):
        live.LiveRound.model_validate(_draft(parent="round one"))
    with pytest.raises(Exception, match="does not start with"):
        live.LiveRound.model_validate(_draft(id="CT-1215-1", tests=[_test(id="T1")]))
    with pytest.raises(Exception):
        live.LiveRound.model_validate(_draft(est_minutes=0))
    with pytest.raises(Exception):
        live.LiveRound.model_validate(_draft(surprise="extra key"))


@pytest.mark.parametrize("kw,ok", [
    ({"verdict": "pass"}, True),
    ({"verdict": "fail"}, False),                                  # fail needs what was seen
    ({"verdict": "fail", "observed": "1x"}, True),
    ({"verdict": "void"}, False),
    ({"verdict": "skip"}, False),                                  # skip needs a one-word reason
    ({"verdict": "skip", "reason": "two words"}, False),
    ({"verdict": "skip", "reason": "no-gpu"}, True),
    ({"verdict": "checked"}, False),                               # a test takes pass/fail/void/skip
    ({"test": "pre:0", "verdict": "checked"}, True),
    ({"test": "pre:0", "verdict": "pass"}, False),
])
def test_verdict_rules(kw, ok):
    d = dict({"round": "CT-1215-1", "test": "CT-1215-1-T1"}, **kw)
    if ok:
        live.Verdict.model_validate(d)
    else:
        with pytest.raises(Exception):
            live.Verdict.model_validate(d)


# --- writing a round ------------------------------------------------------------------------------

def test_new_allocates_prefixes_records_the_commit_and_freezes(proj):
    p1 = live.new_round(str(proj), _draft(), "orchestrator", today="2026-12-15")
    p2 = live.new_round(str(proj), _draft(), "orchestrator", today="2026-12-15")
    assert p1.endswith(os.path.join("reports", "live", "2026-12-15_CT-1215-1", "round.json"))
    assert "CT-1215-2" in p2
    r = json.loads(Path(p1).read_text())
    assert r["tests"][0]["id"] == "CT-1215-1-T1" and r["author"] == "orchestrator"
    head = subprocess.run(["git", "-C", str(proj), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip()
    assert r["serving_commit"] and head.startswith(r["serving_commit"])
    assert live.new_round(str(proj), _draft(), "x", today="2026-12-16").find("CT-1216-1") > 0
    with pytest.raises(ValueError, match="leave `id` empty"):
        live.new_round(str(proj), _draft(id="CT-1215-1"), "x", today="2026-12-15")
    assert json.loads(Path(p1).read_text()) == r                   # never overwritten


def test_allocation_skips_a_taken_directory(proj):
    (proj / "reports" / "live" / "2026-12-15_CT-1215-1").mkdir(parents=True)  # a racing author
    p = live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    assert "CT-1215-2" in p


def test_an_invalid_draft_leaves_nothing_behind(proj):
    with pytest.raises(Exception):
        live.new_round(str(proj), _draft(tests=[_test(fail_when="")]), "a", today="2026-12-15")
    with pytest.raises(Exception):                                 # fails AFTER allocation
        live.new_round(str(proj), _draft(tests=[_test(id="X1")]), "a", today="2026-12-15")
    lr = proj / "reports" / "live"
    assert not lr.exists() or not list(lr.iterdir())


def test_live_authors_and_parent(proj):
    _cfg(proj, live_authors=["orchestrator", "@review"])
    with pytest.raises(PermissionError, match="may not author"):
        live.new_round(str(proj), _draft(), "mallory", today="2026-12-15")
    live.new_round(str(proj), _draft(), "review", today="2026-12-15")      # @ is optional
    with pytest.raises(ValueError, match="does not exist"):
        live.new_round(str(proj), _draft(parent="CT-1215-9"), "orchestrator", today="2026-12-15")


def test_prewrite_is_fail_closed(proj, tmp_path):
    script = tmp_path / "scan.py"
    script.write_text("import json,sys\nd=json.load(open(sys.argv[1]))\n"
                      "sys.exit(3 if 'LEAK' in json.dumps(d) else 0)\n")
    _cfg(proj, live_prewrite=[sys.executable, str(script)])
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    with pytest.raises(PermissionError, match="refused"):
        live.new_round(str(proj), _draft(title="LEAK"), "a", today="2026-12-15")
    _cfg(proj, live_prewrite="/no/such/command")
    with pytest.raises(PermissionError, match="could not run"):
        live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    assert len(list((proj / "reports" / "live").iterdir())) == 1


# --- verdicts, snapshot, staleness ---------------------------------------------------------------

def test_verdicts_append_with_server_side_identity_and_serving_state(proj):
    _cfg(proj, live_app_paths=["app"])
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    v = live.Verdict(round="CT-1215-1", test="CT-1215-1-T1", verdict="pass", by="mallory",
                     at="2000-01-01")
    rec = live.append_verdict(str(proj), v)
    assert rec["by"] != "mallory" and not rec["at"].startswith("2000")
    assert rec["serving_commit"] and rec["serving_dirty"] is False
    (proj / "app" / "x.py").write_text("changed\n")
    rec2 = live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                       verdict="fail", observed="1x"))
    assert rec2["serving_dirty"] is True
    with pytest.raises(LookupError):
        live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T9",
                                                    verdict="pass"))
    with pytest.raises(LookupError):
        live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="pre:5",
                                                    verdict="checked"))
    snap = live.snapshot(str(proj))
    r = snap["rounds"][0]
    assert r["latest"]["CT-1215-1-T1"]["verdict"] == "fail" and r["state"] == "done"
    assert len(r["verdicts"]) == 2 and snap["now_dirty"] is True


def test_a_child_round_makes_unmarked_tests_stale_and_the_server_refuses_them(proj):
    live.new_round(str(proj), _draft(tests=[_test(), _test(id="T2")]), "a", today="2026-12-15")
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="pass"))
    live.new_round(str(proj), _draft(parent="CT-1215-1"), "a", today="2026-12-15")
    r = {x["round"]["id"]: x for x in live.snapshot(str(proj))["rounds"]}["CT-1215-1"]
    assert r["superseded_by"] == ["CT-1215-2"] and r["stale"] == ["CT-1215-1-T2"]
    assert r["counts"]["pass"] == 1 and r["counts"]["stale"] == 1 and r["state"] == "done"
    with pytest.raises(live.StaleTest):
        live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T2",
                                                    verdict="pass"))
    # a test already marked may still be corrected, and preconditions stay markable
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="fail", observed="wrong after all"))
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="pre:0", verdict="checked"))


def test_freshness_command_marks_stale_and_a_broken_one_marks_nothing(proj, tmp_path):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    script = tmp_path / "fresh.py"
    script.write_text("import json,sys\nd=json.load(open(sys.argv[1]))\n"
                      "print(d['tests'][0]['id'])\n")
    _cfg(proj, live_freshness=[sys.executable, str(script)])
    assert live.snapshot(str(proj))["rounds"][0]["state"] == "stale"
    _cfg(proj, live_freshness="/no/such/command")
    assert live.snapshot(str(proj))["rounds"][0]["state"] == "open"


def test_a_broken_round_file_is_an_error_line_not_a_crash(proj):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    d = proj / "reports" / "live" / "2026-12-16_CT-1216-1"
    d.mkdir()
    (d / "round.json").write_text("{not json")
    snap = live.snapshot(str(proj))
    assert len(snap["rounds"]) == 1 and snap["errors"][0]["dir"] == "2026-12-16_CT-1216-1"


def test_status_cli_prints_the_git_add_line(proj, capsys):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="fail", observed="showed 1x"))
    assert live.main(["--root", str(proj), "status", "CT-1215-1"]) == 0
    out = capsys.readouterr().out
    assert "FAIL" in out and "showed 1x" in out
    assert "git add reports/live/2026-12-15_CT-1215-1/verdicts.jsonl" in out


# --- the server's one write route ----------------------------------------------------------------

TOKEN = "t0k3n-for-tests"


@pytest.fixture()
def srv(proj, tmp_path):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = server.make_handler(
        str(proj), server.SnapshotCache(str(tmp_path / "no-snapshot.json")), port, "en", TOKEN)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield port, proj
    httpd.shutdown()
    httpd.server_close()


def _post(port, body, token=TOKEN, host=None, origin=None, ctype="application/json", path=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Host": host or "127.0.0.1:%d" % port, "Content-Type": ctype}
    if token is not None:
        h["X-Keel-Token"] = token
    if origin:
        h["Origin"] = origin
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    c.request("POST", path or "/api/live/verdict", body=data, headers=h)
    r = c.getresponse()
    return r.status, r.read()


V = {"round": "CT-1215-1", "test": "CT-1215-1-T1", "verdict": "pass"}


def test_server_post_guards(srv):
    port, proj = srv
    assert _post(port, V, token=None)[0] == 403
    assert _post(port, V, token="wrong")[0] == 403
    assert _post(port, V, host="evil.example")[0] == 403
    assert _post(port, V, origin="http://evil.example")[0] == 403
    assert _post(port, V, origin="null")[0] == 403
    assert _post(port, V, ctype="text/plain")[0] == 415
    assert _post(port, {"comment": "x" * 20000, **V})[0] == 413
    assert _post(port, b"")[0] == 413
    assert _post(port, V, path="/api/board")[0] == 405
    assert _post(port, {**V, "verdict": "fail"})[0] == 400
    assert _post(port, {**V, "test": "CT-1215-1-T9"})[0] == 404
    assert _post(port, {**V, "round": "CT-1215-9"})[0] == 404
    assert not (proj / "reports" / "live" / "2026-12-15_CT-1215-1" / "verdicts.jsonl").exists()
    st, body = _post(port, V, origin="http://127.0.0.1:%d" % port)
    assert st == 200 and json.loads(body)["ok"]
    assert _post(port, V, host="localhost:9000")[0] == 200          # an editor's port forward


def test_server_refuses_a_stale_test_with_409(srv):
    port, proj = srv
    live.new_round(str(proj), _draft(parent="CT-1215-1"), "a", today="2026-12-15")
    assert _post(port, V)[0] == 409


def test_page_and_live_api_work_without_a_board_snapshot(srv):
    port, _ = srv
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/", headers={"Host": "127.0.0.1:%d" % port})
    html = c.getresponse().read()
    assert TOKEN.encode() in html and b"__KEEL_TOKEN__" not in html
    c.request("GET", "/api/live", headers={"Host": "127.0.0.1:%d" % port})
    r = c.getresponse()
    assert r.status == 200 and json.loads(r.read())["rounds"][0]["round"]["id"] == "CT-1215-1"


def test_reserved_port_is_refused(tmp_path, capsys):
    assert server.serve(str(tmp_path), 8035, str(tmp_path / "s.json"), "en", reserved=[8035]) == 1
    assert "reserved_ports" in capsys.readouterr().out


# --- review findings of the first version (each pinned) -------------------------------------------

def test_ids_are_unique_across_years_so_a_mark_never_lands_in_another_round(proj):
    live.new_round(str(proj), _draft(title="last year"), "a", today="2025-12-15")
    p = live.new_round(str(proj), _draft(title="this year"), "a", today="2026-12-15")
    assert "CT-1215-2" in p                                    # not a second CT-1215-1
    with pytest.raises(ValueError, match="real YYYY-MM-DD"):
        live.new_round(str(proj), _draft(date="2026-13-99"), "a")
    # a hand-made duplicate is refused as ambiguous, never resolved by guessing
    src = proj / "reports" / "live" / "2026-12-15_CT-1215-2"
    dup = proj / "reports" / "live" / "2027-12-15_CT-1215-2"
    dup.mkdir()
    (dup / "round.json").write_text((src / "round.json").read_text())
    with pytest.raises(LookupError, match="ambiguous"):
        live.append_verdict(str(proj), live.Verdict(round="CT-1215-2", test="CT-1215-2-T1",
                                                    verdict="pass"))


def test_an_unserialisable_draft_leaves_nothing_and_no_lock_file(proj):
    with pytest.raises(Exception):
        live.new_round(str(proj), _draft(title="s\ud800"), "a", today="2026-12-15")
    lr = proj / "reports" / "live"
    assert not lr.exists() or not list(lr.iterdir())
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    assert [x.name for x in lr.iterdir()] == ["2026-12-15_CT-1215-1"]
    assert [x.name for x in (lr / "2026-12-15_CT-1215-1").iterdir()] == ["round.json"]


def test_page_and_server_agree_on_stale(proj, tmp_path):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    # (a) freshness-stale: the server refuses what the page greys out
    script = tmp_path / "fresh.py"
    script.write_text("import json,sys\nprint(json.load(open(sys.argv[1]))['tests'][0]['id'])\n")
    _cfg(proj, live_freshness=[sys.executable, str(script)])
    assert live.snapshot(str(proj))["rounds"][0]["stale"] == ["CT-1215-1-T1"]
    with pytest.raises(live.StaleTest):
        live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                    verdict="pass"))
    # (b) an UNREADABLE folder claiming to be a child is a child for neither side
    _cfg(proj)
    bad = proj / "reports" / "live" / "2026-12-16_CT-1216-1"
    bad.mkdir()
    (bad / "round.json").write_text('{"parent": "CT-1215-1"}')
    assert live.snapshot(str(proj))["rounds"][0]["stale"] == []
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="pass"))


@pytest.mark.parametrize("kw", [
    {"pass_when": "it works fine", "fail_when": "It  works FINE"},     # same text, no literal
    {"fail_when": "."},                                                 # names nothing
    {"fail_when": "shows «03-01→07-01​ ratio»"},                   # zero-width hides the ✅
    {"fail_when": "shows «03-01→07-­01 ratio»"},                   # soft hyphen hides it
    {"pass_when": 'shows "all good"', "fail_when": 'shows "all good" then an error'},
    {"steps": [{"do": "type", "type_text": "a\tb"}]},
    {"steps": [{"do": "type", "type_text": "a b"}]},
    {"steps": [{"do": "type", "type_text": "a‮b"}]},              # bidi override
    {"steps": [{"do": "type", "type_text": "a\x00b"}]},
    {"steps": [{"do": "  ", "type_text": "x"}]},
    {"title": " "}, {"why": ""},
    {"chat_name": "a\n`b`"},
    {"rehearsal": {"inputs": ["How many times did X grow?​", "other"], "outcome": "produced"}},
    {"rehearsal": {"inputs": ["a", "a​"], "outcome": "produced"}},
])
def test_meaningless_or_invisible_variants_are_refused(kw):
    with pytest.raises(Exception):
        live.LiveRound.model_validate(_draft(tests=[_test(**kw)]))


def test_a_pass_literal_is_matched_as_a_token_not_a_substring():
    live.LiveRound.model_validate(_draft(tests=[_test(pass_when="the page says «OK»",
                                                      fail_when="the page is broken")]))
    live.LiveRound.model_validate(_draft(tests=[_test(pass_when="«Done» appears",
                                                      fail_when="the session is abandoned")]))


def test_verdict_line_separators_stay_one_record(proj):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="fail", observed="a b c"))
    raw = (proj / "reports" / "live" / "2026-12-15_CT-1215-1" / "verdicts.jsonl").read_text()
    assert len(raw.splitlines()) == 1
    assert live.read_verdicts(str(proj / "reports" / "live" / "2026-12-15_CT-1215-1" /
                                  "verdicts.jsonl"))[0]["observed"] == "a b c"


def test_server_forbids_framing_and_parameter_tricks(srv):
    port, _ = srv
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/", headers={"Host": "127.0.0.1:%d" % port})
    r = c.getresponse()
    r.read()
    assert r.getheader("X-Frame-Options") == "DENY"
    assert "frame-ancestors 'none'" in r.getheader("Content-Security-Policy")
    assert _post(port, V, ctype="text/plain; x=application/json")[0] == 415
    assert _post(port, V, ctype="application/json; charset=utf-8")[0] == 200


def test_server_bounds_a_lying_content_length():
    assert 0 < getattr(server.make_handler("/x", None, 1, "en", "t"), "timeout", 0) <= 60


@pytest.mark.parametrize("reserved", [[8035], ["8035"], 8035, "8035"])
def test_reserved_ports_in_any_spelling(tmp_path, reserved):
    assert server.serve(str(tmp_path), 8035, str(tmp_path / "s.json"), "en", reserved=reserved) == 1


# --- second review --------------------------------------------------------------------------------

@pytest.mark.parametrize("pw,fw", [("shows «.5»", "shows 0.5"), ("shows «(ok)»", "shows not(ok)"),
                                   ("shows «OK»", "OK_button missing")])
def test_literal_edges_that_are_not_letters_still_match(pw, fw):
    with pytest.raises(Exception, match="also appears"):
        live.LiveRound.model_validate(_draft(tests=[_test(pass_when=pw, fail_when=fw)]))


@pytest.mark.parametrize("kw", [{"title": "​"}, {"steps": [{"do": "​"}]},
                                {"item_refs": ["  "]}])
def test_invisible_only_fields_are_blank(kw):
    with pytest.raises(Exception, match="blank"):
        live.LiveRound.model_validate(_draft(tests=[_test(**kw)]))


def test_blank_precondition_and_invisible_observation_are_refused():
    with pytest.raises(Exception, match="blank"):
        live.LiveRound.model_validate(_draft(preconditions=["ok", " "]))
    with pytest.raises(Exception):
        live.Verdict(round="CT-1215-1", test="CT-1215-1-T1", verdict="fail", observed="​")


def test_typed_text_is_stored_as_typed(proj):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    rec = live.append_verdict(str(proj), live.Verdict(
        round="CT-1215-1", test="CT-1215-1-T1", verdict="fail", observed="1x",
        comment="\n  indented code\n"))
    assert rec["comment"] == "\n  indented code\n"


def test_nel_is_escaped_too(proj):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="fail", observed="a\x85b"))
    raw = (proj / "reports" / "live" / "2026-12-15_CT-1215-1" / "verdicts.jsonl").read_text()
    assert len(raw.splitlines()) == 1


def test_a_round_written_under_older_rules_stays_readable_and_markable(proj):
    """Rounds are frozen: a rule tightened later must not orphan them (only `new` is strict)."""
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    f = proj / "reports" / "live" / "2026-12-15_CT-1215-1" / "round.json"
    r = json.loads(f.read_text())
    r["tests"][0].update(fail_when=".", chat_name="a\tb", pass_when='"x"', void_when='"x" too')
    f.write_text(json.dumps(r))
    snap = live.snapshot(str(proj))
    assert snap["errors"] == [] and snap["rounds"][0]["round"]["id"] == "CT-1215-1"
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="pass"))


def test_ambiguous_ids_are_reported_by_every_reader(proj, capsys):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    src = proj / "reports" / "live" / "2026-12-15_CT-1215-1"
    dup = proj / "reports" / "live" / "2027-12-15_CT-1215-1"
    dup.mkdir()
    (dup / "round.json").write_text((src / "round.json").read_text())
    assert any("ambiguous" in e["error"] for e in live.snapshot(str(proj))["errors"])
    assert live.main(["--root", str(proj), "status", "CT-1215-1"]) == 1
    draft = proj / "d.json"
    draft.write_text(json.dumps(_draft(parent="CT-1215-1")))
    assert live.main(["--root", str(proj), "new", str(draft), "--author", "a"]) == 1
    assert "ambiguous" in capsys.readouterr().err


def test_rounds_sort_numerically(proj):
    for _ in range(11):
        live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    ids = [r["round"]["id"] for r in live.snapshot(str(proj))["rounds"]]
    assert ids[:3] == ["CT-1215-11", "CT-1215-10", "CT-1215-9"]


def test_remarking_a_marked_test_does_not_run_freshness(proj, tmp_path):
    live.new_round(str(proj), _draft(tests=[_test(), _test(id="T2")]), "a", today="2026-12-15")
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="pass"))
    marker = tmp_path / "ran"
    script = tmp_path / "fresh.py"
    script.write_text("import sys\nopen(%r, 'a').write('x')\n" % str(marker))
    _cfg(proj, live_freshness=[sys.executable, str(script)])
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="CT-1215-1-T1",
                                                verdict="fail", observed="1x"))
    assert not marker.exists()


@pytest.mark.parametrize("reserved", ["8035, 8139", [8035.0], ["8139 8035"]])
def test_reserved_ports_lists_in_one_string(tmp_path, reserved):
    assert server.serve(str(tmp_path), 8035, str(tmp_path / "s.json"), "en", reserved=reserved) == 1


@pytest.mark.parametrize("reserved", [["web"], "80x", [8035.5], [70000]])
def test_unreadable_reserved_ports_fail_closed(tmp_path, reserved, capsys):
    assert server.serve(str(tmp_path), 18999, str(tmp_path / "s.json"), "en", reserved=reserved) == 1
    assert "unreadable" in capsys.readouterr().out


def test_a_filesystem_without_hard_links_still_writes(proj, monkeypatch):
    def no_link(*a):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(live.os, "link", no_link)
    p = live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    assert json.loads(Path(p).read_text())["id"] == "CT-1215-1"
    assert sorted(x.name for x in Path(p).parent.iterdir()) == ["round.json"]


# --- the scenario is the project's (live_profile) -------------------------------------------------

def _ctx(**kw):
    return {"profile": live.LiveProfile.model_validate(dict(PROFILE, **kw))}


def test_new_refuses_until_the_project_designed_its_scenario(proj, capsys):
    _cfg(proj, live_profile=None)
    with pytest.raises(live.NoProfile, match="step 0"):
        live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    assert live.main(["--root", str(proj), "profile"]) == 1
    _cfg(proj, live_profile=dict(PROFILE, approved=" "))
    with pytest.raises(live.NoProfile, match="invalid"):
        live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    assert not (proj / "reports" / "live").exists()


@pytest.mark.parametrize("bad", [{"rehearsal": "not_applicable"}, {"step_kinds": []},
                                 {"rehearsal": "sometimes"}, {"approved": ""}])
def test_a_profile_must_be_complete(bad):
    with pytest.raises(Exception):
        live.LiveProfile.model_validate(dict(PROFILE, **bad))


def test_profile_preconditions_join_every_round_once(proj):
    _cfg(proj, live_profile=dict(PROFILE, preconditions=["restart the server", "seed the data"]))
    p = live.new_round(str(proj), _draft(preconditions=["Restart the server", "model X"]), "a",
                       today="2026-12-15")
    assert json.loads(Path(p).read_text())["preconditions"] == [
        "seed the data", "Restart the server", "model X"]


def test_a_non_chat_project_rounds_without_rehearsal_or_context(proj):
    cli = dict(PROFILE, product="a CLI that converts files", context_label=None, copy_label="run",
               step_kinds=[{"name": "command", "means": "run it in a terminal"}],
               rehearsal="not_applicable", rehearsal_reason="deterministic, nothing learns from input")
    _cfg(proj, live_profile=cli)
    t = _test(steps=[{"do": "run", "type_text": "conv in.csv out.json", "look": "exit line"}])
    t.pop("rehearsal")
    p = live.new_round(str(proj), _draft(tests=[t]), "a", today="2026-12-15")
    assert json.loads(Path(p).read_text())["tests"][0]["rehearsal"] is None
    with pytest.raises(ValueError, match="no context_label"):
        live.new_round(str(proj), _draft(tests=[dict(t, context="x")]), "a", today="2026-12-15")


def test_rehearsal_mode_follows_the_profile():
    refs = {"input_refs": [{"id": "rv3:D1c", "path": "eval/held.jsonl"}, {"id": "rv3:D2a"}],
            "outcome": "produced"}
    live.LiveRound.model_validate(_draft(tests=[_test(rehearsal=refs)]), context=_ctx(rehearsal="ref"))
    with pytest.raises(Exception, match="by REFERENCE"):        # held-out text must not be tracked
        live.LiveRound.model_validate(_draft(), context=_ctx(rehearsal="ref"))
    with pytest.raises(Exception, match="TEXT inputs"):
        live.LiveRound.model_validate(_draft(tests=[_test(rehearsal=refs)]), context=_ctx())
    na = {"outcome": "not_applicable", "reason": "nothing learns"}
    with pytest.raises(Exception, match="profile's call"):
        live.LiveRound.model_validate(_draft(tests=[_test(rehearsal=na)]), context=_ctx())
    t = _test()
    t.pop("rehearsal")
    with pytest.raises(Exception, match="rehearsal is required"):
        live.LiveRound.model_validate(_draft(tests=[t]), context=_ctx())


@pytest.mark.parametrize("reh", [
    {"input_refs": [{"id": "rv3:D1c"}, {"id": " RV3:D1C "}], "outcome": "produced"},   # same ref
    {"inputs": ["a", "b"], "input_refs": [{"id": "x"}, {"id": "y"}], "outcome": "produced"},
    {"outcome": "not_applicable", "reason": " "},
    {"inputs": ["a", "b"], "outcome": "not_applicable", "reason": "r"},
])
def test_rehearsal_shapes(reh):
    with pytest.raises(Exception):
        live.LiveRound.model_validate(_draft(tests=[_test(rehearsal=reh)]))


def test_the_owners_input_by_reference_is_never_a_rehearsal_ref():
    steps = [{"do": "paste the held-out item", "input_ref": {"id": "rv3:D1c", "path": "h.jsonl"}}]
    reh = {"input_refs": [{"id": "rv3:d1c"}, {"id": "rv3:D2a"}], "outcome": "produced"}
    with pytest.raises(Exception, match="owner's own input"):
        live.LiveRound.model_validate(_draft(tests=[_test(steps=steps, rehearsal=reh)]),
                                      context=_ctx(rehearsal="ref"))


def test_a_step_the_owner_completes_carries_a_slot_not_the_value():
    steps = [{"do": "send a message to the account", "owner_fills": "a real account handle",
              "look": "the reply"}]
    live.LiveRound.model_validate(_draft(tests=[_test(steps=steps)]))
    with pytest.raises(Exception, match="one clean line"):
        live.LiveRound.model_validate(_draft(tests=[_test(steps=[dict(steps[0],
                                                                      owner_fills="a\tb")])]))


def test_a_step_can_carry_its_own_outcome_under_the_same_rules():
    ok = [{"do": "turn 1", "type_text": "hi", "pass_when": "greets «hello»",
           "fail_when": "an error", "void_when": "service down"},
          {"do": "turn 2", "type_text": "and then?"}]
    live.LiveRound.model_validate(_draft(tests=[_test(steps=ok)]))
    for bad in [dict(ok[0], fail_when=None), dict(ok[0], fail_when="says «hello» then dies"),
                dict(ok[0], pass_when=None)]:
        with pytest.raises(Exception):
            live.LiveRound.model_validate(_draft(tests=[_test(steps=[bad, ok[1]])]))


def test_old_chat_name_rounds_read_as_context(proj):
    live.new_round(str(proj), _draft(tests=[_test(context="CT kat")]), "a", today="2026-12-15")
    f = proj / "reports" / "live" / "2026-12-15_CT-1215-1" / "round.json"
    r = json.loads(f.read_text())
    t = r["tests"][0]
    t["chat_name"] = t.pop("context")
    f.write_text(json.dumps(r))
    snap = live.snapshot(str(proj))
    assert snap["rounds"][0]["round"]["tests"][0]["context"] == "CT kat"
    assert snap["profile"]["context_label"] == "chat name"


def test_profile_cli_and_schema(proj, capsys):
    assert live.main(["--root", str(proj), "profile"]) == 0
    assert "rehearsal: text" in capsys.readouterr().out
    assert live.main(["--root", str(proj), "schema", "--profile"]) == 0
    assert "step_kinds" in capsys.readouterr().out


# --- review of the profile (each pinned) ----------------------------------------------------------

def test_ref_mode_requires_the_leak_scan(proj, tmp_path):
    refs = {"input_refs": [{"id": "rv3:D1c"}, {"id": "rv3:D2a"}], "outcome": "produced"}
    _cfg(proj, live_profile=dict(PROFILE, rehearsal="ref"))
    with pytest.raises(PermissionError, match="leak scan"):
        live.new_round(str(proj), _draft(tests=[_test(rehearsal=refs)]), "a", today="2026-12-15")
    scan = tmp_path / "scan.py"
    scan.write_text("import sys\nsys.exit(4 if 'HELD' in open(sys.argv[1]).read() else 0)\n")
    _cfg(proj, live_profile=dict(PROFILE, rehearsal="ref"), live_prewrite=[sys.executable, str(scan)])
    live.new_round(str(proj), _draft(tests=[_test(rehearsal=refs)]), "a", today="2026-12-15")
    for leak in [{"why": "HELD text"}, {"steps": [{"do": "type", "type_text": "HELD"}]}]:
        with pytest.raises(PermissionError, match="refused"):
            live.new_round(str(proj), _draft(tests=[_test(rehearsal=refs, **leak)]), "a",
                           today="2026-12-15")


@pytest.mark.parametrize("owner,reh,ok", [
    ({"id": "rv3 : D1c"}, [{"id": "rv3:D1c"}, {"id": "x"}], False),        # whitespace never hides it
    ({"id": "D1", "path": "setA.jsonl"}, [{"id": "D1", "path": "setB.jsonl"}, {"id": "x"}], True),
])
def test_refs_compare_by_source_and_id(owner, reh, ok):
    t = _test(steps=[{"do": "paste", "input_ref": owner}],
              rehearsal={"input_refs": reh, "outcome": "produced"})
    if ok:
        live.LiveRound.model_validate(_draft(tests=[t]), context=_ctx(rehearsal="ref"))
    else:
        with pytest.raises(Exception, match="owner's own input"):
            live.LiveRound.model_validate(_draft(tests=[t]), context=_ctx(rehearsal="ref"))


@pytest.mark.parametrize("bad", [{"preconditions": [""]}, {"copy_label": "a\nb"},
                                 {"context_label": ""}, {"approved": "yes"},
                                 {"step_kinds": [{"name": "a", "means": "x"}, {"name": "A", "means": "y"}]}])
def test_a_profile_is_checked_where_it_is_written(bad):
    with pytest.raises(Exception):
        live.LiveProfile.model_validate(dict(PROFILE, **bad))


def test_step_kind_must_be_a_profile_kind():
    ok = _test(steps=[{"do": "type", "kind": "message", "type_text": "x"}])
    live.LiveRound.model_validate(_draft(tests=[ok]), context=_ctx())
    bad = _test(steps=[{"do": "type", "kind": "page", "type_text": "x"}])
    with pytest.raises(Exception, match="not in this project's"):
        live.LiveRound.model_validate(_draft(tests=[bad]), context=_ctx())


def test_labels_are_frozen_with_the_round(proj):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    _cfg(proj, live_profile=dict(PROFILE, context_label="session", copy_label="run"))
    r = live.snapshot(str(proj))["rounds"][0]["round"]
    assert r["labels"] == {"context_label": "chat name", "copy_label": "type"}


def test_a_multi_turn_test_may_reuse_a_string_across_turns():
    """«1 item» is PASS after turn 1 and FAIL after turn 2 — scopes are checked on their own."""
    t = _test(steps=[{"do": "add one", "type_text": "add x", "pass_when": "shows «1 item»",
                      "fail_when": "shows «0 items»"},
                     {"do": "add another", "type_text": "add y"}],
              pass_when="shows «2 items»", fail_when="stays at «1 item» after the second add")
    live.LiveRound.model_validate(_draft(tests=[t]))


@pytest.mark.parametrize("path", ["./held/set.jsonl", "held//set.jsonl", "held/../held/set.jsonl",
                                  "held\\set.jsonl"])
def test_a_path_spelling_never_hides_the_owners_input(path):
    t = _test(steps=[{"do": "paste", "input_ref": {"id": "rv3:D1c", "path": "held/set.jsonl"}}],
              rehearsal={"input_refs": [{"id": "rv3:D1c", "path": path}, {"id": "x"}],
                         "outcome": "produced"})
    with pytest.raises(Exception, match="owner's own input"):
        live.LiveRound.model_validate(_draft(tests=[t]), context=_ctx(rehearsal="ref"))
    same = {"input_refs": [{"id": "D2", "path": "./s.jsonl"}, {"id": "D2", "path": "s.jsonl"}],
            "outcome": "produced"}
    with pytest.raises(Exception, match="two DIFFERENT"):
        live.LiveRound.model_validate(_draft(tests=[_test(rehearsal=same)]))


@pytest.mark.parametrize("bad", [{"approved": "owner 2026-13-45"}, {"approved": "x 0000-00-00"},
                                 {"preconditions": ["a\nb"]},
                                 {"step_kinds": [{"name": "msg\nx", "means": "y"}]},
                                 {"step_kinds": [{"name": "msg", "means": " "}]}])
def test_profile_fields_are_real(bad):
    with pytest.raises(Exception):
        live.LiveProfile.model_validate(dict(PROFILE, **bad))
    live.LiveProfile.model_validate(dict(PROFILE, approved="owner 2026-12-15 (on a call)"))


def test_the_scan_sees_exactly_what_is_written(proj, tmp_path):
    seen = tmp_path / "seen.json"
    scan = tmp_path / "scan.py"
    scan.write_text("import shutil,sys\nshutil.copy(sys.argv[1], %r)\n" % str(seen))
    _cfg(proj, live_prewrite=[sys.executable, str(scan)])
    t = _test(steps=[{"do": "x", "type_text": "abc", "owner_fills": "  padded  "}])
    p = live.new_round(str(proj), _draft(tests=[t]), "a", today="2026-12-15")
    got = json.loads(seen.read_text())["tests"][0]["steps"][0]["owner_fills"]
    assert got == json.loads(Path(p).read_text())["tests"][0]["steps"][0]["owner_fills"] == "padded"


def test_an_invalid_profile_is_named_invalid_and_list_reports_it(proj, capsys):
    _cfg(proj, live_profile=dict(PROFILE, approved="yes"))
    snap = live.snapshot(str(proj))
    assert snap["profile_state"] == "invalid"
    assert live.main(["--root", str(proj), "list"]) == 0
    assert "invalid" in capsys.readouterr().err
    _cfg(proj, live_profile=None)
    assert live.snapshot(str(proj))["profile_state"] == "missing"


def test_a_missing_profile_is_its_own_notice_not_an_unreadable_round(proj):
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    _cfg(proj, live_profile=None)
    snap = live.snapshot(str(proj))
    assert snap["errors"] == [] and "step 0" in snap["profile_error"]
    assert snap["rounds"][0]["round"]["id"] == "CT-1215-1"


# --- the first field round (chained tests, a banner that cries wolf, a busy port) -----------------

def test_a_test_may_continue_an_earlier_one(proj):
    t2 = _test(id="T2", continues="T1", title="second turn")
    p = live.new_round(str(proj), _draft(tests=[_test(), t2]), "a", today="2026-12-15")
    assert json.loads(Path(p).read_text())["tests"][1]["continues"] == "CT-1215-1-T1"
    for bad in ["T2", "T9"]:                                    # itself / later / unknown
        with pytest.raises(Exception, match="not an earlier test"):
            live.LiveRound.model_validate(_draft(tests=[_test(), _test(id="T2", continues=bad)]))
    with pytest.raises(Exception, match="not an earlier test"):
        live.LiveRound.model_validate(_draft(tests=[_test(continues="T2"), _test(id="T2")]))


def test_the_app_not_the_commit_decides_the_banner(proj):
    _cfg(proj, live_app_paths=["app"])
    _git(proj, "add", "-A")
    _git(proj, "commit", "-qm", "cfg")
    live.new_round(str(proj), _draft(), "a", today="2026-12-15")
    live.append_verdict(str(proj), live.Verdict(round="CT-1215-1", test="pre:0", verdict="checked"))
    _git(proj, "add", "-A")
    _git(proj, "commit", "-qm", "the round itself")             # HEAD moves, app untouched
    r = live.snapshot(str(proj))["rounds"][0]
    assert r["app_changed"] is False
    (proj / "app" / "x.py").write_text("changed\n")
    _git(proj, "commit", "-qam", "app change")
    r = live.snapshot(str(proj))["rounds"][0]
    assert r["app_changed"] is True
    _cfg(proj)                                                   # no app paths: cannot tell
    assert live.snapshot(str(proj))["rounds"][0]["app_changed"] is None


def test_a_busy_port_prints_a_free_one(tmp_path, capsys):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        assert server.serve(str(tmp_path), s.getsockname()[1], str(tmp_path / "x.json"), "en") == 1
    finally:
        s.close()
    assert "make board PORT=" in capsys.readouterr().out

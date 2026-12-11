"""Regression matrix for the human work board (`/keel-board`, `.claude/keel_board/`).

WHY THIS FILE EXISTS. On agent teams one item's state is spread over six markdown surfaces in two
languages and several spellings (`me137r2` vs `CO-LO r9`, status as the last ` · ` field vs inside
backticks, `assigned by:` at a line start vs mid-line after `·`, a colon or none). The first live
run against two field projects found the assigner on 3 items of one project until the mid-line and
colon-less spellings were matched (then 88), took git shas and free text for item ids, and listed
board DELIVERY LOGS as agents' proposals. Each of those is pinned here with a synthetic fixture
shaped like the field formats (no field data). The board must also never print a GUESS as a fact
(provenance) and its local server must never serve anything but in-repo Markdown.

KIT-OWNED FILE (`/keel-update` TOOLING exception, `tests/unit/test_keel_*.py`).
"""

import http.client
import importlib
import json
import os
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("pydantic", reason="the work board needs pydantic: make tools-install")

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / ".claude" / "keel_board"
sys.path.insert(0, str(PKG))
importer = importlib.import_module("importer")
models = importlib.import_module("models")
server = importlib.import_module("server")


# --- pure parsers ---------------------------------------------------------------------------------

@pytest.mark.parametrize("tok,want", [
    ("me137r2", ("me137", None, "r2")),
    ("CO-LO r9", ("CO-LO", None, "r9")),
    ("CO-LO r8c", ("CO-LO", None, "r8c")),
    ("ka4/1", ("ka4/1", "ka4", None)),
    ("E-profil/2", ("E-profil/2", "E-profil", None)),
    ("E-abs", ("E-abs", None, None)),
    ("KD/2", ("KD/2", "KD", None)),
    ("co-cb", ("co-cb", None, None)),
    ("rv257", ("rv257", None, None)),
    ("v1b/7", ("v1b/7", "v1b", None)),
])
def test_parse_id_accepts_field_spellings(tok, want):
    assert importer.parse_id(tok) == want


@pytest.mark.parametrize("tok", ["delivered", "wip", "a4e01ef", "5f8fef46", "arg-kararlılığı",
                                 "arg-stability", "test", "", "x" * 40])
def test_parse_id_rejects_words_and_shas(tok):
    assert importer.parse_id(tok) is None


@pytest.mark.parametrize("field,want", [
    ("CO-DO backend half", "CO-DO"),
    ("**E-abs** (epic body)", "E-abs"),
    ("FE-BF → FE-BG", "FE-BF"),
    ("CO-LO r9 (T2)", "CO-LO"),
    ("test debt", None),
])
def test_first_id_scans_free_text(field, want):
    pid = importer.first_id(field)
    assert (pid[0] if pid else None) == want


def test_status_tokens_both_languages_and_project_extension():
    assert importer.map_status("[calisiyor]") == "working"
    assert importer.map_status("teslim") == "delivered"
    assert importer.map_status("WORKING") == "working"
    assert importer.map_status("blokede") == "blocked"
    assert importer.map_status("zzz") is None
    assert importer.map_status("zzz", {"zzz": "parked"}) == "parked"


@pytest.mark.parametrize("line,checked,want", [
    ("- [x] `a.md` · ka1 · gold set · closed 2026-11-20 accepted (PR #1 merged)", True,
     ("closed", "2026-11-20")),
    ("- [x] `a.md` · CO-KX · `delivered` — r1 fix · `closed 2026-11-24 rejected`", True,
     ("rejected", "2026-11-24")),
    ("- [ ] `a.md` · me159 · spec · verified — owner part: TEST-user lock step", False,
     ("verified", None)),
    ("- [ ] `a.md` · co-cb · two real defects · delivered", False, ("delivered", None)),
    ("- [ ] `a.md` · n7/4 · `wip` — step 2 measurement holds 42/45", False, ("working", None)),
    ("- [ ] `a.md` · x1 · nothing readable", False, ("unknown", None)),
])
def test_index_status_field_orders(line, checked, want):
    st, _raw, date, _op = importer.index_status(line, checked)
    assert (st, date) == want


def test_index_owner_part_is_kept():
    _s, _r, _d, op = importer.index_status(
        "- [ ] `a.md` · me1 · x · verified — owner part: live check on prod", False)
    assert op == "live check on prod"


def test_spec_assigner_spellings():
    p = importer.parse_spec
    assert p("# t\n**Assigned by:** owner · 2026-12-02 · origin: owner\n")["assigned_raw"] == "owner"
    mid = "# t\n- **Owner:** @mech · **assigned by:** orchestrator, on the owner's choice 2026-12-02"
    assert p(mid)["assigned_raw"].startswith("orchestrator, on the owner")
    assert p("# t\nTier T2 · assigned by @orch · due 2026-10-24\n")["assigned_raw"] == "@orch"
    assert p("# t\nAssigned by the orchestrator 2026-10-27 (owner away). LIMIT: 0\n")[
        "assigned_raw"].startswith("the orchestrator")
    assert p("# t\n**Atayan:** Murat Bey (owner, 2026-11-30)\n")["assigned_raw"].startswith("Murat")
    assert p("# t\nAtama: orchestrator (CO-HP, T2)\n")["assigned_raw"].startswith("orchestrator")
    # `atama` in prose without a colon is NOT an assigner line, nor is colon-less prose
    assert p("# t\nbu atama yapılmadı ve sonra\n")["assigned_raw"] is None
    assert p("# t\n- assigned by default the cache is cold\n")["assigned_raw"] is None
    assert p("# t\n**Assigned by:** <owner|orchestrator|@lane> · <date>\n")["assigned_raw"] is None


@pytest.mark.parametrize("raw,want", [
    ("orchestrator, on the owner's choice 2026-12-02", "owner"),   # the owner decided, relayed
    ("Murat Bey (owner, 2026-11-30)", "owner"),
    ("orchestrator (CO-HP, T2)", "orchestrator"),
    ("@mech", "mech"),
    ("someone", None),
    # the FIRST actor is the assigner; later words are context (field: 8+ wrong "owner" records)
    ("@orchestrator_team (owner away until 2026-10-26)", "orchestrator"),
    ("@orchestrator_x · No bulk live run without owner OK", "orchestrator"),
    ("kullanıcıya göre sıralandı", None),                          # a user is not the owner
    ("<owner|orchestrator|@lane>", None),                          # unfilled template line
    ("@lead", "orchestrator"),                                     # roster: lead IS the orchestrator
    ("boss, 2026-11-02", "owner"),                                 # roster: the owner by name
])
def test_classify_assigner(raw, want):
    assert importer.classify_assigner(raw, orch_ids={"lead"}, owner_ids={"boss"})[0] == want


def test_date_inside_a_file_name_is_read():
    # `\b` never fires after `_` — 491 of 1504 field artifacts lost their date to it
    assert importer.DATE_RE.search("me189_fix_2026-12-01.md").group(1) == "2026-12-01"
    assert importer.DATE_RE.search("x_20261-12-01") is None


@pytest.mark.parametrize("name,kind", [("rvf_co_lo_2026-11-20.md", "review"),
                                       ("rv_gate_x_2026-09-01.md", "review"),
                                       ("rv12_x.md", "review"), ("rvalue_notes.md", "report")])
def test_review_file_names_without_digits(name, kind):
    assert importer.artifact_kind(name) == kind


def test_free_text_words_never_become_ids_or_merge():
    rows = importer.parse_tasks("## Now\n- [ ] Fix the re-run script\n- [ ] Add the re-run button\n"
                                "- [ ] e-mail digest\n- [ ] CO-DO wire it\n")
    assert [r["id"][0] if r["id"] else None for r in rows] == [None, None, None, "CO-DO"]


def test_requests_tag_is_recorded_logs_are_not_proposals():
    board = ("## Requests to @orch\n"
             "- [proposal] add a cache layer — repeated reads cost 2s\n"
             "- 2026-12-01 mc5 DELIVERED: logged here as a running log\n"
             "- Propose: a new export page for the owner\n"
             "- 2026-11-18 [wip] me86 gate Q1 sent\n"
             "## Findings inbox\n- [proposal] not in a requests section\n")
    got = importer.parse_requests(board)
    assert got == [("add a cache layer — repeated reads cost 2s", "recorded"),
                   ("Propose: a new export page for the owner", "inferred")]


# --- the whole board on a synthetic project -------------------------------------------------------

def _w(root: Path, rel: str, text: str):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture()
def project(tmp_path):
    r = tmp_path
    _w(r, ".claude/agents/team-orch.md", "---\nname: orch\n---\nRole: orchestrator — plans\n")
    _w(r, ".claude/agents/team-mech.md", "---\nname: mech\n---\nRole: backend worker\n")
    _w(r, ".claude/project-owner", "boss\n")
    _w(r, "VERSION", "0.0.1\n")
    _w(r, "PLAN.md", "# PLAN\n\n_Current focus: 2026-12-01 — v2_1 parser hardening_\n\n"
       "| id | phase | status | owner | after | gate (done-when) | since |\n|---|---|---|---|---|---|---|\n"
       "| p0 | Bootstrap | done | | - | applied | 2026-10-01 |\n"
       "| v2 | Version two | wip | @boss | p0 | all green | 2026-11-01 |\n"
       "| v2_1 | Parser | wip | mech | - | parser e2e green | 2026-11-20 |\n\n"
       "## Fix log\n| date | fix | phase |\n|---|---|---|\n| 2026-11-25 | tz fix | v2_1 |\n")
    _w(r, "TASKS.md", "# TASKS\n## Now\n### mech\n"
       "- [ ] mc5r2 @mech T2: harden the parser · reports/team/mech/mc5_spec.md\n"
       "- [ ] [calisiyor] **CO-AB r3 (T2) — başlık burada** (@mech) · v2_1 · owner 11-28 «al bunu» ·\n"
       "      done-when: x passes · y measured\n"
       "### orch\n## Review\n"
       "- [ ] mc4 @mech T2: verified (owner part: live check) — evidence: "
       "reports/team/rv/rv9_review_mc4_2026-12-01.md\n"
       "## Next\n- [ ] mc6 @mech T1: the next thing — done-when: z\n"
       "## Discovered\n- <YYYY-MM-DD> — <template placeholder>\n"
       "- 2026-12-01 — exports are slow on big tables (discovered-from: mc5)\n")
    _w(r, "reports/team/README.md", "# index\n> header\n## @mech (prefix `mc`)\n"
       "- [x] `mc3_fix_2026-11-20.md` · mc3 · old fix · closed 2026-11-21 accepted\n"
       "- [ ] `mc5_spec.md` · mc5 · parser spec · wip\n"
       "- [ ] `reports/team/mech/co_ab_fix_2026-11-29.md` · CO-AB · T2 — `delivered` — r3 thing\n"
       "- [ ] `free_text_2026-11-01.md` · free text not an id · wip\n"
       "- [ ] `gone_fix_2026-11-02.md` · mc2 · missing file · delivered\n"
       "## rv/ (review lane)\n"
       "- [ ] `rv9_review_mc4_2026-12-01.md` · rv9 · review of mc4 · delivered\n")
    _w(r, "reports/team/mech/mc3_fix_2026-11-20.md", "# mc3 fix\n")
    _w(r, "reports/team/mech/mc5_spec.md",
       "# mc5 — parser hardening\n\n**Assigned by:** owner · 2026-11-30 · origin: owner\n\n"
       "## Goal\nThe parser drops rows with a BOM; fix it so imports are complete.\n\n"
       "## Comprehension log\n### 2026-12-01 — @mech\nQ1 answered.\n")
    _w(r, "reports/team/mech/mc4_spec.md",   # NOT in the index — found by its file name
       "# mc4\nTier T2 · assigned by @orch · due 2026-12-05\n**origin:** rv8 L2 finding\n")
    _w(r, "reports/team/mech/co_ab_fix_2026-11-29.md", "# CO-AB fix\n")
    _w(r, "reports/team/rv/rv9_review_mc4_2026-12-01.md", "# review\n")
    _w(r, "reports/team/mech/status", "mc5 r2 · working · 2026-12-02 10:00 · on the BOM case\n")
    _w(r, "reports/team/mech/board.md",
       "## Lane mirror\n- mc5 · working\n## Requests to @orch\n"
       "- [proposal] add a cache layer — repeated reads cost 2s\n"
       "- 2026-12-01 mc5 DELIVERED: logged\n")
    return r


@pytest.fixture()
def board(project):
    return importer.build_board(str(project), git_days=0)


def _item(board, iid):
    return next(i for i in board.items if i.id.lower() == iid.lower())


def test_phases_versions_focus_fixlog(board):
    assert board.current_versions == ["v2"]
    v21 = next(p for p in board.phases if p.id == "v2_1")
    assert (v21.version, v21.parent, v21.owners) == ("v2", "v2", ["mech"])
    assert board.current_focus.startswith("2026-12-01 — v2_1")
    assert board.fix_log[0].fix == "tz fix" and board.kit_version == "0.0.1"


def test_people_kinds_and_lane_status(board):
    kinds = {p.id: p.kind for p in board.people}
    assert kinds["boss"] == "owner" and kinds["orch"] == "orchestrator"
    assert kinds["mech"] == "worker" and kinds["rv"] == "human"
    mech = next(p for p in board.people if p.id == "mech")
    assert (mech.now_item, mech.now_state) == ("mc5 r2", "working")


def test_live_item_merges_tasks_index_spec_and_status(board):
    it = _item(board, "mc5")
    assert it.on_board and it.rounds == ["r2"] and it.tier == "T2"
    assert it.status == "working"                     # TASKS `## Now` + the lane's status file
    assert it.assigned_by.value == "owner" and it.assigned_by.confidence == "recorded"
    assert it.assigned_by.source.endswith("mc5_spec.md")
    assert it.summary.startswith("The parser drops rows with a BOM")
    assert ("mech", "comprehension") in {(c.who, c.role) for c in it.contributions}


def test_turkish_token_owner_quote_and_phase(board):
    it = _item(board, "CO-AB")
    assert it.status == "working" and it.phase == "v2_1" and it.title == "başlık burada"
    assert it.assigned_by.value == "owner" and it.assigned_by.confidence == "inferred"
    assert it.done_when.startswith("x passes")
    assert ("mech", "implement") in {(c.who, c.role) for c in it.contributions}


def test_review_credit_and_unindexed_spec_found_by_name(board):
    it = _item(board, "mc4")
    assert it.status == "verified" and it.owner_part == "live check"
    assert ("rv", "review") in {(c.who, c.role) for c in it.contributions}
    # `@orch` IS the orchestrator (roster) — not a lane assigning itself
    assert it.assigned_by.value == "orchestrator" and it.assigned_by.confidence == "recorded"
    assert it.origin == "review_finding" and it.requested_by is None


def test_history_backlog_discovered_and_proposals(board):
    mc3 = _item(board, "mc3")
    assert (mc3.status, mc3.closed_at, mc3.on_board) == ("closed", "2026-11-21", False)
    assert _item(board, "mc6").status == "planned"
    disc = [i for i in board.items if i.origin == "discovered"]
    assert len(disc) == 1 and "exports are slow" in disc[0].title     # placeholder skipped
    props = [i for i in board.items if i.status == "proposed" and i.origin == "self"]
    assert [p.title for p in props] == ["add a cache layer — repeated reads cost 2s"]
    assert props[0].requested_by == "mech"


def test_canonical_header_origin_and_requested_by(project):
    _w(project, "TASKS.md", (project / "TASKS.md").read_text().replace(
        "## Next\n", "## Next\n- [ ] mc7 @mech T1: accepted proposal\n"
                     "- [ ] mc8 @mech T1: from a review\n"))
    _w(project, "reports/team/mech/mc7_spec.md", "# mc7\n**Assigned by:** orchestrator · 2026-12-01 · "
       "origin: self · requested by @mech\n")
    _w(project, "reports/team/mech/mc8_spec.md", "# mc8\n**Assigned by:** orchestrator · 2026-12-01 · "
       "origin: review_finding\n")
    b = importer.build_board(str(project), git_days=0)
    mc7, mc8 = _item(b, "mc7"), _item(b, "mc8")
    assert (mc7.origin, mc7.requested_by, mc7.assigned_by.value) == ("self", "mech", "orchestrator")
    assert mc8.origin == "review_finding"


def test_newest_dated_round_beats_an_older_closed_line(project):
    _w(project, "reports/team/README.md", (project / "reports/team/README.md").read_text() +
       "- [x] `mc9_fix_2026-10-09.md` · mc9 · first round · closed 2026-10-09 accepted\n"
       "- [ ] `mc9_fix_2026-10-12.md` · mc9 · r2 · delivered\n")
    b = importer.build_board(str(project), git_days=0)
    assert _item(b, "mc9").status == "delivered"


def test_same_day_closed_verdict_is_not_reopened_by_a_later_line(project):
    _w(project, "reports/team/README.md", (project / "reports/team/README.md").read_text() +
       "- [x] `mc11_fix_2026-10-14.md` · mc11 · r1 · closed 2026-10-14 rejected\n"
       "- [ ] `mc11_heldout_2026-10-14.md` · mc11 · held-out evidence · delivered\n"
       "- [x] `mc12_fix_2026-09-07.md` · mc12 · r1\n"
       "- [ ] `mc12_notes_2026-09-07.md` · mc12 · notes\n")
    b = importer.build_board(str(project), git_days=0)
    mc11, mc12 = _item(b, "mc11"), _item(b, "mc12")
    assert (mc11.status, mc11.closed_at) == ("rejected", "2026-10-14")
    assert mc12.status == "closed"          # [x] beats a status-less sibling of the same date


def test_free_text_origin_starting_with_a_canonical_word_is_not_canonical(project):
    _w(project, "TASKS.md", (project / "TASKS.md").read_text().replace(
        "## Next\n", "## Next\n- [ ] mc13 @mech T1: a\n- [ ] mc14 @mech T1: b\n"))
    _w(project, "reports/team/mech/mc13_spec.md",
       "# mc13\n**Source:** orchestrator 2026-10-21 (rv8 F1 HIGH)\n")
    _w(project, "reports/team/mech/mc14_spec.md", "# mc14\n**Source:** RVF owner relay\n")
    b = importer.build_board(str(project), git_days=0)
    assert _item(b, "mc13").origin == "review_finding"
    assert _item(b, "mc14").origin == "review_finding"
    _w(project, "TASKS.md", (project / "TASKS.md").read_text().replace(
        "## Next\n", "## Next\n- [ ] mc15 @mech T1: c\n"))
    _w(project, "reports/team/mech/mc15_spec.md",
       "# mc15\n**Source:** orchestrator `/keel-audit` round\n")
    b = importer.build_board(str(project), git_days=0)
    assert _item(b, "mc15").origin == "orchestrator"          # free text still fills a gap


def test_another_items_cited_spec_is_not_this_items_record(project):
    _w(project, "TASKS.md", (project / "TASKS.md").read_text().replace(
        "## Next\n", "## Next\n- [ ] mc10 @mech T0: re-run it · spec reports/team/mech/mc5_spec.md\n"))
    b = importer.build_board(str(project), git_days=0)
    mc10 = _item(b, "mc10")
    assert mc10.assigned_by.source != "reports/team/mech/mc5_spec.md" and mc10.summary is None
    assert [a.kind for a in mc10.artifacts] == ["evidence"]


def test_two_tasks_lines_with_one_id_warn(project):
    _w(project, "TASKS.md", "# TASKS\n## Now\n- [ ] mc1 @mech T1: a\n- [ ] mc1 @mech T1: b\n")
    b = importer.build_board(str(project), git_days=0)
    assert any("share id mc1" in w.message for w in b.warnings)


def test_unreadable_lines_are_counted_never_silent(board):
    assert board.stats.index_lines == 6 and board.stats.index_lines_unparsed == 1
    msgs = " ".join(w.message for w in board.warnings)
    assert "not on disk" in msgs and "no readable item id" in msgs
    assert not any(i.id.lower() == "mc4r" for i in board.items)


def test_review_target_without_its_own_line_is_not_a_ghost_item(project):
    _w(project, "reports/team/README.md",
       (project / "reports/team/README.md").read_text() +
       "- [ ] `rv10_review_zz99_2026-12-01.md` · rv10 · review of an unknown item · delivered\n")
    b = importer.build_board(str(project), git_days=0)
    assert not any(i.id.lower() == "zz99" for i in b.items)


def test_schema_file_in_sync_and_json_round_trip(board):
    on_disk = json.loads((PKG / "board.schema.json").read_text(encoding="utf-8"))
    assert on_disk == json.loads(json.dumps(models.Board.model_json_schema())), \
        "run: python3 .claude/keel_board/board.py --schema"
    again = models.Board.model_validate_json(board.model_dump_json())
    assert again == board


def test_config_extends_status_map_and_rejects_bad_targets(project):
    _w(project, ".claude/keel-board.json",
       json.dumps({"lang": "tr", "status_map": {"pişiyor": "working", "x": "nonsense"}}))
    cfg = importer.load_config(str(project))
    assert cfg["lang"] == "tr" and cfg["status_map"] == {"pişiyor": "working"}
    _w(project, ".claude/keel-board.json", "{not json")
    assert "_error" in importer.load_config(str(project))


# --- the local server -----------------------------------------------------------------------------

def test_safe_md_path(project, tmp_path_factory):
    ok = server.safe_md_path(str(project), "reports/team/mech/mc5_spec.md")
    assert ok and ok.endswith("mc5_spec.md")
    _w(project, "reports/team/mech/secrets.md", "x")
    _w(project, "docs/.hidden/a.md", "x")
    outside = tmp_path_factory.mktemp("outside")
    _w(outside, "leak.md", "secret")
    os.symlink(outside / "leak.md", project / "reports" / "team" / "link.md")
    _w(project, "docs/inner.md", "x")
    os.symlink(project / "docs" / "inner.md", project / "reports" / "team" / "inlink.md")
    for d, f in [("credentials", "aws.md"), ("docs", "passwords.md"), ("docs", "tokens.md"),
                 ("docs", "api_keys.md")]:
        _w(project, "%s/%s" % (d, f), "x")
    for bad in ["../x.md", "/etc/passwd", "reports/team/mech/status", ".env",
                "reports/team/mech/secrets.md", "docs/.hidden/a.md", "reports/team/link.md",
                "reports/team/inlink.md",            # in-repo symlink: still not the file asked for
                "credentials/aws.md", "docs/passwords.md", "docs/tokens.md", "docs/api_keys.md",
                "reports/team/../../x.md", "", "reports/team/mech/none.md"]:
        assert server.safe_md_path(str(project), bad) is None, bad
    for d, f in [("docs", "token-budget.md"), ("docs", "private-beta-plan.md"),
                 ("docs", "key-decisions.md"), ("reports", "erratum_token_jaccard.md")]:
        _w(project, "%s/%s" % (d, f), "x")
        assert server.safe_md_path(str(project), "%s/%s" % (d, f)), f   # ordinary names stay readable
    for f in ["aws_credentials.md", "secrets.prod.md", "private_keys.md", "aws_prod_credentials.md",
              "credentials_aws.md", "github_api_token.md", "db_password_reset.md",
              "secret_notes.md", "prod_secrets_list.md", "my.env.local.md", "api-token.md"]:
        _w(project, "docs/" + f, "x")
        assert server.safe_md_path(str(project), "docs/" + f) is None, f


@pytest.fixture()
def live(project, tmp_path):
    snap = tmp_path / "snap.json"
    snap.write_text(importer.build_board(str(project), git_days=0).model_dump_json())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = server.make_handler(str(project), server.SnapshotCache(str(snap)),
                                                    port, "en")
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield port, snap
    httpd.shutdown()
    httpd.server_close()


def _get(port, path, host=None, method="GET"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, headers={"Host": host or "127.0.0.1:%d" % port})
    r = c.getresponse()
    return r.status, r.read()


def test_server_routes_and_refusals(live):
    port, snap = live
    st, body = _get(port, "/api/board")
    assert st == 200 and json.loads(body)["project"]
    assert _get(port, "/")[0] == 200
    assert _get(port, "/api/file?path=reports/team/mech/mc5_spec.md")[0] == 200
    assert _get(port, "/api/file?path=../../etc/passwd")[0] == 404
    assert _get(port, "/api/board", host="evil.example:%d" % port)[0] == 403   # DNS rebinding
    assert _get(port, "/api/board", host="localhost.evil.example")[0] == 403
    assert _get(port, "/api/board", host="localhost:9000")[0] == 200   # an editor's port forward
    assert _get(port, "/api/board", method="POST")[0] == 405


def test_busy_port_is_a_message_not_a_traceback(project, tmp_path, capsys):
    snap = tmp_path / "s.json"
    snap.write_text(importer.build_board(str(project), git_days=0).model_dump_json())
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        assert server.serve(str(project), s.getsockname()[1], str(snap), "en") == 1
    finally:
        s.close()
    assert "cannot listen" in capsys.readouterr().out


def test_refresh_makes_the_snapshot_dir_self_ignoring(project):
    board_cli = importlib.import_module("board")
    assert board_cli.main(["--root", str(project), "--refresh", "--git-days", "0"]) == 0
    assert (project / ".keel" / "board.json").exists()
    assert "*" in (project / ".keel" / ".gitignore").read_text()


def test_server_serves_the_snapshot_and_never_rebuilds(live, project):
    port, snap = live
    _w(project, "TASKS.md", "# TASKS\n## Now\n- [ ] zz1 @mech T0: brand new\n")
    body = json.loads(_get(port, "/api/board")[1])
    assert not any(i["id"] == "zz1" for i in body["items"])   # on demand only (/keel-board)
    snap.unlink()
    st, body = _get(port, "/api/board")
    assert st == 500 and b"/keel-board" in body

"""Regression matrix for `.claude/context-cost.py` — the per-agent token-cost instrument (rules §10.37).

WHY THIS FILE EXISTS. The felt problem "memory files are too long, every agent reloads them" was
measured on two agent-team projects (2026-12-02): memory was ~11% of the context each call
re-reads; the working context was the cost. A decision of that size rests on the instrument, so
the instrument's traps are pinned here: Claude Code logs one assistant response once PER CONTENT
BLOCK with the SAME usage (summing lines overcounts), a baseline is the first call after a start OR
a compaction, sessions are attributed through the kit's identity map, and the 1-hour cache write
is priced differently from the 5-minute one.

KIT-OWNED FILE (`/keel-update` TOOLING exception, `tests/unit/test_keel_*.py`).
Run: `make test` or `pytest tests/unit/test_keel_context_cost.py -v`.
"""

import importlib.util
import json

import pytest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / ".claude" / "context-cost.py"

spec = importlib.util.spec_from_file_location("context_cost", SCRIPT)
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


def _call(mid, ts, read, write=0, inp=1, out=10, w1h=0):
    usage = {"input_tokens": inp, "cache_read_input_tokens": read,
             "cache_creation_input_tokens": write, "output_tokens": out}
    if w1h:
        usage["cache_creation"] = {"ephemeral_1h_input_tokens": w1h, "ephemeral_5m_input_tokens": write - w1h}
    return {"type": "assistant", "timestamp": ts, "message": {"id": mid, "usage": usage}}


def _boundary(ts):
    return {"type": "system", "subtype": "compact_boundary", "timestamp": ts}


def _instructions(chars):
    return {"type": "attachment", "attachment": {"type": "instructions",
                                                  "files": [{"path": "CLAUDE.md", "content": "x" * chars}]}}


def _world(tmp_path, sessions, identities=""):
    root = tmp_path / "proj"
    (root / ".claude").mkdir(parents=True)
    (root / "CLAUDE.md").write_text("@LESSONS.md\n")
    (root / "LESSONS.md").write_text("y" * 400)
    if identities:
        (root / ".claude" / "agent-team-sessions").write_text(identities)
    tdir = tmp_path / "transcripts"
    tdir.mkdir()
    for sid, lines in sessions.items():
        (tdir / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return root, tdir


def test_duplicate_message_lines_count_once(tmp_path):
    """One response, three content blocks → three lines with the same id and usage: one call."""
    line = _call("m1", "2026-12-01T10:00:00Z", read=100_000)
    s_root, tdir = _world(tmp_path, {"s1": [line, line, line]})
    s = cc.scan_session(str(tdir / "s1.jsonl"), None, None)
    assert s["calls"] == 1 and s["read"] == 100_000


def test_baseline_is_first_call_after_start_and_after_each_compaction(tmp_path):
    lines = [_call("a", "2026-12-01T10:00:00Z", 50_000), _call("b", "2026-12-01T10:01:00Z", 90_000),
             _boundary("2026-12-01T10:02:00Z"),
             _call("c", "2026-12-01T10:03:00Z", 60_000), _call("d", "2026-12-01T10:04:00Z", 120_000)]
    _, tdir = _world(tmp_path, {"s1": lines})
    s = cc.scan_session(str(tdir / "s1.jsonl"), None, None)
    assert s["compactions"] == 1
    assert [b - 1 for b in s["baselines"]] == [50_000, 60_000]  # +1 = the uncached input token


def test_sessions_are_attributed_through_the_identity_map(tmp_path):
    root, tdir = _world(tmp_path, {
        "sid-worker": [_call("w", "2026-12-01T10:00:00Z", 200_000)],
        "sid-solo": [_call("x", "2026-12-01T10:00:00Z", 100_000)],
    }, identities="sid-worker frontend 2026-12-01\n")
    text, head = cc.report(str(root), str(tdir), None, None)
    assert "| frontend | 1 | 1 |" in text
    assert "| (no identity) | 1 | 1 |" in text
    assert head.startswith("2 calls")


def test_one_hour_cache_writes_are_priced_higher_than_five_minute_ones(tmp_path):
    _, tdir = _world(tmp_path, {
        "s5": [_call("a", "2026-12-01T10:00:00Z", 0, write=1000)],
        "s1h": [_call("b", "2026-12-01T10:00:00Z", 0, write=1000, w1h=1000)],
    })
    five = cc.merge([cc.scan_session(str(tdir / "s5.jsonl"), None, None)])
    hour = cc.merge([cc.scan_session(str(tdir / "s1h.jsonl"), None, None)])
    assert cc.weighted(hour)[0]["cache write"] > cc.weighted(five)[0]["cache write"]


def test_date_window_filters_calls(tmp_path):
    lines = [_call("old", "2026-11-01T10:00:00Z", 10_000), _call("new", "2026-12-01T10:00:00Z", 20_000)]
    _, tdir = _world(tmp_path, {"s1": lines})
    s = cc.scan_session(str(tdir / "s1.jsonl"), "2026-11-15", None)
    assert s["calls"] == 1 and s["read"] == 20_000


def test_memory_is_measured_from_the_transcript_and_falls_back_to_disk_honestly(tmp_path):
    root, tdir = _world(tmp_path, {"s1": [_instructions(4000), _call("a", "2026-12-01T10:00:00Z", 100_000)]})
    text, _ = cc.report(str(root), str(tdir), None, None)
    assert "4,000 chars" in text and "measured" in text
    root2, tdir2 = _world(tmp_path / "b", {"s1": [_call("a", "2026-12-01T10:00:00Z", 100_000)]})
    text2, _ = cc.report(str(root2), str(tdir2), None, None)
    assert "fallback" in text2 and f"{len('@LESSONS.md') + 1 + 400:,} chars" in text2


def test_empty_window_says_instrument_question_not_zero_cost(tmp_path):
    root, tdir = _world(tmp_path, {"s1": [_call("a", "2026-12-01T10:00:00Z", 100_000)]})
    text, head = cc.report(str(root), str(tdir), "2027-01-01", None)
    assert head is None and "instrument question" in text


def test_main_writes_the_report_and_rejects_bad_dates(tmp_path, capsys):
    root, tdir = _world(tmp_path, {"s1": [_call("a", "2026-12-01T10:00:00Z", 100_000)]})
    out = tmp_path / "r.md"
    assert cc.main(["--root", str(root), "--transcripts", str(tdir), "--out", str(out)]) == 0
    assert out.read_text().startswith("# Context cost")
    try:
        cc.main(["--root", str(root), "--transcripts", str(tdir), "--since", "12/01/2026"])
        raise AssertionError("bad date accepted")
    except SystemExit as e:
        assert e.code == 2


def test_transcript_folder_name_matches_claude_codes_slug(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert cc.transcript_dir("/home/u/My_proj.v2").endswith("/.claude/projects/-home-u-My-proj-v2")


# --- regressions from the independent review of 2026-12-02 (each one reproduced on real transcripts) ---

def test_window_starting_mid_session_reports_instead_of_crashing(tmp_path, monkeypatch):
    """B1: `--since today` on a session begun yesterday has calls but NO baseline — median([]) crashed.
    Days are LOCAL, so the zone is pinned (UTC+14 moved the first call into the window)."""
    import time
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    lines = [_call("a", "2026-11-30T10:00:00Z", 50_000), _call("b", "2026-12-01T12:00:00Z", 90_000)]
    root, tdir = _world(tmp_path, {"s1": lines}, identities="s1 frontend 2026-11-30\n")
    text, head = cc.report(str(root), str(tdir), "2026-12-01", None)
    assert head and "no session STARTED or compacted inside this window" in text
    assert "| frontend | 1 | 1 | 90k | 90k | n/a |" in text


def test_a_changed_instructions_attachment_is_a_delta_not_the_whole_set(tmp_path):
    """B2: a resumed session logs only the EDITED file with changed:true — it must merge, not replace."""
    full = {"type": "attachment", "attachment": {"type": "instructions", "files": [
        {"path": "CLAUDE.md", "content": "a" * 1000}, {"path": "rules.md", "content": "b" * 3000}]}}
    delta = {"type": "attachment", "attachment": {"type": "instructions", "changed": True,
                                                  "files": [{"path": "rules.md", "content": "b" * 3500}]}}
    _, tdir = _world(tmp_path, {"s1": [full, _call("a", "2026-12-01T10:00:00Z", 100_000), delta]})
    assert cc.scan_session(str(tdir / "s1.jsonl"), None, None)["instr_chars"] == 4500


def test_a_replayed_compact_boundary_counts_once(tmp_path):
    """B3: resume/fork re-appends boundary lines with the same uuid (+35% compactions on one project)."""
    b = dict(_boundary("2026-12-01T10:02:00Z"), uuid="u1")
    lines = [_call("a", "2026-12-01T10:00:00Z", 50_000), b, _call("c", "2026-12-01T10:03:00Z", 60_000), b]
    _, tdir = _world(tmp_path, {"s1": lines})
    assert cc.scan_session(str(tdir / "s1.jsonl"), None, None)["compactions"] == 1


def test_sub_agent_runs_are_counted_and_attributed_to_their_parent_agent(tmp_path):
    """B4: `<sid>/subagents/*.jsonl` bills to the same account (11-20% of weighted cost in the field)."""
    root, tdir = _world(tmp_path, {"sid-w": [_call("w", "2026-12-01T10:00:00Z", 200_000)]},
                        identities="sid-w frontend 2026-12-01\n")
    (tdir / "sid-w" / "subagents").mkdir(parents=True)
    (tdir / "sid-w" / "subagents" / "agent-x.jsonl").write_text(
        json.dumps(_call("s", "2026-12-01T10:01:00Z", 30_000)) + "\n")
    text, head = cc.report(str(root), str(tdir), None, None)
    assert "| frontend ↳ sub-agents | 1 | 1 | 30k |" in text
    assert head.startswith("1 calls (+1 sub-agent) · mean context 200k")  # mean = main sessions only


def test_synthetic_zero_usage_lines_are_not_calls(tmp_path):
    syn = _call("z", "2026-12-01T10:00:00Z", 0, inp=0, out=0)
    syn["message"]["model"] = "<synthetic>"
    _, tdir = _world(tmp_path, {"s1": [syn, _call("a", "2026-12-01T10:01:00Z", 80_000)]})
    s = cc.scan_session(str(tdir / "s1.jsonl"), None, None)
    assert s["calls"] == 1 and [b - 1 for b in s["baselines"]] == [80_000]


def test_identity_first_line_wins_like_the_hooks(tmp_path):
    root, _ = _world(tmp_path, {}, identities="sid1 frontend 2026-12-01\nsid1 review 2026-12-02\n")
    assert cc.identity_map(str(root))["sid1"] == "frontend"


def test_workflow_sub_agents_count_and_a_sub_agent_only_window_is_not_empty(tmp_path):
    root, tdir = _world(tmp_path, {"sid": [_call("m", "2026-11-01T10:00:00Z", 100_000)]})
    wf = tdir / "sid" / "subagents" / "workflows" / "wf_1"
    wf.mkdir(parents=True)
    (wf / "agent-a.jsonl").write_text(json.dumps(_call("w", "2026-12-01T10:00:00Z", 20_000)) + "\n")
    (wf / "journal.jsonl").write_text(json.dumps(_call("j", "2026-12-01T10:00:00Z", 99_000)) + "\n")
    text, head = cc.report(str(root), str(tdir), "2026-11-15", None)
    assert head == "0 main-session calls (+1 sub-agent)" and "Only sub-agent calls" in text


# ---------------------------------------------------------------- speed (wall clock)
def _ts(sec):
    from datetime import datetime, timedelta, timezone
    return (datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc) + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")


def _asst(sec, tool_id=None, name="Bash", mid=None):
    content = [{"type": "tool_use", "id": tool_id, "name": name}] if tool_id else [{"type": "text", "text": "x"}]
    return {"type": "assistant", "timestamp": _ts(sec), "message": {"id": mid or "m%d" % sec, "content": content}}


def _result(sec, tool_id):
    return {"type": "user", "timestamp": _ts(sec), "toolUseResult": {},
            "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id}]}}


def _prompt(sec, kind="human"):
    return {"type": "user", "timestamp": _ts(sec), "origin": {"kind": kind},
            "message": {"content": "do the thing" if kind == "human" else "<task-notification>"}}


SPEED_SESSION = [
    _prompt(0),                    # the human asks
    _asst(5, tool_id="t1"),        # model 5s, calls Bash
    _result(65, "t1"),             # Bash 60s
    _asst(70),                     # model 5s → reply; response = 70s
    _prompt(370),                  # waited 300s for the human
    _asst(372),                    # model 2s; response = 2s
    _prompt(1000, kind="peer"),    # waited 628s for a wake (not active)
    _asst(1003),                   # model 3s
    _asst(2203),                   # 20 min gap ending in an assistant line → idle, not model
]


def test_speed_attributes_each_gap_to_the_line_that_ends_it(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in SPEED_SESSION) + "\n")
    sp = cc.scan_speed(str(p), None, None)
    assert sp["model"] == 15 and sp["tool"] == 60
    assert sp["tools"]["Bash"] == 60 and sp["tool_calls"]["Bash"] == 1
    assert sp["human_wait"] == 300 and sp["wake_wait"] == 628 and sp["idle"] == 1200
    assert sp["prompts"] == 2 and sorted(sp["responses"]) == [2, 70]


def test_speed_section_keeps_sub_agents_beside_the_parent_and_names_unmeasured_rounds(tmp_path):
    root, tdir = _world(tmp_path, {"s1": SPEED_SESSION + [_call("u1", _ts(5), read=1000)]})
    sub = tdir / "s1" / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-x.jsonl").write_text("\n".join(json.dumps(x) for x in [
        _prompt(10), _asst(20, tool_id="t9", name="Read"), _result(30, "t9")]) + "\n")
    text, head = cc.report(str(root), str(tdir), None, None)
    assert "| (no identity) | 1m | 20% | 80% | Bash 1m |" in text  # 15s model + 60s tool, sub-agent NOT added
    assert "| (no identity) ↳ sub-agents | 20s |" in text
    assert "Rework rounds per item:** not measured" in text
    assert "no test receipts here" in text
    assert "active 1m (model 20% · tools 80%)" in head


def test_speed_reads_make_test_receipts(tmp_path):
    import subprocess
    root, tdir = _world(tmp_path, {"s1": [_call("u1", "2026-12-01T10:00:00Z", read=1000)]})
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    store = root / ".git" / "keel" / "test-receipts"
    store.mkdir(parents=True)
    for i, (rc, passed, dur) in enumerate([(0, 5, 120.0), (1, 4, 60.0)]):
        (store / ("run-2026-12-01T10000%d.json" % i)).write_text(json.dumps({
            "kind": "run", "created": "2026-12-01T10:00:0%dZ" % i, "rc": rc, "passed": passed,
            "failed": 0 if rc == 0 else 1, "errors": 0, "duration_s": dur, "by": "lane-a"}))
    (store / "run-2026-12-01T100000.reads.json").write_text("{}")  # sidecar, not a run
    tr = cc.test_receipts(str(root), None, None)
    assert tr["runs"] == 2 and tr["green"] == 1 and tr["total_s"] == 180 and tr["by"] == {"lane-a": 2}


def test_a_question_to_the_human_is_waiting_not_tool_time(tmp_path):
    p = tmp_path / "q.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in [
        _prompt(0), _asst(4, tool_id="q1", name="AskUserQuestion"), _result(3604, "q1"), _asst(3610)]) + "\n")
    sp = cc.scan_speed(str(p), None, None)
    assert sp["tool"] == 0 and "AskUserQuestion" not in sp["tools"]
    assert sp["human_wait"] == 3600 and sp["model"] == 10
    assert sp["tool_calls"]["AskUserQuestion"] == 1


def _user(sec, text, **extra):
    o = {"type": "user", "timestamp": _ts(sec), "message": {"content": text}}
    o.update(extra)
    return o


def _speed(tmp_path, lines):
    p = tmp_path / "x.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return cc.scan_speed(str(p), None, None)


def test_a_backdated_compaction_summary_is_a_boundary_not_a_prompt(tmp_path):
    # field: summaries stamped hours BEFORE the line above them made 66 h "responses"
    sp = _speed(tmp_path, [
        _prompt(0), _asst(10),
        _user(7200, "/compact", origin={"kind": "human"}),           # the human compacts at 2 h
        _user(-3600, "This session is being continued...", isCompactSummary=True),
        _asst(7205), _asst(7210)])
    assert sp["prompts"] == 2 and sp["responses"] == [10]  # /compact gets no reply before the boundary
    assert sp["model"] == 15  # no gap into or out of the backdated summary
    assert sp["human_wait"] == 3600 and sp["idle"] == 7190 - 3600  # a wait is capped at 1 h


def test_injected_meta_lines_do_not_end_a_turn_and_interrupts_are_no_prompts(tmp_path):
    sp = _speed(tmp_path, [
        _prompt(0, kind="human"),
        _user(1, "Base directory for this skill: ...", isMeta=True),  # a slash command's body
        _asst(30),
        _user(40, "[Request interrupted by user]"),
        _user(100, "<command-name>/model</command-name>"),
        _asst(101)])
    assert sp["prompts"] == 1 and sp["responses"] == [30]
    assert sp["human_wait"] == 60 and sp["idle"] == 1 + 10


def test_answer_time_is_not_response_time_and_monitor_is_waiting(tmp_path):
    sp = _speed(tmp_path, [
        _prompt(0), _asst(5, tool_id="q", name="AskUserQuestion"), _result(605, "q"),
        _asst(610, tool_id="m", name="Monitor"), _result(910, "m"), _asst(915)])
    assert sp["responses"] == [15]  # 915 s minus the 600 s answering and the 300 s in Monitor
    assert sp["tool"] == 0 and sp["wake_wait"] == 300


def test_replayed_lines_count_once_and_no_prompts_says_so(tmp_path):
    a = dict(_asst(10), uuid="u1")
    sp = _speed(tmp_path, [dict(_prompt(0), uuid="u0"), a, dict(_prompt(0), uuid="u0"), a])
    assert sp["prompts"] == 1 and sp["model"] == 10
    root, tdir = _world(tmp_path, {"s1": [_prompt(0, kind="peer"), _asst(5), _call("c1", _ts(5), read=10)]})
    _, head = cc.report(str(root), str(tdir), None, None)
    assert head.endswith("no human prompts")


def test_the_clock_never_runs_backwards(tmp_path):
    # any backdated line (not only a summary) adds 0 — the next gap is measured from the latest time
    sp = _speed(tmp_path, [_prompt(0), _asst(100), _user(50, "x", isMeta=True), _asst(110)])
    assert sp["model"] == 110 and sp["idle"] == 0


def test_round_two_shapes_land_in_the_right_bucket(tmp_path):
    sp = _speed(tmp_path, [
        _prompt(0), _asst(10),
        # a cron wake 2 h later: a wake, and it ends the human's turn (no 2 h "response")
        _user(7210, "scheduled check", isMeta=True, wakeupSource="schedule_wakeup", turnOrigin="scheduled"),
        _asst(7215),
        # the human types /compact after thinking 60 s: the caveat line carries that wait
        _user(7275, "<local-command-caveat>...</local-command-caveat>", isMeta=True),
        _user(7276, "<command-name>/compact</command-name>"),
        # an older IDE prompt: a tag block first, then the real prompt
        {"type": "user", "timestamp": _ts(7400), "message": {"content": [
            {"type": "text", "text": "<ide_opened_file>a.py</ide_opened_file>"},
            {"type": "text", "text": "fix the bug"}]}},
        _asst(7410)])
    assert sp["wake_wait"] == 3600 and sp["idle"] == 7200 - 3600  # the wait is capped at 1 h
    assert sp["prompts"] == 2 and sorted(sp["responses"]) == [10, 10]
    assert sp["human_wait"] == 60 + 1 + 124


def test_a_prompt_typed_while_the_agent_works_is_counted(tmp_path):
    queued = {"type": "attachment", "timestamp": _ts(50), "origin": {"kind": "human"},
              "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": "also do y"}}
    queued["uuid"] = "q1"
    sp = _speed(tmp_path, [_prompt(0), _asst(5, tool_id="b"), queued, queued, _result(60, "b"), _asst(70)])
    assert sp["prompts"] == 2  # the replayed copy counts once and sorted(sp["responses"]) == [5, 20]
    assert sp["tool"] == 55 and sp["model"] == 15 and sp["human_wait"] == 0


def test_a_parked_session_is_idle_not_waiting_for_days(tmp_path):
    # field: lanes parked for ~5 days booked ~116 h "waiting for the human" on their next prompt
    day = 86400
    sp = _speed(tmp_path, [
        _prompt(0), _asst(5),
        _prompt(5 * day),            # the human comes back five days later
        _asst(5 * day + 3),
        _prompt(6 * day, kind="peer"),  # a wake a day later
        _asst(6 * day + 2)])
    assert sp["human_wait"] == 3600 and sp["wake_wait"] == 3600
    assert sp["idle"] == (5 * day - 5 - 3600) + (day - 3 - 3600)
    assert sp["model"] == 10 and sp["responses"] == [5, 3]


def _bash(sec, tool_id, command):
    o = _asst(sec, tool_id=tool_id)
    o["message"]["content"][0]["input"] = {"command": command}
    return o


@pytest.mark.parametrize("command,gated", [
    ("git push origin main", True),
    ("git add x && git commit -qm m && git push -q origin main && git status", True),
    ("GIT_SSH_COMMAND=ssh git push", True),
    ("git status; git log -1", False),
    ("git pushd-like-tool", False),   # a prefix match must end at a word boundary
    ("echo 'git push is gated'", False),
    ("git commit -m 'a; git push'", False),        # review: quoted text is never a command
    ("echo \"x; git push\"", False),
    ("git push-foo", False),
    ("sudo git push", True),                      # wrappers are seen through
    ("time nohup git push origin main", True),
    ("cd repo && (git push)", True),
    ("git\tpush origin", True),
    ("git push&", True),                          # round 2: a lone & and a redirect end the prefix
    ("git push>log 2>&1", True),
])
def test_an_ask_rule_bash_call_is_waiting_for_approval_not_tool_time(tmp_path, command, gated):
    # field: one `git add … && git push` waited 2 h for the owner and read as 2 h of Bash
    root = tmp_path / "proj"
    (root / ".claude").mkdir(parents=True)
    (root / ".claude" / "settings.json").write_text(json.dumps(
        {"permissions": {"ask": ["Bash(git push:*)", "Read(./x)"]}}))
    rules = cc.ask_rules(str(root))
    assert rules == [("git push", True)]
    p = tmp_path / "a.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in [
        _prompt(0), _bash(5, "b1", command), _result(905, "b1"), _asst(910)]) + "\n")
    sp = cc.scan_speed(str(p), None, None, rules)
    if gated:
        assert sp["approval_wait"] == 900 and sp["approval_calls"] == 1 and sp["tool"] == 0
        assert sp["responses"] == [10]  # the owner deciding is not the agent's response time
    else:
        assert sp["approval_wait"] == 0 and sp["tool"] == 900 and sp["tools"]["Bash"] == 900
    assert sp["tool_calls"]["Bash"] == 1


def test_the_report_shows_approval_waits_in_their_own_column(tmp_path):
    root, tdir = _world(tmp_path, {"s1": [_call("u1", _ts(1), read=1000), _prompt(0),
                                          _bash(5, "b1", "git push"), _result(605, "b1"), _asst(610)]})
    (root / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash(git push:*)"]}}))
    text, _ = cc.report(str(root), str(tdir), None, None)
    assert "waiting for approval" in text and "| 10m (1×) |" in text
    assert "**Waiting for approval:** 1 Bash call(s)" in text


def test_the_transcripts_are_looked_for_in_the_config_folder_this_window_uses(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "other"))
    default = tmp_path / ".claude" / "projects" / "-p"
    default.mkdir(parents=True)
    assert cc.transcript_dir("/p") == str(default)              # not in the configured folder: fall back
    own = tmp_path / "other" / "projects" / "-p"
    own.mkdir(parents=True)
    assert cc.transcript_dir("/p") == str(own)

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


def test_transcript_folder_name_matches_claude_codes_slug():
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

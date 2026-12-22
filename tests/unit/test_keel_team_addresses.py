"""Regression matrix for the agent-team address resolver — rules.md §10.42.

WHY THIS FILE EXISTS. A session's NAME is process-local (`~/.claude/sessions/<PID>.json`, keyed by
pid) and silently reverts on every window/process recreation; the IDENTITY lives on disk keyed by
session-id and survives. Confusing the two cost a live team a broadcast re-identify and nearly a
double-assigned lane (2026-08-19), and its rarer sibling — one session-id driven from TWO windows —
is the silent-clobber shape §10.42 exists to prevent. On 2026-09-03 that sibling turned out to be
the NORMAL case: every reconnect (sleep, tunnel, a second machine) resumes the SAME session id in a
NEW process, so twins accumulate on their own. The first port picked the live twin by `attached`,
which is computed per VS Code BUILD and read True for 11 of 11 processes (2026-09-06); the right
axis is START TIME — the newest process is live, older ones are lossless leftovers. The resolver's core is pure, so this matrix feeds it
fixtures directly. Backported from a live team project (`scripts/team_addresses.py`, 2026-08-24).

KIT-OWNED FILE (`/keel-update` TOOLING exception, `tests/unit/test_keel_*.py`).
"""

import json
import re
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "team_addresses", REPO / ".claude" / "team-addresses.py")
ta = importlib.util.module_from_spec(_spec)
sys.modules["team_addresses"] = ta
_spec.loader.exec_module(ta)

CWD = "/repo"


def rec(sid, name, pid, cwd=CWD):
    return {"sessionId": sid, "name": name, "pid": pid, "cwd": cwd}


def alive(*pids):
    live = set(pids)
    return lambda p: p in live


# --------------------------------------------------------------------------
# resolve() — the pure core
# --------------------------------------------------------------------------

def test_healthy_lane_is_ok():
    rows, unreg = ta.resolve([("s1", "frontend")], [rec("s1", "frontend", 11)], alive(11), CWD)
    assert rows == [{"agent": "frontend", "sid": "s1", "name": "frontend", "pid": 11,
                     "status": "OK", "cwd": CWD, "windows": 1, "attached": None,
                     "leftover": None, "started": None}]
    assert unreg == []


def test_closed_window_is_no_process():
    rows, _ = ta.resolve([("s1", "frontend")], [rec("s1", "frontend", 11)], alive(), CWD)
    assert rows[0]["status"] == "NO_PROCESS"


def test_reverted_name_is_a_mismatch_not_a_death():
    """The 2026-08-19 incident: identity intact, display name reset by a client restart."""
    rows, _ = ta.resolve([("s1", "frontend")], [rec("s1", "my-app-3f", 11)], alive(11), CWD)
    assert rows[0]["status"] == "NAME_MISMATCH"
    assert rows[0]["name"] == "my-app-3f", "the row must carry where messages actually go"


def test_two_windows_on_one_session_id_are_flagged():
    rows, _ = ta.resolve([("s1", "frontend")],
                         [rec("s1", "frontend", 11), rec("s1", "frontend", 12)],
                         alive(11, 12), CWD)
    assert all(r["windows"] == 2 for r in rows)


def test_unregistered_live_session_in_this_repo_is_surfaced():
    _, unreg = ta.resolve([("s1", "frontend")],
                          [rec("s1", "frontend", 11), rec("s9", "stray", 99)],
                          alive(11, 99), CWD)
    assert len(unreg) == 1 and unreg[0]["sessionId"] == "s9"


def test_live_session_in_another_repo_is_not_our_business():
    _, unreg = ta.resolve([], [rec("s9", "other", 99, cwd="/elsewhere")], alive(99), CWD)
    assert unreg == []


def test_attachment_is_carried_per_pid():
    rows, _ = ta.resolve([("s1", "frontend")],
                         [rec("s1", "frontend", 11), rec("s1", "my-app-ea", 12)],
                         alive(11, 12), CWD, attached={11: False, 12: True})
    assert {r["pid"]: r["attached"] for r in rows} == {11: False, 12: True}


# --------------------------------------------------------------------------
# attachment() — the two-machine axis
# --------------------------------------------------------------------------

def test_attachment_maps_build_signal_onto_pids():
    """Two VS Code builds alive: only the one with a connected client counts as attached."""
    res = ta.attachment({302033: "08d4889f", 1442911: "fc3def67", 777: None},
                        {"08d4889f": False, "fc3def67": True})
    assert res == {302033: False, 1442911: True, 777: None}


def test_attachment_never_guesses_when_signal_is_missing():
    """A build we could not measure (ss unavailable, foreign tree) stays None, never False."""
    assert ta.attachment({11: "abc"}, {}) == {11: None}


# --------------------------------------------------------------------------
# self_line() — the SELF check at SessionStart
# --------------------------------------------------------------------------

def test_self_check_names_the_rename_when_own_address_diverged():
    """The 2026-09-03 case, seen from inside: identity @frontend, address 'my-app-ea'."""
    lines = ta.self_line({"sessionId": "s1", "name": "my-app-ea"}, [("s1", "frontend")])
    assert len(lines) == 1
    assert "THIS window is @frontend" in lines[0] and "/rename frontend" in lines[0]


def test_self_check_silent_when_address_matches():
    assert ta.self_line({"sessionId": "s1", "name": "frontend"}, [("s1", "frontend")]) == []


def test_self_check_silent_when_not_a_registered_identity():
    assert ta.self_line({"sessionId": "s-solo", "name": "repo-1a"}, [("s1", "frontend")]) == []
    assert ta.self_line(None, [("s1", "frontend")]) == []


# --------------------------------------------------------------------------
# format_hook() — what SessionStart injects
# --------------------------------------------------------------------------

def _hook(registry, records, live_pids, attached=None, started=None):
    rows, unreg = ta.resolve(registry, records, alive(*live_pids), CWD, attached, started)
    return ta.format_hook(rows, unreg)


def test_healthy_team_is_one_line():
    lines = _hook([("s1", "frontend"), ("s2", "orchestrator")],
                  [rec("s1", "frontend", 11), rec("s2", "orchestrator", 12)], (11, 12))
    assert len(lines) == 1 and "address=identity (2 live)" in lines[0]


def test_stale_dead_row_beside_a_live_one_is_not_a_warning():
    """Per-identity aggregation: an old dead registry row for a lane that IS reachable stays quiet
    (per-row warning was the original's first-draft bug — a false flag at every session start)."""
    lines = _hook([("s-old", "provider"), ("s-new", "provider")],
                  [rec("s-new", "provider", 21)], (21,))
    assert len(lines) == 1 and "provider" in lines[0]


def test_mismatch_names_the_rename_fix():
    lines = _hook([("s1", "frontend")], [rec("s1", "my-app-3f", 11)], (11,))
    joined = "\n".join(lines)
    assert "ADDRESS ≠ IDENTITY" in joined and "/rename frontend" in joined


def test_double_window_without_signal_warns_clobber():
    lines = _hook([("s1", "frontend")],
                  [rec("s1", "frontend", 11), rec("s1", "frontend", 12)], (11, 12))
    assert any("2 WINDOWS" in l for l in lines)


def test_the_newest_process_of_a_session_id_is_live_and_the_older_are_leftovers():
    """Owner 2026-09-06, measured the same day: a reconnect respawns the SAME session-id in a NEW
    process, so the LIVE twin is the newest by START TIME. `attached` is deliberately set to the
    OPPOSITE of the verdict here — it must not be able to change the answer, because it is computed
    per VS Code BUILD (11 of 11 processes read attached in the live measurement)."""
    lines = _hook([("s1", "orchestrator")],
                  [rec("s1", "orchestrator", 302033), rec("s1", "my-app-ea", 1442911)],
                  (302033, 1442911),
                  attached={302033: True, 1442911: False},
                  started={302033: 100, 1442911: 900})
    joined = "\n".join(lines)
    assert "NEWEST (pid 1442911)" in joined
    assert "leftovers: pid 302033" in joined
    assert "LOSSLESS" in joined
    # The word may appear as a PROHIBITION ("do NOT kill by pid"); what must never appear is a
    # runnable `kill <pid>` command, because pids are recycled and a frozen one is a security error.
    assert not re.search(r"kill\s+\d", joined)
    assert "do NOT kill by pid" in joined


def test_a_leftovers_name_does_not_count_as_the_reachable_address():
    """The renamed identity sits on the OLD process; the reachable address is the newest one, so the
    owner must still be told to /rename it — not shown a healthy lane because a leftover is named."""
    lines = _hook([("s1", "orchestrator")],
                  [rec("s1", "orchestrator", 302033), rec("s1", "my-app-ea", 1442911)],
                  (302033, 1442911), started={302033: 100, 1442911: 900})
    joined = "\n".join(lines)
    assert "ADDRESS ≠ IDENTITY" in joined and "/rename orchestrator" in joined
    assert "address=identity" not in joined


def test_unmeasured_start_time_is_never_called_a_leftover():
    """UNKNOWN is not OLD. With no start times the twin warning still fires (two windows IS a
    clobber risk) but it must NOT name a leftover, because nothing measured which is older."""
    lines = _hook([("s1", "orchestrator")],
                  [rec("s1", "orchestrator", 302033), rec("s1", "orchestrator", 1442911)],
                  (302033, 1442911))
    joined = "\n".join(lines)
    assert "WINDOWS" in joined and "UNMEASURED" in joined
    assert "leftovers" not in joined and not re.search(r"kill\s+\d", joined)


def test_a_date_suffixed_name_is_not_a_mismatch():
    """Optional `<agent>_<MM_DD>` window names (steering) must not read as a reverted address."""
    rows, _ = ta.resolve([("s1", "frontend")], [rec("s1", "frontend_09_26", 11)], alive(11), CWD)
    assert rows[0]["status"] == "OK"
    assert ta.self_line({"sessionId": "s1", "name": "frontend_09_26"}, [("s1", "frontend")]) == []
    rows, _ = ta.resolve([("s1", "frontend")], [rec("s1", "frontend_x", 11)], alive(11), CWD)
    assert rows[0]["status"] == "NAME_MISMATCH", "only the exact date shape is accepted"


# --------------------------------------------------------------------------
# ONE IDENTITY, TWO SESSION-IDS (measured live on a team project, 2026-09-08)
#
# The twin detection above groups by SESSION-ID, right for its own class: a reconnect resumes the
# SAME id in a new process. But `/clear` MINTS A NEW session-id inside the SAME window and the
# identity is registered again ⇒ one identity owns two sids with one live pid each, and the per-sid
# `windows` reads 1 twice ⇒ SILENT. Measured: two live orchestrator windows both wrote the shared
# files in parallel. The warning may NOT reuse the same-sid sentence: two sids are two transcripts.
# --------------------------------------------------------------------------

def _two_sids(live_pids, started):
    return "\n".join(_hook([("s_old", "orchestrator"), ("s_new", "orchestrator")],
                           [rec("s_old", "orchestrator", 11), rec("s_new", "orchestrator", 12)],
                           live_pids, started=started))


def test_one_identity_two_sids_two_live_windows_is_flagged():
    out = _two_sids((11, 12), {11: 100.0, 12: 200.0})
    assert "2 WINDOWS across 2 session-ids" in out, out


def test_two_sid_warning_does_not_claim_closing_is_lossless():
    out = _two_sids((11, 12), {11: 100.0, 12: 200.0})
    assert "NOT lossless" in out and "is LOSSLESS" not in out, out


def test_stale_sid_row_with_dead_pid_stays_quiet():
    """A dead row for the same identity is NOT a collision — it would fire every session start."""
    assert "WINDOWS" not in _two_sids((12,), {12: 200.0}).upper()


def test_cross_sid_warning_does_not_swallow_the_same_sid_leftover_advice():
    out = "\n".join(_hook([("s1", "orchestrator"), ("s2", "orchestrator")],
                          [rec("s1", "orchestrator", 11), rec("s1", "orchestrator", 12),
                           rec("s2", "orchestrator", 13)],
                          (11, 12, 13), started={11: 100.0, 12: 200.0, 13: 300.0}))
    assert "session-ids" in out and "is LOSSLESS" in out, out
    assert "Newest is real" not in out, out


def test_a_window_in_another_repo_is_not_a_clobber_risk():
    out = "\n".join(_hook([("s1", "frontend"), ("s2", "frontend")],
                          [rec("s1", "frontend", 11), rec("s2", "frontend", 12, cwd="/elsewhere")],
                          (11, 12), started={11: 100.0, 12: 200.0}))
    assert "WINDOWS" not in out.upper(), out


def test_bare_lane_name_is_a_healthy_address():
    """One live, mapped process named exactly its lane is healthy: no /rename advice, no suffix."""
    lines = _hook([("s1", "frontend"), ("s2", "provider")],
                  [rec("s1", "frontend", 11), rec("s2", "provider", 12)], (11, 12))
    assert len(lines) == 1 and "address=identity (2 live)" in lines[0]
    assert ta.self_line({"sessionId": "s1", "name": "frontend"}, [("s1", "frontend")]) == []


def test_other_repo_twin_neither_hides_nor_inflates_the_two_sid_warning():
    """Review finding: an OTHER_REPO twin raised the per-sid count and suppressed the warning, and
    its pid was listed under 'clobber risk' while N excluded it."""
    out = "\n".join(_hook([("s1", "frontend"), ("s2", "frontend"), ("s3", "frontend")],
                          [rec("s1", "frontend", 11), rec("s2", "frontend", 12),
                           rec("s3", "frontend", 21, cwd="/else"), rec("s3", "frontend", 22, cwd="/else")],
                          (11, 12, 21, 22)))
    assert "2 WINDOWS across 2 session-ids** (s1: pids 11 · s2: pids 12)" in out, out


def test_a_named_leftover_is_not_also_called_not_lossless():
    out = "\n".join(_hook([("s1", "orchestrator"), ("s2", "orchestrator")],
                          [rec("s1", "orchestrator", 11), rec("s1", "orchestrator", 12),
                           rec("s2", "orchestrator", 13)],
                          (11, 12, 13), started={11: 1.0, 12: 2.0, 13: 3.0}))
    assert "2 WINDOWS across 2 session-ids** (s1: pids 12 · s2: pids 13)" in out, out


def test_same_sid_line_lists_only_the_twinned_sid_in_this_repo():
    """Review note: the same-sid line listed every live pid (other sids, other repos) under one sid."""
    out = "\n".join(_hook([("s1", "frontend"), ("s3", "frontend")],
                          [rec("s1", "frontend", 11), rec("s1", "frontend", 12),
                           rec("s3", "frontend", 21, cwd="/else"), rec("s3", "frontend", 22, cwd="/else")],
                          (11, 12, 21, 22)))
    assert "**2 WINDOWS** (pid 11, 12)" in out, out


def test_a_registry_line_written_twice_is_not_a_twin():
    """Review finding: one session registered twice (a re-run of the adopt step) gave two rows with
    the same pid, and row counting raised a false '2 WINDOWS (pid 11, 11)' every session start."""
    out = "\n".join(_hook([("s1", "frontend"), ("s1", "frontend")], [rec("s1", "frontend", 11)], (11,)))
    assert "WINDOWS" not in out.upper(), out


# --------------------------------------------------------------------------
# Windows started with CLAUDE_CONFIG_DIR, and the agent behind a socket address
# --------------------------------------------------------------------------

def test_a_team_in_another_config_folder_is_not_read_as_closed(tmp_path, monkeypatch):
    """Field: 7 live windows under CLAUDE_CONFIG_DIR read as 7 closed ones."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for folder, name, pids in (("cfg", "frontend", (11, 12)), (".claude", "stale", (12, 13))):
        (tmp_path / folder / "sessions").mkdir(parents=True)
        for pid in pids:
            (tmp_path / folder / "sessions" / f"{pid}.json").write_text(json.dumps(rec("s%d" % pid, name, pid)))
    (tmp_path / "cfg" / "sessions" / "99.json").write_text("[]")          # not a record
    monkeypatch.setattr(ta, "CONFIG_DIRS", (str(tmp_path / "cfg"), "~/.claude"))
    assert {r["pid"]: r["name"] for r in ta._load_records()} == {11: "frontend", 12: "frontend", 13: "stale"}
    # one pid in both folders: the record whose start time the process has is the live one, wherever it is
    monkeypatch.setattr(ta, "_pid_start", lambda pid: 500)
    (tmp_path / ".claude" / "sessions" / "12.json").write_text(json.dumps(dict(rec("s", "live", 12), procStart="500")))
    (tmp_path / "cfg" / "sessions" / "98.json").write_text(json.dumps({"pid": [1]}))
    assert {r["pid"]: r["name"] for r in ta._load_records()} == {11: "frontend", 12: "live", 13: "stale"}
    # a record that is known to be another process loses to one that does not say
    (tmp_path / "cfg" / "sessions" / "12.json").write_text(json.dumps(dict(rec("s", "left", 12), procStart="7")))
    (tmp_path / ".claude" / "sessions" / "12.json").write_text(json.dumps(rec("s", "unsaid", 12)))
    (tmp_path / "cfg" / "sessions" / "97.json").write_text('{"pid": 1e999}')
    assert {r["pid"]: r["name"] for r in ta._load_records()}[12] == "unsaid"
    monkeypatch.setattr(ta, "CONFIG_DIRS", (None, "~/.claude"))
    assert {r["pid"] for r in ta._load_records()} == {12, 13}


def test_who_is_behind_a_socket_address():
    records = [dict(rec("s1", "my-app-3f", 11), messagingSocketPath="/run/a.sock"),
               dict(rec("s9", "review", 12), messagingSocketPath="/run/b.sock"), rec("s2", "x", 13)]
    records.append(dict(rec("s7", "review", 14, cwd="/elsewhere"), messagingSocketPath="/run/e.sock"))
    records.append(dict(rec("s8", "review", 15, cwd=CWD + "/web/"), messagingSocketPath="/run/f.sock"))
    records.append(dict(rec("s6", "review", 16, cwd=CWD + "2"), messagingSocketPath="/run/g.sock"))
    registry = [("s1", "provider"), ("s1", "older")]
    assert ta.who("uds:/run/e.sock", registry, records, CWD) == ""        # another repo's window of that name
    assert ta.who("uds:/run/g.sock", registry, records, CWD) == ""
    assert ta.who("uds:/run/f.sock", registry, records, CWD) == "review"  # started in a subfolder of this repo
    assert ta.who("uds:/run/a.sock", registry, records, CWD) == "provider"     # the identity, not the window name
    assert ta.who("uds:/run/b.sock", registry, records, CWD) == "review"       # not registered: its name
    assert ta.who("uds:/run/c.sock", registry, records, CWD) == ta.who("uds:", registry, records, CWD) == ""

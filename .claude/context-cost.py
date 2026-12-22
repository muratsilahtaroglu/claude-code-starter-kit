#!/usr/bin/env python3
"""Measure where this project's tokens go — per agent, from Claude Code's own session transcripts.

    python3 .claude/context-cost.py [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--transcripts DIR]
    make context-cost

Writes `reports/context-cost-<today>.md` and prints the headline. Read-only over the transcripts;
deterministic; stdlib only.

WHY IT EXISTS. The felt problem on two agent-team projects was "the memory files are too long and
every agent reloads them after every compact". Measured from the transcripts (2026-12-02), the
memory files were ~11% of the context each API call re-reads; the bulk was the working context,
grown to a 250-280k mean on a 1M window. Every call re-reads the whole context from cache, so
cost ≈ calls × context size. A fix aimed at the wrong slice saves little — measure first,
and re-run with --since/--until to compare a change (an A/B over days) instead of guessing.

WHAT IT READS (the transcript format is Claude Code-internal, so every field is read defensively
and a missing one is reported, never guessed):
  ~/.claude (or $CLAUDE_CONFIG_DIR)/projects/<project path, non-alphanumerics → '-'>/<session-id>.jsonl
  - assistant lines' `message.usage` — deduplicated by `message.id` (one response is logged once
    per content block with the SAME usage; summing every line overcounts several-fold)
  - `system/compact_boundary` lines — compaction count; the first call after one (or after the
    session's start) is the session's BASELINE: what is loaded before any work happens
  - the `instructions` attachment — the CLAUDE.md + @imports (+ auto-memory index, unscoped rules)
    actually loaded, measured, not the files on disk today. A `changed: true` attachment is a DELTA
    (only the edited files) and is merged into the last full set by path, never taken as the set.
    Absent → falls back to the files on disk, and the report says so
  - `compact_boundary` lines are re-appended on resume/fork with the SAME uuid — deduped by uuid
  - `<sid>/subagents/*.jsonl` + `subagents/workflows/*/agent-*.jsonl` — sub-agent runs bill to the same account; reported as their own
    row per agent and included in the cost shares (field: 11-20% of weighted cost)
  - `<synthetic>` assistant lines carry zero usage and are skipped
  Agent = `.claude/agent-team-sessions` (`<sid> <agent> <date>`, the kit's identity map);
  unmapped sessions are "(no identity)" — on a solo project that is every session.

PRICE WEIGHTS are ratios to the base input price as Anthropic's price list states them for the
standard tier: input 1 · cache write 1.25 (5-minute TTL) or 2 (1-hour TTL) · cache read 0.1 ·
output 5. Check them against the current list for your models (a long-context or other tier can
change them). The report gives SHARES of cost, never currency, and mixes models at one ratio set.
Days for --since/--until are LOCAL dates (transcript timestamps are UTC and are converted).

SPEED (wall clock, from the same transcripts — there is no duration field, so time is the GAP
between consecutive timestamped lines, attributed to the line that ENDS it):
  - gap ending in an assistant line → MODEL time (thinking + generating); a gap over 10 min there
    is idle, not model time
  - gap ending in a tool_result → TOOL time, per tool name (via tool_use id); capped at 1 h —
    EXCEPT tools that wait on a person (AskUserQuestion, ExitPlanMode): that gap is WAITING FOR
    THE HUMAN (field: 14 h of one orchestrator's "tool time" was its questions to the owner).
    A Bash call matching a permission `ask` rule (settings.json — `git push` in the kit) is
    WAITING FOR APPROVAL, not tool time: its gap is mostly the human deciding (field: one push
    waited 2 h and read as 2 h of Bash). It includes that command's own run time — usually
    seconds. Other permission prompts (an unlisted command in a prompting mode) stay inseparable
  - gap ending in a human prompt (`origin.kind == human`) or a typed built-in command →
    WAITING FOR THE HUMAN — not active
  - gap ending in a peer message / task notification, or in a Monitor result → WAITING FOR A WAKE
  - every WAIT (human or wake) is capped at 1 h; the rest is idle — a lane parked for days is not
    "waiting for the human" for days (field: ~116 h per lane, on 2 prompts)
  - gap ending in injected context (isMeta: skill body, reminder, coordinator task) or an
    interrupt → idle; neither ends a turn nor counts as a prompt
  - a COMPACTION SUMMARY is a boundary: its timestamp is often backdated by hours, so neither the
    gap into it nor the one out of it is counted; any other backdated line adds 0 and the clock
    never runs backwards; lines replayed on resume (same uuid) count once
  - a cron/loop wake (isMeta, `wakeupSource` / `turnOrigin: scheduled`) is a WAKE; the isMeta
    `<local-command-caveat>` before a typed built-in (/compact) is the human acting → human wait;
    a prompt typed while the agent works is a `queued_command` ATTACHMENT, not a user line — it
    counts as a prompt and starts a turn, but books no wait (the agent was busy)
  - not measured (by design): the time a /compact itself takes — the summary is a boundary
  Active = model + tool. Response time = a human prompt → the last assistant line before the next
  prompt, wake or boundary, minus the time the human spent answering the agent's questions and
  the time it waited in Monitor. Sub-agent time runs IN PARALLEL with its parent, so it is reported beside the
  main sessions, never added to them. Test time comes from the test receipts (`make test`,
  `.git/keel/test-receipts`). Rework rounds per item are NOT measured: no project-agnostic field
  carries a round number (one project's "R18" is a requirement, another's "r2" a round) — counting
  them from text would be a guess.
"""
import argparse
import glob
import json
import os
import re
import statistics
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W_INPUT, W_WRITE_5M, W_WRITE_1H, W_READ, W_OUTPUT = 1.0, 1.25, 2.0, 0.1, 5.0
THRESHOLDS = (150_000, 200_000, 300_000)  # the window-cap question: how much context sits above each


def transcript_dir(root):
    """The project's transcript folder: under CLAUDE_CONFIG_DIR when it is there, else ~/.claude.
    ONE folder: a team split over two is measured with --transcripts, once per folder."""
    name = re.sub(r"[^A-Za-z0-9]", "-", root)
    dirs = [os.path.join(os.path.expanduser(b), "projects", name)
            for b in (os.environ.get("CLAUDE_CONFIG_DIR"), "~/.claude") if b]
    return next((d for d in dirs if os.path.isdir(d)), dirs[0])


def identity_map(root):
    """session-id → agent name, from the kit's identity map (FIRST line for a sid wins — as the hooks' `grep -m1`)."""
    out = {}
    path = os.path.join(root, ".claude", "agent-team-sessions")
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and not line.startswith("#"):
                    out.setdefault(parts[0], parts[1])
    except OSError:
        pass
    return out


def disk_memory_chars(root):
    """Fallback only: CLAUDE.md + its top-level @imports as they are on disk NOW."""
    total = 0
    main = os.path.join(root, "CLAUDE.md")
    try:
        text = open(main, encoding="utf-8").read()
    except OSError:
        return 0
    total += len(text)
    for line in text.splitlines():
        m = re.match(r"^@(\S+)\s*$", line)
        if m:
            try:
                total += len(open(os.path.join(root, m.group(1)), encoding="utf-8").read())
            except OSError:
                pass
    return total


def in_window(ts, since, until):
    if not ts:
        return since is None and until is None
    try:
        day = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().date().isoformat()
    except ValueError:
        day = ts[:10]
    return (since is None or day >= since) and (until is None or day <= until)


def scan_session(path, since, until):
    """One transcript → dict of raw numbers for that session (calls already deduplicated)."""
    s = {"calls": 0, "ctx": [], "baselines": [], "compactions": 0, "input": 0, "write5": 0,
         "write1h": 0, "read": 0, "output": 0, "instr_chars": None, "first": None, "last": None}
    seen = set()
    boundaries = set()
    instr = {}  # path → chars of the last FULL instructions set, with deltas merged in
    at_boundary = True  # the session's first call is a baseline too
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            # cheap prefilter — transcripts run to gigabytes; only three line kinds matter
            if '"usage"' not in line and "compact_boundary" not in line and '"instructions"' not in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") == "system" and o.get("subtype") == "compact_boundary":
                bid = o.get("uuid") or o.get("timestamp")
                if bid in boundaries:  # replayed on resume/fork — same boundary, not a new one
                    continue
                boundaries.add(bid)
                if in_window(o.get("timestamp"), since, until):
                    s["compactions"] += 1
                at_boundary = True
                continue
            att = o.get("attachment")
            if isinstance(att, dict) and att.get("type") == "instructions":
                files = [f for f in (att.get("files") or []) if isinstance(f, dict)]
                if not att.get("changed"):
                    instr = {}
                for i, f in enumerate(files):
                    instr[f.get("path") or i] = len(str(f.get("content", "")))
                s["instr_chars"] = sum(instr.values())
                continue
            msg = o.get("message")
            if o.get("type") != "assistant" or not isinstance(msg, dict):
                continue
            u = msg.get("usage")
            mid = msg.get("id")
            if not isinstance(u, dict) or mid in seen or msg.get("model") == "<synthetic>":
                continue
            seen.add(mid)
            ts = o.get("timestamp")
            if not in_window(ts, since, until):
                at_boundary = False
                continue
            inp = u.get("input_tokens") or 0
            read = u.get("cache_read_input_tokens") or 0
            write = u.get("cache_creation_input_tokens") or 0
            split = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
            w1h = split.get("ephemeral_1h_input_tokens") or 0
            w1h = min(w1h, write)
            ctx = inp + read + write
            s["calls"] += 1
            s["ctx"].append(ctx)
            s["input"] += inp
            s["read"] += read
            s["write1h"] += w1h
            s["write5"] += write - w1h
            s["output"] += u.get("output_tokens") or 0
            if at_boundary:
                s["baselines"].append(ctx)
                at_boundary = False
            if ts:
                s["first"] = min(s["first"] or ts, ts)
                s["last"] = max(s["last"] or ts, ts)
    return s


MODEL_IDLE_S = 600   # a model gap longer than this is someone away, not generation
TOOL_CAP_S = 3600    # a tool gap is capped here (a hung command still costs at most this much)
WAIT_CAP_S = 3600    # a wait longer than this is a parked session, not waiting: the rest is idle
HUMAN_TOOLS = ("AskUserQuestion", "ExitPlanMode")  # their "result" is a person answering
WAIT_TOOLS = ("Monitor",)  # waits on a condition — not work


def _epoch(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def _text_of(content):
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in (content or []) if isinstance(b, dict))


def _prompt_kind(o):
    """What a `user` line is: tool · human · command · wake · boundary · interrupt · meta."""
    msg = o.get("message") if isinstance(o.get("message"), dict) else {}
    content = msg.get("content")
    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                         for b in content):
        return "tool"
    if o.get("isCompactSummary"):
        return "boundary"  # its timestamp is often BACKDATED — never a gap end, never a prompt
    origin = o.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else origin
    if kind == "human":
        return "human"
    if kind in ("peer", "task-notification") or o.get("wakeupSource") \
            or o.get("turnOrigin") == "scheduled":
        return "wake"  # cron / loop wakes are isMeta with no origin — still a wake
    text = _text_of(content).lstrip()
    if text.startswith("<local-command-caveat>"):
        return "command"  # precedes every typed built-in (/compact, /model): the human acted here
    if o.get("isMeta") or kind is not None:
        return "meta"  # injected context (skill body, reminder, coordinator task) — not a turn end
    if text.startswith("[Request interrupted"):
        return "interrupt"
    if text.startswith("<command-name>"):
        return "command"
    if text.startswith("<command-message>"):
        return "human"  # an older slash command typed by the human
    if isinstance(content, list):  # older IDE prompts: [<ide_opened_file>…, <the prompt>]
        text = " ".join(b.get("text", "") for b in content if isinstance(b, dict)
                        and not str(b.get("text", "")).lstrip().startswith("<ide_")).lstrip()
    if text and not text.startswith("<"):
        return "human"  # older transcripts carry no origin
    return "meta"


def _queued_prompt(o):
    """A prompt the human typed while the agent was busy: an attachment, not a user line."""
    att = o.get("attachment")
    if o.get("type") != "attachment" or not isinstance(att, dict) \
            or att.get("type") != "queued_command" or att.get("commandMode") != "prompt":
        return False
    origin = att.get("origin", o.get("origin"))
    kind = origin.get("kind") if isinstance(origin, dict) else origin
    return kind in (None, "human")


def ask_rules(root):
    """Bash `ask` rules from the project's settings → [(text, is_prefix)]. `Bash(git push:*)` and
    `Bash(git push*)` are prefixes, `Bash(make deploy)` is exact; non-Bash rules are ignored."""
    rules = []
    for name in ("settings.json", "settings.local.json"):
        try:
            with open(os.path.join(root, ".claude", name), encoding="utf-8") as fh:
                asks = (json.load(fh).get("permissions") or {}).get("ask") or []
        except (OSError, ValueError, AttributeError):
            continue
        for r in asks:
            m = re.match(r"^Bash\((.+)\)$", r.strip()) if isinstance(r, str) else None
            if not m:
                continue
            body = m.group(1).strip()
            if body.endswith(":*"):
                rules.append((body[:-2].strip(), True))
            elif body.endswith("*"):
                rules.append((body[:-1].strip(), True))
            else:
                rules.append((body, False))
    return rules


_SEGMENT = re.compile(r"&&|\|\||;|\||&|\n|\$\(|[(){}`<>]")
_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
# leading VAR=x assignments and wrappers that still run the command (with their -flags)
_LEAD = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+|(?:sudo|env|time|nohup|command|exec)(?:\s+-\S+)*\s+)+")


def approval_gated(cmd, rules):
    """Does any segment of a (compound) Bash command start with an `ask` rule? Quoted text is
    never a command (`git commit -m 'then git push'`); wrappers (sudo/env/time/nohup) are seen
    through; the prefix must end at a word boundary (`git push-foo` is another command)."""
    if not rules or not isinstance(cmd, str):
        return False
    for seg in _SEGMENT.split(_QUOTED.sub("''", cmd)):
        seg = re.sub(r"\s+", " ", _LEAD.sub("", seg.strip()))
        for text, is_prefix in rules:
            if seg == text or (is_prefix and seg.startswith(text + " ")):  # `git push-foo` is not it
                return True
    return False


def _wait(sp, key, gap):
    """Book a wait, capped: a lane parked for days whose next prompt arrives booked ~116h as
    "waiting for the human" (field, 2026-12-11) — that was idleness, not a person being waited on."""
    sp[key] += min(gap, WAIT_CAP_S)
    sp["idle"] += max(0.0, gap - WAIT_CAP_S)


def scan_speed(path, since, until, gated=()):
    """One transcript → wall-clock split (seconds). See SPEED in the module docstring.
    `gated` = ask_rules(root): Bash calls matching one book their gap as approval_wait."""
    sp = {"model": 0.0, "tool": 0.0, "idle": 0.0, "human_wait": 0.0, "wake_wait": 0.0,
          "approval_wait": 0.0, "approval_calls": 0,
          "tools": defaultdict(float), "tool_calls": defaultdict(int), "prompts": 0, "responses": []}
    names, seen, gated_ids = {}, set(), set()
    st = {"prev": None, "prompt_at": None, "last_reply": None, "asked": 0.0}

    def close_turn():
        if st["prompt_at"] is not None and st["last_reply"] is not None \
                and st["last_reply"] >= st["prompt_at"]:
            sp["responses"].append(max(0.0, st["last_reply"] - st["prompt_at"] - st["asked"]))
        st["prompt_at"], st["last_reply"], st["asked"] = None, None, 0.0

    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"assistant"' not in line and '"user"' not in line and "queued_command" not in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            typ = o.get("type")
            if typ == "attachment" and _queued_prompt(o):
                uid = o.get("uuid")
                if uid:
                    if uid in seen:  # replayed on resume
                        continue
                    seen.add(uid)
                t = _epoch(o.get("timestamp") or "")
                if t is not None and in_window(o.get("timestamp"), since, until):
                    close_turn()  # the agent was busy: no wait to book, but a new turn starts
                    sp["prompts"] += 1
                    st["prompt_at"] = max(t, st["prev"] or t)
                continue
            if typ not in ("assistant", "user"):
                continue
            uid = o.get("uuid")
            if uid:
                if uid in seen:  # history replayed on resume/fork
                    continue
                seen.add(uid)
            ts = o.get("timestamp")
            t = _epoch(ts) if ts else None
            if t is None:
                continue
            if not in_window(ts, since, until):
                st["prev"] = None
                continue
            prev = st["prev"]
            if prev is not None and t < prev:
                gap, t = 0.0, prev  # a backdated line: the clock never runs backwards
            else:
                gap = t - prev if prev is not None else 0.0
            msg = o.get("message") if isinstance(o.get("message"), dict) else {}
            if typ == "assistant":
                if msg.get("model") == "<synthetic>":
                    continue
                for b in msg.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        names[b.get("id")] = b.get("name") or "?"
                        if b.get("name") == "Bash" and approval_gated(
                                (b.get("input") or {}).get("command"), gated):
                            gated_ids.add(b.get("id"))
                sp["model" if gap <= MODEL_IDLE_S else "idle"] += gap
                st["last_reply"] = t
                st["prev"] = t
                continue
            kind = _prompt_kind(o)
            if kind == "boundary":
                close_turn()
                st["prev"] = None  # neither this gap nor the next one is measurable
                continue
            if kind == "tool":
                ids = [b.get("tool_use_id") for b in msg.get("content") or []
                       if isinstance(b, dict) and b.get("type") == "tool_result"]
                name = names.get(ids[0], "?") if ids else "?"
                if name in HUMAN_TOOLS:
                    _wait(sp, "human_wait", gap)
                    if st["prompt_at"] is not None:
                        st["asked"] += gap  # the human's answer is not the agent's response time
                elif ids and ids[0] in gated_ids:
                    _wait(sp, "approval_wait", gap)
                    sp["approval_calls"] += 1
                    if st["prompt_at"] is not None:
                        st["asked"] += gap  # the human deciding is not the agent's response time
                elif name in WAIT_TOOLS:
                    _wait(sp, "wake_wait", gap)
                    if st["prompt_at"] is not None:
                        st["asked"] += gap  # waiting on a condition is not the agent responding
                else:
                    gap = min(gap, TOOL_CAP_S)
                    sp["tool"] += gap
                    sp["tools"][name] += gap
                for i in ids:
                    sp["tool_calls"][names.get(i, "?")] += 1
            elif kind == "meta":
                sp["idle"] += gap
            else:
                close_turn()
                if kind == "human":
                    _wait(sp, "human_wait", gap)
                    sp["prompts"] += 1
                    st["prompt_at"] = t
                elif kind == "command":
                    _wait(sp, "human_wait", gap)
                elif kind == "wake":
                    _wait(sp, "wake_wait", gap)
                else:  # interrupt: whatever ran was cut off — not counted as work
                    sp["idle"] += gap
            st["prev"] = t
    close_turn()
    return sp


def merge_speed(rows):
    out = {"model": 0.0, "tool": 0.0, "idle": 0.0, "human_wait": 0.0, "wake_wait": 0.0,
           "approval_wait": 0.0, "approval_calls": 0,
           "tools": defaultdict(float), "tool_calls": defaultdict(int), "prompts": 0, "responses": []}
    for r in rows:
        for key in ("model", "tool", "idle", "human_wait", "wake_wait", "prompts"):
            out[key] += r[key]
        out["approval_wait"] += r.get("approval_wait", 0.0)
        out["approval_calls"] += r.get("approval_calls", 0)
        out["responses"] += r["responses"]
        for n, v in r["tools"].items():
            out["tools"][n] += v
        for n, v in r["tool_calls"].items():
            out["tool_calls"][n] += v
    return out


def hm(sec):
    sec = int(round(sec or 0))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m"
    return f"{sec // 3600}h{(sec % 3600) // 60:02d}m"


def test_receipts(root, since, until):
    """`make test` runs in the window, from the test receipts; None when the project has none."""
    try:
        common = subprocess.run(["git", "-C", root, "rev-parse", "--git-common-dir"], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                universal_newlines=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    store = os.path.join(root if not os.path.isabs(common) else "", common, "keel", "test-receipts")
    paths = [p for p in glob.glob(os.path.join(store, "run-*.json")) if not p.endswith(".reads.json")]
    if not paths:
        return None
    runs = []
    for p in paths:
        try:
            with open(p, encoding="utf-8") as fh:
                r = json.load(fh)
        except (OSError, ValueError):
            continue
        if r.get("kind") == "run" and in_window(r.get("created"), since, until):
            runs.append(r)
    green = [r for r in runs if r.get("rc") == 0 and (r.get("passed") or 0) > 0
             and not r.get("failed") and not r.get("errors")]
    durs = [float(r.get("duration_s") or 0) for r in runs]
    by = defaultdict(int)
    for r in runs:
        by[r.get("by") or "?"] += 1
    return {"runs": len(runs), "green": len(green), "total_s": sum(durs),
            "median_s": statistics.median(durs) if durs else 0, "by": dict(by)}


def merge(rows):
    agg = {"sessions": 0, "calls": 0, "ctx": [], "baselines": [], "compactions": 0, "input": 0,
           "write5": 0, "write1h": 0, "read": 0, "output": 0, "instr": []}
    for s in rows:
        if not s["calls"]:
            continue
        agg["sessions"] += 1
        for k in ("calls", "compactions", "input", "write5", "write1h", "read", "output"):
            agg[k] += s[k]
        agg["ctx"] += s["ctx"]
        agg["baselines"] += s["baselines"]
        if s["instr_chars"] is not None:
            agg["instr"].append(s["instr_chars"])
    return agg


def weighted(a):
    parts = {"cache read": a["read"] * W_READ,
             "cache write": a["write5"] * W_WRITE_5M + a["write1h"] * W_WRITE_1H,
             "output": a["output"] * W_OUTPUT,
             "uncached input": a["input"] * W_INPUT}
    total = sum(parts.values()) or 1.0
    return parts, total


def pct(n, d):
    return 100.0 * n / d if d else 0.0


def quantile(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else 0


def k(n):
    return "n/a" if n is None else f"{n / 1000:.0f}k"


def med(xs):
    """Median or None — a window that starts mid-session has calls but no baseline."""
    return statistics.median(xs) if xs else None


def speed_section(root, speed, sub_speed, since, until):
    lines = ["## Speed — where the wall clock goes\n",
             "Gaps between transcript timestamps, attributed to the line that ends them (see the script's "
             "SPEED note). Active = model + tools; waiting is not active. Sub-agents run in parallel with "
             "their parent and are shown beside it, never added; in their rows a \"prompt\" is the task the "
             "parent handed over and its response time is how long the sub-agent took.\n",
             "| agent | active | model | tools | top tools (time) | waiting for human | waiting for approval "
             "| waiting for a wake | prompts | response p50 / p90 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for agent in sorted(set(speed) | set(sub_speed)):
        for label, rows in ((agent, speed.get(agent, [])), (f"{agent} ↳ sub-agents", sub_speed.get(agent, []))):
            a = merge_speed(rows)
            act = a["model"] + a["tool"]
            if not act:
                continue
            top = sorted(a["tools"].items(), key=lambda kv: -kv[1])[:3]
            resp = a["responses"]
            lines.append(f"| {label} | {hm(act)} | {pct(a['model'], act):.0f}% | {pct(a['tool'], act):.0f}% | "
                         + (", ".join(f"{n} {hm(v)}" for n, v in top) or "—")
                         + f" | {hm(a['human_wait'])} | "
                         + (f"{hm(a['approval_wait'])} ({a['approval_calls']}×)" if a["approval_calls"] else "—")
                         + f" | {hm(a['wake_wait'])} | {a['prompts']} | "
                         + (f"{hm(med(resp))} / {hm(quantile(resp, .9))}" if resp else "—") + " |")
    allsp = merge_speed([r for rows in list(speed.values()) + list(sub_speed.values()) for r in rows])
    if allsp["approval_calls"]:
        lines.append("")
        lines.append(f"**Waiting for approval:** {allsp['approval_calls']} Bash call(s) matching a permission "
                     f"`ask` rule (settings.json) took {hm(allsp['approval_wait'])} — the human deciding, plus "
                     "the command's own run time (usually seconds); not counted as tool time.")
    if allsp["tools"]:
        lines.append("")
        lines.append("**Tool time, all sessions incl. sub-agents:** " + " · ".join(
            f"{n} {hm(v)} ({allsp['tool_calls'].get(n, 0)} calls)"
            for n, v in sorted(allsp["tools"].items(), key=lambda kv: -kv[1])[:8]) + ".")
    tr = test_receipts(root, since, until)
    lines.append("")
    if tr is None:
        lines.append("**Test runs:** no test receipts here (`make test` through `.claude/test-receipt.py` "
                     "writes them) — test time is inside Bash tool time above, not separable.")
    else:
        lines.append(f"**Test runs (`make test` receipts):** {tr['runs']} run(s), {tr['green']} green, "
                     f"{hm(tr['total_s'])} total, median {hm(tr['median_s'])} per run"
                     + (" · by " + ", ".join(f"{b} {n}" for b, n in sorted(tr["by"].items())) if tr["by"] else "")
                     + ". A review that reads the receipt (`make test-check` → REUSE) adds no run here.")
    lines.append("")
    lines.append("**Rework rounds per item:** not measured — no project-agnostic field carries a round "
                 "number; read them per item on `/keel-board`.")
    lines.append("")
    return lines


def report(root, tdir, since, until):
    ids = identity_map(root)
    files = sorted(glob.glob(os.path.join(tdir, "*.jsonl")))
    by_agent = defaultdict(list)  # main sessions
    subs = defaultdict(list)      # sub-agent runs, attributed to the parent session's agent
    speed = defaultdict(list)
    sub_speed = defaultdict(list)
    gated = ask_rules(root)
    for f in files:
        sid = os.path.splitext(os.path.basename(f))[0]
        agent = ids.get(sid, "(no identity)")
        by_agent[agent].append(scan_session(f, since, until))
        speed[agent].append(scan_speed(f, since, until, gated))
        sub_files = glob.glob(os.path.join(tdir, sid, "subagents", "*.jsonl"))
        sub_files += glob.glob(os.path.join(tdir, sid, "subagents", "workflows", "*", "agent-*.jsonl"))
        for sf in sorted(sub_files):  # workflow journal.jsonl files carry no calls and are skipped
            subs[agent].append(scan_session(sf, since, until))
            sub_speed[agent].append(scan_speed(sf, since, until, gated))

    main_rows = [s for rows in by_agent.values() for s in rows]
    sub_rows = [s for rows in subs.values() for s in rows]
    main = merge(main_rows)
    total = merge(main_rows + sub_rows)
    lines = []
    window = f"{since or 'start'} → {until or 'now'}"
    lines.append(f"# Context cost — {date.today().isoformat()}\n")
    lines.append(f"> `.claude/context-cost.py` (`make context-cost`) · window: {window} · "
                 f"transcripts: `{tdir.replace(os.path.expanduser('~'), '~', 1)}` · {len(files)} session file(s).")
    lines.append("> Shares are PRICE-WEIGHTED (input 1 · cache write 1.25/2 · cache read 0.1 · output 5 — the "
                 "standard-tier ratios; check yours) and include sub-agent runs; no currency. Days are local.\n")
    if not total["calls"]:
        lines.append("**No API calls found in this window.** Check the transcript folder and the dates — "
                     "an empty result is an instrument question first (rules §10.37), not a zero-cost project.")
        return "\n".join(lines) + "\n", None

    parts, wsum = weighted(total)
    if not main["calls"]:  # only sub-agent runs fell inside the window
        lines.append(f"**Only sub-agent calls in this window** ({total['calls']:,}): cost shares "
                     + " · ".join(f"{n} {pct(v, wsum):.0f}%" for n, v in parts.items())
                     + ". Widen the window for the main-session picture.")
        return "\n".join(lines) + "\n", f"0 main-session calls (+{total['calls']:,} sub-agent)"
    mean_ctx = statistics.mean(main["ctx"])
    base_med = med(main["baselines"])
    instr = med(main["instr"])
    instr_src = "measured: the `instructions` set, median over sessions"
    if instr is None:
        instr = disk_memory_chars(root)
        instr_src = "NOT in transcripts — fallback: CLAUDE.md + @imports on disk today"
    mem_tok = instr / 4  # chars/4 is an ESTIMATE; non-English text tokenizes denser

    lines.append("## Headline\n")
    lines.append(f"- **{main['calls']:,} API calls** in {main['sessions']} session(s), {main['compactions']} "
                 f"compaction(s); plus **{total['calls'] - main['calls']:,} calls** in "
                 f"{total['sessions'] - main['sessions']} sub-agent run(s).")
    lines.append(f"- **Context re-read per call** (main sessions): **mean {k(mean_ctx)}**, p50 "
                 f"{k(quantile(main['ctx'], .5))}, p90 {k(quantile(main['ctx'], .9))}, max {k(max(main['ctx']))}.")
    lines.append(f"- **Baseline** (first call after start/compact): median {k(base_med)}"
                 + ("" if base_med is not None else " — no session STARTED or compacted inside this window") + ".")
    lines.append(f"- **Always-loaded memory** (CLAUDE.md + @imports + auto-memory index + unscoped rules): "
                 f"{instr:,.0f} chars ≈ {k(mem_tok)} tokens (chars/4 estimate; {instr_src}) = "
                 f"**~{pct(mem_tok, mean_ctx):.0f}% of the mean context**.")
    lines.append("- **Cost shares** (incl. sub-agents): "
                 + " · ".join(f"{n} {pct(v, wsum):.0f}%" for n, v in parts.items()) + ".")
    lines.append("")
    lines.append("## How much context sits above a window cap\n")
    lines.append("If cache read dominates, cost tracks calls × context — this is the input to a "
                 "`CLAUDE_CODE_AUTO_COMPACT_WINDOW` decision (measure again after any change). Main sessions.\n")
    lines.append("| context above | share of calls | share of context tokens |")
    lines.append("|---|---|---|")
    ctx_sum = sum(main["ctx"])
    for t in THRESHOLDS:
        above = [c for c in main["ctx"] if c > t]
        lines.append(f"| {k(t)} | {pct(len(above), len(main['ctx'])):.0f}% | {pct(sum(above), ctx_sum):.0f}% |")
    lines.append("")
    lines.append("## Per agent\n")
    lines.append("| agent | sessions | calls | mean ctx | p90 ctx | baseline (median) | compactions | cost share of project |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for agent in sorted(set(by_agent) | set(subs)):
        for label, rows in ((agent, by_agent.get(agent, [])), (f"{agent} ↳ sub-agents", subs.get(agent, []))):
            a = merge(rows)
            if not a["calls"]:
                continue
            _, aw = weighted(a)
            lines.append(f"| {label} | {a['sessions']} | {a['calls']:,} | {k(statistics.mean(a['ctx']))} | "
                         f"{k(quantile(a['ctx'], .9))} | {k(med(a['baselines']))} | "
                         f"{a['compactions']} | {pct(aw, wsum):.0f}% |")
    lines.append("")
    lines += speed_section(root, speed, sub_speed, since, until)
    lines.append("## Reading it\n")
    if base_med is not None and mem_tok < 0.5 * base_med:
        lines.append(f"- **The baseline ({k(base_med)}) is mostly NOT memory files** (~{k(mem_tok)}): the rest is the "
                     "system prompt, tool schemas (every connected MCP server), skill/agent listings and "
                     "re-attached files — run `/context` in a live session to itemize it before cutting memory.")
    elif base_med is not None:
        lines.append(f"- **Memory files are most of the baseline** (~{k(mem_tok)} of {k(base_med)}): trimming them "
                     "(`/keel-distill` — promote · cool · retire) shrinks every call.")
    if base_med is not None and mean_ctx > 1.5 * base_med:
        lines.append(f"- **The working context carries the cost** (mean {k(mean_ctx)} vs baseline {k(base_med)}): "
                     "the lever is WHEN compaction fires (`CLAUDE_CODE_AUTO_COMPACT_WINDOW`), more than how "
                     "short the memory files are — trade-off: more compactions.")
    if pct(parts["output"], wsum) > 40:
        lines.append("- **Output dominates**: long generated text, not context, is the cost here.")
    sub_share = pct(sum(weighted(merge(sub_rows))[0].values()), wsum) if sub_rows else 0.0
    lines.append(f"- Sub-agent runs: {sub_share:.0f}% of the weighted cost — they start fresh (small context) "
                 "but bill to the same account.")
    sp = merge_speed([r for rows in speed.values() for r in rows])
    active = sp["model"] + sp["tool"]
    head = (f"{main['calls']:,} calls (+{total['calls'] - main['calls']:,} sub-agent) · mean context {k(mean_ctx)} · "
            f"memory ~{pct(mem_tok, mean_ctx):.0f}% of it · "
            + " · ".join(f"{n} {pct(v, wsum):.0f}%" for n, v in parts.items())
            + f" · active {hm(active)} (model {pct(sp['model'], active):.0f}% · tools "
              f"{pct(sp['tool'], active):.0f}%) · "
            + (f"median response {hm(med(sp['responses']))}" if sp["responses"] else "no human prompts"))
    return "\n".join(lines) + "\n", head


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", help="first day included, YYYY-MM-DD")
    ap.add_argument("--until", help="last day included, YYYY-MM-DD")
    ap.add_argument("--transcripts", help="transcript folder (default: derived from the project path)")
    ap.add_argument("--root", default=ROOT, help="project to measure (default: this one) — read-only; "
                    "pair it with --out outside that project")
    ap.add_argument("--out", help="report path (default: reports/context-cost-<today>.md)")
    args = ap.parse_args(argv)
    for d in (args.since, args.until):
        if d and not re.match(r"^\d{4}-\d\d-\d\d$", d):
            ap.error(f"dates are YYYY-MM-DD, got {d!r}")
    root = os.path.abspath(args.root)
    tdir = args.transcripts or transcript_dir(root)
    if not os.path.isdir(tdir):
        print(f"[context-cost] no transcript folder at {tdir} — pass --transcripts DIR", file=sys.stderr)
        return 1
    text, head = report(root, tdir, args.since, args.until)
    out = args.out or os.path.join(root, "reports", f"context-cost-{date.today().isoformat()}.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"[context-cost] {head or 'no calls in window'} → {os.path.relpath(out, root)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

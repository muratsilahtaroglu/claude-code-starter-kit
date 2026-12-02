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
  ~/.claude/projects/<project path, non-alphanumerics → '-'>/<session-id>.jsonl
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
"""
import argparse
import glob
import json
import os
import re
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W_INPUT, W_WRITE_5M, W_WRITE_1H, W_READ, W_OUTPUT = 1.0, 1.25, 2.0, 0.1, 5.0
THRESHOLDS = (150_000, 200_000, 300_000)  # the window-cap question: how much context sits above each


def transcript_dir(root):
    return os.path.join(os.path.expanduser("~"), ".claude", "projects", re.sub(r"[^A-Za-z0-9]", "-", root))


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


def report(root, tdir, since, until):
    ids = identity_map(root)
    files = sorted(glob.glob(os.path.join(tdir, "*.jsonl")))
    by_agent = defaultdict(list)  # main sessions
    subs = defaultdict(list)      # sub-agent runs, attributed to the parent session's agent
    for f in files:
        sid = os.path.splitext(os.path.basename(f))[0]
        agent = ids.get(sid, "(no identity)")
        by_agent[agent].append(scan_session(f, since, until))
        sub_files = glob.glob(os.path.join(tdir, sid, "subagents", "*.jsonl"))
        sub_files += glob.glob(os.path.join(tdir, sid, "subagents", "workflows", "*", "agent-*.jsonl"))
        for sf in sorted(sub_files):  # workflow journal.jsonl files carry no calls and are skipped
            subs[agent].append(scan_session(sf, since, until))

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
    head = (f"{main['calls']:,} calls (+{total['calls'] - main['calls']:,} sub-agent) · mean context {k(mean_ctx)} · "
            f"memory ~{pct(mem_tok, mean_ctx):.0f}% of it · "
            + " · ".join(f"{n} {pct(v, wsum):.0f}%" for n, v in parts.items()))
    return "\n".join(lines) + "\n", head


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", help="first day included, YYYY-MM-DD")
    ap.add_argument("--until", help="last day included, YYYY-MM-DD")
    ap.add_argument("--transcripts", help="transcript folder (default: derived from the project path)")
    ap.add_argument("--root", default=ROOT, help=argparse.SUPPRESS)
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

---
name: keel-pulse
description: Periodic health check of how the agents WORK — token cost, speed (active time, model vs tool time, waiting for the human or for a wake, response time), test load (make test runs and minutes) — this window against the previous one, so you can see whether a change helped. Read-only; writes one dated note. Run on demand by the owner, the orchestrator or a solo session — also from the kit session against a field project's path, read-only.
---

# /keel-pulse — how are the agents doing, and did the last change help?

One pass, two windows, one note. Everything is derived by `.claude/context-cost.py` from Claude
Code's own transcripts plus the test receipts — never typed by hand, never estimated in chat.
This skill does not change anything: it measures, compares and reports.

**Arguments (optional):** `[days]` (default 7) · `[project path]` (default: this project).

1. **Windows.** A = the last `days` days up to today, B = the `days` before that (local dates).
   If a known change landed inside the period (a `/keel-update`, a cap or rules change, a new
   lane), say so and split the windows AT that date instead: the question is "before vs after
   the change". Find such dates in `git -C <project path> log --since=<B start> --format='%ad %s' --date=short`
   (look for `keel-update`, `rules`, `caps`, `team` subjects); never guess a date.
2. **Measure both windows** with the instrument, writing to the scratchpad (or `reports/pulse/`
   in THIS project — never into another project's tree):
   ```bash
   python3 .claude/context-cost.py --since <A start> --until <A end> --out <dir>/pulse-A.md
   python3 .claude/context-cost.py --since <B start> --until <B end> --out <dir>/pulse-B.md
   ```
   **Another project (a field system), read-only:** add `--root <its path>` — the transcript
   folder and the identity map are derived from that path; the reports still go to YOUR scratchpad.
   Never edit, commit or run tests in that tree (kit-first: improvements reach it via `/keel-update`).
3. **Read both reports** and fill ONE table, A vs B, with the change in %:
   calls (+ sub-agent calls) · mean context · cost shares (cache read / write / output) ·
   active time · model % vs tools % · top tool by time · waiting for the human · waiting for a
   wake · median and p90 response · `make test` runs, green, total minutes · compactions.
   Per agent when there is a team: the agents whose active time or cost share moved most.
4. **Read it before you report it (rules §10.37).** A surprising number indicts the INSTRUMENT
   first: is a window empty or only partly covered by transcripts (machine change, cleaned
   folder)? Did the number of sessions or agents change (more work ≠ slower work — compare per
   call and per prompt, not totals)? Is a long tool time one hung command (p90 vs median)? Say
   which you checked. Rounds per item are NOT measured by the instrument — do not invent them;
   point at `/keel-board` for per-item history.
5. **Write the note** — `reports/pulse/pulse-<YYYY-MM-DD>.md` in THIS project (for a field
   project: in the scratchpad, path given to the user): the table, then at most THREE findings,
   each = a number + what it suggests + the cheapest next measurement or lever (e.g. "Bash is 71%
   of active time, `make test` 40 min/day → do reviews read receipts? `make test-status`").
   No lever without a number behind it.
6. **Tell the user** in the project language: one-line verdict (better / worse / unchanged, on
   which axis), the table's 3–4 most moved rows, and the note's path. Do not commit the note
   unless asked; it is a regenerable artifact.

**Cadence:** on demand — the owner asks, or the orchestrator runs it after a `/keel-update` or a
rules change has had a week to work. Nothing runs it in the background.

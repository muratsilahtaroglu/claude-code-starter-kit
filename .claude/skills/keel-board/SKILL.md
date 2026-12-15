---
name: keel-board
description: Refresh and show the HUMAN work board — current product version/phase, every item with who assigned it (recorded vs inferred), who did which part (spec · implementation · review · comprehension), and unplanned work (agents' own proposals, discovered items, review findings). Folds TASKS · PLAN · the reports/team index · specs · status files · boards into one snapshot (.keel/board.json) and serves a local page — read-only except the owner's live-round marks (/keel-live-round). Run on demand by the orchestrator or a solo session; nothing refreshes it in the background.
---

# /keel-board — the board a human can read

PLAN.md and TASKS.md are written for agents. On a team, one item's state is spread over six files
(TASKS · the lane's board.md · the reports/team index · spec · solution note · status file), they
lag each other, and a closed item disappears from TASKS. This skill folds them into ONE snapshot and
shows it as a page: where we are, who did what, who asked for it, what nobody planned.

**On demand, not live.** The snapshot changes ONLY when this skill runs. No hook and no background
job rebuilds it, so the page states when it was taken and flags it as stale after a day. Run it when
the owner wants the picture, at a phase boundary, or before a status meeting. Do not run it every
work block.

**Who runs it:** the orchestrator, the owner's main session, or a solo session. A worker does not
run it: the board reads every lane, which is the orchestrator's view (rules §10.42). It is still
READ-ONLY. It writes `.keel/board.json` (git-ignored, machine-local) and nothing else, and it never
edits TASKS, PLAN, the index, specs or boards. The page's ONE write is the owner's live-round mark:
the server appends it to `reports/live/<round>/verdicts.jsonl` (token-guarded, same-origin, model-
validated) and never commits it — see `/keel-live-round`.

## Steps
1. **Refresh the snapshot:**
   ```bash
   PY=.venv/bin/python; [ -x "$PY" ] || PY=python3
   "$PY" .claude/keel_board/board.py --refresh --summary
   ```
   Exit code 3 means pydantic is missing. Tell the owner and STOP. Installing is
   `make tools-install` (hash-pinned, `requirements/tools.lock`, rules §7), and it needs their OK.
2. **Report the summary to the owner** in the PROJECT language, in 5–8 lines:
   - the current product version(s) and wip phases. The version is the product's (phase ids
     `v4_1` → `v4`), NOT the kit's `VERSION` file.
   - how many items are open, and their split by status
   - what each lane is doing right now
   - how many open proposals / unplanned items there are
   - **the data-health line**: what share of items has a RECORDED assigner. An inferred value is
     a guess, so say it as one.
3. **Name the gaps, do not fill them silently.** Live items whose assigner is `unknown` or
   `inferred` → list their ids. The fix is the `**Assigned by:**` header line, which the
   orchestrator's ASSIGN step writes (`/keel-continue`). Add it to a spec the orchestrator wrote;
   for a lane's own spec, ask the lane through its board. "Open in the index but not on TASKS" →
   the index line's status is probably stale; flip it at the next `/keel-continue` SYNC.
4. **Offer the page:** `make board` serves the snapshot at `http://127.0.0.1:8765` (port from
   `.claude/keel-board.json`; a round links as `/#CT-MMDD-n`). It is bound to 127.0.0.1, serves
   only `.md` files inside the repo, and accepts one POST (a live-round verdict). Without a
   snapshot it still serves the Live rounds tab. It runs in the foreground, so the owner starts it in their own terminal; or
   you start it in the background and give them the URL.

## What the page shows
- **Overview:** product version → phases (PLAN table, gate, owners), the status split, the recent
  Fix log, and git tags.
- **Board:** columns by status. Each card shows the assignee and, after `←`, the assigner, with a
  dashed `?` badge when that is a guess. The filters are person, phase, origin, assigner certainty
  and source (TASKS vs index-only).
- **Item detail:** what and why (from the spec), done-when, the owner's part, rework rounds, a
  **who-did-which-part** timeline, the files (click one to read it), and the history.
- **Unplanned:** lanes' `[proposal]` lines, discovered items, review findings, and open items with
  no phase.
- **People:** each person's active, delivered and closed counts, their contribution roles, and
  their current status line.
- **Live rounds:** the owner's hands-on rounds (`/keel-live-round`) — open first, marked here.
- **Data health:** the share of assigners that are recorded, inferred or unknown, unreadable index
  lines, live statuses that have gone stale, and every parse warning.

## Config (optional) — `.claude/keel-board.json` (project-owned, like `.claude/keel-caps`)
`{"lang": "tr", "port": 8765, "git_days": 30, "proposals_per_board": 10, "status_map": {"<token>": "working"}, "reserved_ports": []}`
(+ `live_profile` — the project's own live-round scenario — and the other `live_*` keys,
`/keel-live-round`). `reserved_ports` are ports the server refuses to bind.
`status_map` teaches the importer a project's own status word. Unknown words are listed under Data
health and are never guessed.

Schema: `.claude/keel_board/models.py` (pydantic) → `board.schema.json`. Step 2 (the registry
becomes the source of truth, with assignment from the page) is a separate, owner-approved ADR. It
does not exist yet.

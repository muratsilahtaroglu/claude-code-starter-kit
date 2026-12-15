---
name: keel-live-round
description: Write the owner's hands-on test round as DATA the board page shows — a validated round.json under reports/live/ (one round = CT-MMDD-n), rehearsed on two inputs first, then the owner marks pass/fail/void/skip with what they saw on the board's Live rounds tab, and the author reads the verdicts back. Replaces the box-drawn Markdown round and the chat transcription. Run by the session that prepares the owner's live steps (the reviewing session or the orchestrator) after /keel-continue ROUTE sliced the owner's list.
---

# /keel-live-round — the owner's live round, as data

An owner step that lives in a chat message or a Markdown box is read once, answered in chat
("T1: passed — …"), and transcribed by someone else. Finished and open rounds end up in different
places, and the field's rules for a good step are checked by eye. Here a round is a FILE validated
by a model (`.claude/keel_board/live.py`), the owner marks it on the board page, and the verdict is
a FILE too.

**When:** after `/keel-continue` ROUTE has SLICED the owner's list (items that close on the same
observation grouped, each with its observation line) — this skill turns that list into a round.
Not for desk decisions (those go to the owner through the orchestrator) and not for checks a
verifier can run: a live round is only what a human must see on a real screen.

**Who:** the session in `live_authors` (`.claude/keel-board.json`; empty = anyone) — usually the
orchestrator and the reviewing lane. A round folder is NEW and written ONCE by its author; the
verdicts file is written ONLY by the board server, from the owner's clicks. So no shared file gets
a second writer (rules §10.42), and a worker author still never touches TASKS or the index.

## Steps
1. **Rehearse every test first** (rules §10.41, `/keel-continue` ROUTE): on the real stack, with TWO
   different inputs of the same shape — never the owner's own input (memories and caches learn from
   the rehearsal). Record them in `rehearsal.inputs`; the model refuses an input equal to a step's
   `type_text`. Input 1 fails → the test goes back to its lane, not into the round. A behaviour you
   could not produce goes in with `"outcome": "not_produced"` — the page warns the owner it is
   unrehearsed, never presents it as an expected pass.
2. **Write the draft** (`live.py schema` prints the full JSON schema). Leave `id` empty; test ids are
   short (`T1`, `T2`) and get the round prefix. Per test:
   - `chat_name` — the name the owner gives the new chat, so a later look finds it.
   - `steps[]` — `do` (what to do) · `type_text` (EXACTLY what to type; the page copies it without
     decoration, so «» │ ` and line breaks are refused) · `look` (where to look).
   - `pass_when` and **`fail_when`** — both name the string on screen. `fail_when` is REQUIRED: a
     step that cannot fail is not a step. A «quoted literal» of `pass_when` may not also appear in
     `fail_when` / `void_when` (normalised for case, width and spaces) — that literal would pass on
     the defect path too.
   - `void_when` — what makes the run not count (a known separate defect, a down service).
   - `why` + `item_refs` — the item ids it closes; `parent` = the round it re-runs (`CT-MMDD-n`).
   Round level: `title`, `what` (one sentence), `est_minutes`, `preconditions` (restart, model,
   flag — the owner ticks each).
3. **Write it:** `python3 .claude/keel_board/live.py new <draft.json> --author <your name>`.
   It validates BEFORE anything exists, runs `live_prewrite` if the project set one (fail-closed: a
   refusal or a command that cannot run writes NOTHING), allocates `CT-MMDD-n` atomically, records
   the serving commit, and writes `reports/live/<date>_<id>/round.json` once. A round is frozen: a
   fix or a re-run is a NEW round with `parent` — the old round's unmarked tests turn STALE (greyed,
   refused by the server).
4. **Point, don't paste.** Tell the orchestrator (a worker) or the owner (the orchestrator) ONE line:
   the round id + the page link `http://127.0.0.1:<port>/#<id>` (`make board`; the Live rounds tab
   works without a board snapshot). The round content is the file — never repeat it in chat.
5. **Read the result back:** `python3 .claude/keel_board/live.py status <id>` — the latest mark per
   test with what the owner saw, any verdict given while a DIFFERENT commit was served (or the app
   paths were dirty), and the `git add` line for the verdicts file. The ORCHESTRATOR then flips the
   items from the verdicts (no auto-flip — a fail may be a bad step, not a bad fix) and commits the
   verdicts file at sync. The board server never commits.

## The page (Live rounds tab of `/keel-board`)
Open rounds first with progress, then finished ones (searchable by item id, round or title). In a
round: a red banner when the served code is not the round's commit or the app paths are dirty; the
precondition checkboxes; per test the copy buttons, the outcomes, and PASSED / FAILED / DOESN'T
COUNT / skip — FAILED and DOESN'T COUNT need "what I saw on screen", skip needs a one-word reason.
Every mark is appended with time, commit and dirtiness; the history shows all of them, the latest
counts.

## Settings — `.claude/keel-board.json` (project-owned, all optional)
`live_authors` · `live_prewrite` (fail-closed command, gets the candidate round's path) ·
`live_app_paths` (whose dirtiness a verdict records) · `live_freshness` (command printing stale test
ids for a `round.json` path — e.g. items re-delivered since) · `reserved_ports` (ports the board
server never binds — the product's own).

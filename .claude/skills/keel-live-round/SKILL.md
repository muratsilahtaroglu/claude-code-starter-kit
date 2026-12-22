---
name: keel-live-round
description: Write the owner's hands-on test round as DATA the board page shows — in THIS project's own scenario (a chat message, a CLI command, a page, a report, a device: designed once with the owner as live_profile) — a validated round.json under reports/live/ (one round = CT-MMDD-n), rehearsed first where the profile calls for it, then the owner marks pass/fail/void/skip with what they saw on the board's Live rounds tab, and the author reads the verdicts back. Replaces the box-drawn Markdown round and the chat transcription. Run by the session that prepares the owner's live steps (the reviewing session or the orchestrator) after /keel-continue ROUTE sliced the owner's list.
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

**The scenario is the project's.** Not every product is a chatbot. What an owner step IS here, the
labels of its copy boxes and whether rehearsal applies are designed ONCE per project with the owner
(step 0) and kept as `live_profile` in `.claude/keel-board.json` (project-owned — `/keel-update`
never touches it). `live.py new` refuses to write a round until it exists. The engine — a step must
be able to FAIL, a ✅ string never on the defect path, one writer per file — is the same everywhere.

## Steps
0. **No `live_profile` yet? Design it with the owner first** (`live.py profile` says whether one
   exists; `live.py schema --profile` prints the shape). Draft it from how THIS product is used, then
   show it to the owner in the project language and write it only on their explicit approval —
   it is project governance, like a charter:
   - `product` — one line: the product, and what the owner does to test it live.
   - `step_kinds` — the kinds of owner action here, each with what it means in this product
     (`message` → "type into a new chat" · `command` → "run in a terminal" · `page` → "open and
     click" · `report` → "read the generated file" · `device` → …).
   - `context_label` — the label of a test's copyable context (`"chat name"`, `"session"`, a
     dataset name), or `null` when tests carry none. `copy_label` — the copy box's verb
     (`type` · `run` · `open`).
   - `rehearsal` — `text` (two rehearsal inputs as text) · `ref` (by reference: inputs from a
     held-out set; `new` then REQUIRES `live_prewrite` — the model cannot tell held-out text
     from any other text, only a scan that reads the set can keep it out of every field) ·
     `not_applicable` + a
     `rehearsal_reason` (nothing in the product learns from or varies with the input — a
     deterministic page, a report). Decide it by asking "can a rehearsal teach the system the
     answer?" — an LLM, a cache, a memory, a search index: yes.
   - `preconditions` — what every round needs first (restart, seed data, a model, a flag); `new`
     adds them to each round.
   - `approved` — `"<owner> <YYYY-MM-DD>"`.
   The round freezes the profile's labels when it is written, so a later profile edit never
   relabels old rounds.
   Also set `live_app_paths` (whose uncommitted changes a mark records) and, if the project has a
   way to know a test went stale, `live_freshness` (contract below).
1. **Rehearse every test first** (when the profile says `text` or `ref`) (rules §10.41, `/keel-continue` ROUTE): on the real stack, with TWO
   different inputs of the same shape — never the owner's own input (memories and caches learn from
   the rehearsal). Record them in `rehearsal.inputs`; the model refuses an input equal to a step's
   `type_text`. With `rehearsal: ref`, name them as `input_refs` (`{"id", "path"}` — the text stays
   in its source). An owner input that comes from the same set goes as the step's `input_ref`,
   NEVER as `type_text`; refs are compared by source path + id (whitespace ignored). The leak scan
   (`live_prewrite`) is what actually catches held-out text in any field — run on every `new`. Input 1 fails → the test goes back to its lane, not into the round. A behaviour you
   could not produce goes in with `"outcome": "not_produced"` — the page warns the owner it is
   unrehearsed, never presents it as an expected pass.
2. **Write the draft** (`live.py schema` prints the full JSON schema). Leave `id` empty; test ids are
   short (`T1`, `T2`) and get the round prefix. Per test:
   - `context` — what the profile's `context_label` names (e.g. the chat or session to open), so a
     later look finds it. Only when the profile has a label.
   - `continues` — the id (`T1`) of an EARLIER test of this round whose chat/session this one goes
     on in; the page says "continues after T1". Never two tests sharing a context without it.
   - `steps[]` — `do` (what to do) · `type_text` (EXACTLY what to type/run/open; the page copies
     it without decoration, so «» │ ` and invisible or line-break characters are refused) ·
     `look` (where to look) · `kind` (optional: one of the profile's `step_kinds`, checked). A
     value the repo may not hold (a real account handle, a secret) is NEVER written: the step
     says WHAT the owner supplies in `owner_fills` (a description, never the value — nothing
     can check that for you) and the page shows it as a highlighted note. A multi-turn test may
     give a step its own `pass_when` + `fail_when` (+ optional `void_when`), under the test's
     rules, each scope on its own (turns differ: «1 item» may be PASS after turn 1 and FAIL
     after turn 2). The owner still marks
     the TEST once; a failing step is reported in "what I saw".
   - `pass_when` and **`fail_when`** — both name the string on screen. `fail_when` is REQUIRED: a
     step that cannot fail is not a step. A «quoted literal» of `pass_when` may not also appear in
     `fail_when` / `void_when` (normalised for case, width and spaces) — that literal would pass on
     the defect path too.
   - `void_when` — what makes the run not count (a known separate defect, a down service).
   - **A test that rests on live data** ("a day with 0 rows") goes stale overnight: late data arrives, and
     the owner marks a FAIL that was never a defect. Build the condition on a fixed input, or put the
     check in `preconditions` as a step the owner runs that day, with the value that voids the test.
   - `why` + `item_refs` — the item ids it closes; `parent` = the round it re-runs (`CT-MMDD-n`).
   Round level: `title`, `what` (one sentence), `est_minutes`, `preconditions` (restart, model,
   flag — the owner ticks each).
3. **Write it:** `python3 .claude/keel_board/live.py new <draft.json> --author <your name>`.
   It validates BEFORE anything exists, runs `live_prewrite` if the project set one (fail-closed: a
   refusal or a command that cannot run writes NOTHING), allocates `CT-MMDD-n` atomically, records
   the serving commit, and writes `reports/live/<date>_<id>/round.json` once. A round is frozen: a
   fix or a re-run is a NEW round with `parent` — the old round's unmarked tests turn STALE (greyed,
   refused by the server). A round left with NO result (every test stale, none marked) drops off the
   page's lists and its child stops naming it; a "show stale rounds" box brings it back, `#<id>`
   still opens it, and the file stays on disk.
4. **Point, don't paste.** Tell the orchestrator (a worker) or the owner (the orchestrator) ONE line:
   the round id + the page link `http://127.0.0.1:<port>/#<id>` (`make board`, `make board
   PORT=N` when the default port is taken — the server prints a free one; the Live rounds tab
   works without a board snapshot). The round content is the file — never repeat it in chat.
5. **Read the result back:** `python3 .claude/keel_board/live.py status <id>` — the latest mark per
   test with what the owner saw, any verdict given while a DIFFERENT commit was served (or the app
   paths were dirty), and the `git add` line for the verdicts file. The ORCHESTRATOR then flips the
   items from the verdicts (no auto-flip — a fail may be a bad step, not a bad fix) and commits the
   verdicts file at sync. The board server never commits.

## The page (Live rounds tab of `/keel-board`)
Open rounds first with progress, then finished ones (searchable by item id, round or title). In a
round: a red banner when the APP changed since the round was written (`live_app_paths` differ
between the round's commit and now — a later commit that left them alone is only a grey note;
without app paths any other commit is red) or the app paths are dirty; the
precondition checkboxes; per test the context and copy boxes (labelled by the profile), owner
notes, per-step outcomes, the outcomes, and PASSED / FAILED / DOESN'T
COUNT / skip — FAILED and DOESN'T COUNT need "what I saw on screen", skip needs a one-word reason.
Every mark is appended with time, commit and dirtiness; the history shows all of them, the latest
counts.

## Settings — `.claude/keel-board.json` (project-owned)
- `live_profile` — the scenario (step 0). Required for `new`.
- `live_authors` — who may run `new` (empty = anyone).
- `live_prewrite` — fail-closed command run on the candidate round's path before anything is
  written (e.g. a held-out leak scan); a refusal or an unrunnable command writes nothing.
- `live_app_paths` — the paths whose uncommitted changes a mark records with its commit.
- `live_freshness` — **contract:** called with a `round.json` path as its LAST argument, it prints
  one stale test id per line on stdout and exits 0; a non-zero exit or an unrunnable command means
  "nothing stale". Use it when the project can tell a test was overtaken (its item re-delivered
  since the round was written). A gate that reads an older Markdown recipe needs an adapter that
  reads `round.json` (`tests[].id`, `tests[].item_refs`).
- `reserved_ports` — ports the board server never binds (the product's own).

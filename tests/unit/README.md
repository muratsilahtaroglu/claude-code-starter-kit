# unit/ — why each test exists (one line per file, added with the file)

<!-- `test_<name>.py` — what it guards + origin (phase/bug). Example:
`test_scoring.py` — scoring edge cases: 0-price, missing fields (phase 2; the silent-NaN bug).
Write no test COUNT here: it went stale twice, and `pytest --collect-only -q` knows it. -->

`test_keel_hooks.py` — the kit's own hook regression matrix (block-dangerous, incl. the
FOREGROUND wait-loop rule — one-line and multi-line `until/while … sleep` blocked, a heredoc BODY,
a short boot poll and every background call allowed, the background flag never hides another rule;
the sleep must be in THE LOOP'S OWN body (not after it, not in quotes), a loop ended by `&` passes,
`bash <<EOF` / `bash -lc` / `then while` / nested loops block; do/done count only in command
position and a sleep in the CONDITION counts; a 100 KB command parses in well under 5 s and rule 1
still blocks it; a missing, raising or hanging helper switches off rule 5 ONLY ·
owner-guard · reground TASKS parsing + repo invariants · the workspace-trust check that names
allow rules withheld until the trust dialog is accepted, silent when trusted, when there are no
allow rules, or when the config is unreadable · the review-DECAY check: an old delivery is named
with its age, a fresh one is silent, the threshold is keel-caps-tunable, uncommitted evidence has no
age yet · the retirement-candidate signal names the oldest unpromoted LESSONS entries only near the cap
· the ADR orphan check names an uncited Accepted decision, spares a cited or merely Proposed one and
the template's status alternation · the audit clock's marker parser: prose after the sha never
contributes hex, an unreadable marker says so instead of counting all history, a missing one does not;
the audit threshold is AUDIT_COMMITS-tunable · copied memory roots: a worktree of THIS repo gets the
structural fix and never an exclude (any exclude blinds sessions inside it — probed), a scratch copy gets
tidy-or-local-exclude, no suggestion ever covers the root, submodules / nested clones / `<area>/CLAUDE.md`
stay silent (the walk stops at any nested `.git`; under scratch/ a clone root is one copy), a worktree under scratch/ withdraws the scratch exclude,
worktrees are found via the COMMON git dir, the covered check uses picomatch semantics · the git-level
`strip-worktree-memory.sh`: linked worktrees lose CLAUDE.md + rules on disk, the main checkout never,
commits keep the files, a conflicted merge is re-stripped by post-commit, a local edit is never deleted,
a recreated file is made visible, a subdirectory run never strips the main checkout, non-ASCII rule
names strip, a per-worktree opt-out marker restores one worktree · an ADR cited in a NUL-bearing file still counts ·
`agent-memory.sh`: a worker gets only its own lane memory on every SessionStart source, the orchestrator its
role memory plus an index (never lane bodies), solo/unmapped/odd ids/missing charter/empty file stay silent,
an agent name is never a path, an overflow prints whole lines plus a warning, the WHOLE output stays under
the 10k hook-output limit even with 60 lanes, non-ASCII lane names under any locale and a 200-char agent name
(sizes are bytes, index ≤ 20 lines + "more"), AGENT_MEMORY=0 disables the body while leading zeros keep a value and an empty value keeps the default, a huge cap value is quiet, a caps
file without a final newline is read, a memory file without one does not glue onto the index, a symlinked
memory.md is ignored, numeric-looking ids match as strings, and the hook is registered for every source). Origin: three security bypasses shipped
while eleven commit messages claimed a verified matrix — every one had been run in a session and
thrown away (`reports/2026-08-18-hook-audit.md`). KIT-OWNED: `/keel-update` replaces
`test_keel_*.py`, so never put your project's tests in that name.

`test_keel_telemetry.py` — the kit's observability layer (ritual-log agent tagging ·
probe isolation · Stop-hook traces · the duplicate detector's signal · /keel-stats reporting a
silent event kind as an INSTRUMENT gap). Origin: a false "hooks are double-firing" warning that
ran at every session start for two days, caused by test runs writing into the live telemetry
(`reports/2026-08-19-observability-audit.md`). KIT-OWNED — `/keel-update` replaces `test_keel_*.py`.

`test_keel_context_cost.py` — the token-cost instrument `make context-cost` (a Bash call
matching a settings `ask` rule (git push, also inside `&&` chains) is WAITING FOR APPROVAL, not tool
time, and has its own report column · duplicate
per-content-block lines count once · baseline = first call after start or compaction · per-agent
attribution via the identity map · 1-hour cache writes priced above 5-minute ones · date window ·
memory measured from the transcript, disk fallback labelled · an empty window is an instrument
question · CLI + date validation · transcript-folder slug · the review's regressions: a window starting
mid-session, a `changed` instructions DELTA, a replayed compact boundary, sub-agent runs, `<synthetic>`
lines, first-line identity, workflow sub-agents + a sub-agent-only window; SPEED: each gap goes to the line
that ends it, a 20-min model gap is idle, sub-agent time sits beside its parent never added, test
receipts counted without their sidecars, a question to the owner is waiting not tool time; the verifier round: a backdated compaction summary is a boundary, injected meta lines and interrupts end no turn, answer time leaves response time, Monitor is waiting, replayed lines count once, the clock never runs backwards; round two: cron wakes, the caveat line before a typed command, older IDE-prefixed prompts, prompts queued while the agent works; a parked session's days are idle, every wait capped at 1 h). Origin: the 2026-12-02 measurement that
memory files were ~11% of per-call context on two field teams — a decision that size needs a pinned
instrument. KIT-OWNED.

`test_keel_star_topology.py` — the star wall for agent teams (worker→worker blocked
incl. the `[ref]` disambiguator · worker→orchestrator and every off-roster target allowed · solo
projects untouched · fails open · the block is logged with @attribution). Origin: the message-driven
team design of 2026-08-19 — a permission rule cannot express "by target", so the topology had to
become a hook (`reports/2026-08-19-agent-team-messaging.md`). KIT-OWNED.

`test_keel_live.py` — live rounds (`/keel-live-round`) and the board server's one write route:
a step must be able to FAIL · a ✅ literal may not also sit on the fail/void path (case- and
space-folded) · rehearsal inputs must be two different inputs, never the owner's `type_text` ·
`type_text` is one copyable line · atomic `CT-MMDD-n` allocation, a frozen `round.json`, nothing left
behind by an invalid draft · `live_authors` · fail-closed `live_prewrite` · verdicts appended with
the server's own identity, commit and app-path dirtiness · a child round makes unmarked tests STALE
and the server refuses them (409) · POST guards (token, Host, Origin, content type, size) · the
page and `/api/live` work without a board snapshot · `reserved_ports` · the project's own
scenario (`live_profile`: required, its rehearsal mode, frozen labels, step kinds; `ref` mode needs
the leak scan) · inputs by reference · `owner_fills` · step-level outcomes · legacy `chat_name`
rounds. KIT-OWNED.

`test_keel_board.py` — the human work board (`/keel-board`: item-id spellings from the
field (`me137r2`, `CO-LO r9`, `ka4/1`, `E-abs`) with git shas and plain words rejected · free-text
id columns · TR/EN status tokens + a project's own map · index status as the last field, inside
backticks or a dated `closed … verdict` · the assigner line at a line start, mid-line after `·`,
with or without a colon, `atama` in prose ignored · the FIRST actor named is the assigner
(`@orch (owner away)` is the orchestrator; a relayed "on the owner's choice" is the owner; an
@tag resolved against the roster) · the canonical `origin:` line (exactly one token) and `requested by @lane` win; free text only fills a gap ·
dates inside file names (`_fix_2026-…`, where `\b` never fires) so a newer round beats an older
closed line, while on the SAME date a closed/rejected verdict outranks an open or status-less line · another item's cited spec is evidence, not this item's record · free-text words
(`re-run`) never become ids, duplicate TASKS ids warn · board REQUESTS: a `[proposal]` tag is recorded,
a delivery log is not a proposal · one synthetic team project merged end to end (TASKS + index +
unindexed spec found by name + status file + review credit) · unreadable lines counted, never
silent · schema file in sync · the server: only in-repo `.md`, no symlink/dotfile/secret name,
strong secret words anywhere in a name but `token-budget`/`key-decisions` readable, secret-named dirs and plurals, in-repo symlinks, Host-header check, read-only, busy port is a
message, `.keel/` self-ignoring, serves the snapshot and never rebuilds it). Skips visibly without
pydantic (`make tools-install`). Origin: the first live run against two field projects (2026-12-02)
found the assigner on 3 items until the mid-line spelling was matched (then 87). KIT-OWNED.

`test_keel_test_receipt.py` — the test receipt (`make test` / `make test-check`), the read-set
recorder and the network guard (the cases a review would otherwise RE-RUN for). KIT TESTS: the
default selection skips `test_keel_*` while the kit tooling (non-ignored `.claude/`, Makefile,
.gitignore, test config, conftest, the kit tests, env) is unchanged since their green run, and
includes them on any change of each kind (a new project test file and a README edit too, named in
the output; a symlinked kit path always includes them; a secret-named file is keyed by salted HMAC,
never a plain hash, in the stamp); ritual state (`.claude/last-audit`) is not tooling; a red
run never stamps; `KIT=1` and an explicit selection are never narrowed; a skip-mode gate settles a waiver. Inputs: uncommitted
and untracked files, ignored local config under `+config`, symlink targets, nested repos, files the
command names (never option DIRECTORIES), no crash on unreadable files. READ SET (the open class):
a flat-layout root module, a `pythonpath` ini dir, a helper one package up, code imported from
outside the repo, a module a conftest imports before the hook is armed, data read by path and a NEW
file in a listed folder all invalidate; listings during collection do not; a receipt without a read
set is never reused; xdist workers report theirs; a conftest reading config at IMPORT time, a
parametrize over a glob that gains a case file, a SQLite db, a temp-dir file (direct or via an
in-repo symlink), and a file read then rewritten all count; a file that changed or vanished WHILE
the tests ran (content hashed after the run would lie) poisons the receipt. Env: the full pytest command,
`PYTEST_ADDOPTS`/`PYTHONPATH`, the venv's own interpreter and its packages incl. the user site, no
secret value stored (`*_PW`, `*_DSN`; `user:pass@` stripped), `.env` as a salted HMAC (an identical copy in another worktree keys alike, the value is never stored), wrappers that hide
the interpreter refuse reuse, the probe never runs repo code. Verdicts: red, all-skipped,
inputs-changed-mid-run (even if reverted) and log-disowned receipts are never reused; `-qq` and an
ASCII stdout cannot blank or redden the trailer; `external_input` counted by pytest; owner waivers
stay open until a green GATE run; worktrees share receipts with absolute log paths; non-git dirs
work; an inputs-changed verdict NAMES its file (run and check). FROZEN runs (team repos): a live edit
made while the tests run does not spoil the receipt, the frozen tree holds uncommitted, untracked and
deleted files, ignored data is read live and its change is caught, no commit → nothing runs, the
throwaway worktree is removed; a uv venv without the user site skips the user-site case. `keel_netguard`: a swallowed blocked connect/lookup/sendmsg fails the test, an attempt in
session teardown, at interpreter exit or in an xdist worker fails the RUN, a nested pytest does not
inherit the report channel, and loopback, AF_UNIX, the own hostname and `@pytest.mark.network`
(incl. its module fixtures) pass. Marked `slow` (nested pytest runs). Origin: two field projects
(2026-12-11) — review/GO re-runs of the deliverer's suite caught 0 defects at ~3-5x cost per item,
a gate log lost its summary to `-q`+`-q`, and a placeholder key silently routed every run to a
remote catalog (~20 min/run); every false-reuse case here came from three adversarial verifier
rounds (seven). KIT-OWNED.

`test_keel_temp_copy.py` — the throwaway-copy tool (`.claude/temp-copy.py`): a copy goes away after success,
an error, a signal and `kill -9`; nothing without the tool's marker is deleted; secrets are never copied or opened;
`check` names what only a copy holds; the SessionStart line and its limits.

`test_keel_team_addresses.py` — the identity→address resolver (healthy lane · closed
window · reverted display name flagged as NAME_MISMATCH not death · one session-id in two windows ·
unregistered live session · per-identity aggregation so a stale dead row beside a live one stays
quiet · twins of one session id told apart by START TIME (newest live, older LEFTOVER, unknown never called one) · the SELF check that tells THIS window its address diverged).
Origin: the 2026-08-19 "name unreachable ≠ session dead" incident and the 2026-09-03 two-VS-Code-
builds twin case; resolver backported from the field project's `scripts/team_addresses.py`. KIT-OWNED.

`test_keel_launch_wrapper.py` — the resume-keeps-its-name launcher (identity map names
a resumed session · separate-arg `--resume` form · transcript `agent-name` record as fallback · map
wins over transcript · new sessions, explicit `--name`, unknown sids pass through untouched ·
unsafe map tokens never injected · fails open when the config dir is missing · never writes stdout · the opt-in trace records both
branches and is never created by the wrapper).
Origin: measured 2026-09-03 — `/rename` lands in the transcript but a `--resume`d process comes up
`nameSource=derived`, so the agent name vanished on every reopen; the fix was then confirmed
through the real IDE (three reopened tabs came up `nameSource=user`). KIT-OWNED.

`test_keel_citation_gate.py` — the provenance gate (a committed citation is clean · a
note on disk but not in HEAD is a GHOST and the finding names who cites it · a report swept into
`done/` still resolves · `..` is normalised before git is asked · a gitignored path is a THIRD class — never a ghost, silent alone, printed as context beside a real finding · a leading separator stops a foreign path's tail being read as a repo path (mutation-tested) · an unresolvable path is
counted, never dropped · the allowlist silences a deliberate absence · a non-repo is a silent no-op).
Origin: `git commit -- <folder>` skips an untracked file in it WITHOUT erroring, so a record keeps a
reference the artefact never earned; measured on a live project where the class repeated three times
in one day under a written rule, which is why §6.18 became a gate (§10.38). KIT-OWNED.

`test_keel_compact_check.py` — the one-call freshness gate `/keel-compact` runs (a fresh project passes and still prints the human step · one huge line is RED under the line cap · top-block date incl. a date-range heading · STALE-DISK debt · `## Now` counted per lane · Review line without a note · ghost citation · instrument fault fails CLOSED · a project-owned entry-budget or script-style citation gate never faults or passes silently · a worker's STALE-DISK marker is not the orchestrator's debt · caps values parse like the bash reader · defaults equal the SessionStart hook's · one existing path cannot vouch for a missing note · a raised line cap scales its KB default, in both readers · an unreadable STALE-DISK marker is not settled). Born from a ritual that cost up to 59 tool turns.
`test_keel_entry_budget.py` — the per-entry budget for the always-imported boards plus the per-LINE cap on every always-loaded root file (the scope axis on an agent team: a NEW LESSONS entry (or a reworded first line) needs [all]/[orch]/[lane:<agent>] on its first line, a lane tag must name a charter, old entries and solo projects pass, root LESSONS only; the line axis: a new over-token line cannot hide behind an old over-character one · fail-open on a malformed payload · relative paths resolve against the root · a new long HANDOVER line blocks · shortening passes and lengthening blocks (dominance) · a second long line beside a longer one blocks · tunable and root-only · rules/CLAUDE guarded; the entry axis: oversized new entry
blocked · the fold-in blind spot closed (an Edit with no dated line that grows an entry past budget)
· shrinking always passes · pre-existing backlog never blocks unrelated edits · per-file caps tunable via
keel-caps · --check baseline auto-lowers and never auto-raises · the same gate over TASKS.md board
items, whose lane `### ` headings end an entry and whose doctrine-header bullets are not entries · a fenced code block is neither an entry nor
padding for the one before it).
Origin: a live project measured 450→1039 LESSONS lines in five days from entries GROWING, not
multiplying — raising the file cap "was never enough"; the same disease then showed on its board
(12 `## Review` items in 211 lines), so one hook guards both files. KIT-OWNED.

`test_keel_agent_identity.py` — agent-team identity resolution in the reground hook (the
resolved session's mapping date touches to TODAY on every SessionStart · other lanes' dates are
left alone · an unmapped session id never fabricates a row · the Session-id line still prints ·
solo projects with no team are a silent no-op). Origin: a VS Code restart left the session id and
mapping intact but reset `/list-agents`' display name, and the orchestrator misread "name
unreachable" as "session dead" (`docs/steering.md` "Addressing: the session name IS the address").
KIT-OWNED.

`test_keel_adopt.py` — the `/keel-adopt` copy command, run as written: no kit reports, README, license or git-ignored local files reach the project (2026-12-22: a dry run carried 268 local files).

`test_keel_team_rules.py` — the team rules (§10.40–42, `rules-team.md`) load only where there is a team:
a team whose CLAUDE.md lacks the import is told to read them at startup, resume AND compact · a solo
project and a wired team hear nothing · the size gate counts the file only when imported · every rule
number 0–42 is still in `rules.md` and every `§N.M` citation points at one. Origin: the outside review
of 2026-12-22 (`reports/2026-12-22-outside-review.md`). KIT-OWNED.

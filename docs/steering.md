# docs/steering.md — which Claude Code mechanism for what

Claude Code offers several ways to steer an agent; each has a different context cost, authority, and
compaction behavior. Put each instruction in the RIGHT one instead of piling everything into `CLAUDE.md`.
(Reference: Anthropic, ["Steering Claude Code"](https://claude.com/blog/steering-claude-code-skills-hooks-rules-subagents-and-more).)

| Mechanism | What it's for | Loads | Survives compaction? | Authority |
|---|---|---|---|---|
| **`CLAUDE.md`** (root) | **Facts**: build commands, layout, conventions, the always-true rules (via `@`-imports) | every session, in full | ✅ re-injected from disk | guidance |
| **`.claude/rules/`** | Constraints; **path-scoped** ones (with `paths:`) load only for matching files | unscoped: always · scoped: on match | unscoped ✅ · scoped ❌ (until a match is re-read) | guidance |
| **`.claude/skills/`** | **Procedures** you want to watch/steer in the main thread (deploy, handover, review) | name+desc always · body when invoked | ✅ invoked bodies re-injected (to a budget) | guidance |
| **`.claude/agents/`** | **Side tasks** whose intermediate output would clutter the thread (deep research, audits, verification) | name+desc always · body only when called | isolated context — bypasses main compaction | guidance |
| **`.claude/hooks/`** | Things that must happen **deterministically** (block a command, snapshot, re-ground) | on lifecycle events | ✅ runs outside the context window | **enforced** |
| **`.claude/settings.json` permissions** | Hard **allow/deny/ask** on tools (deny reading secrets, ask before push) | always — but see the trust note below | ✅ (deny/ask); allow needs trust | **enforced** |
| **`.mcp.json`** (repo root) | **External tool bridges** (MCP servers: DB, browser, internal APIs) — project-level, git-tracked | approved servers at session start | ✅ config on disk | tool access |

**An `allow` rule is INERT until the workspace is trusted — and nothing tells you.** A project's
`permissions.allow` GRANTS capability, so Claude Code withholds those rules until the workspace trust
dialog has been accepted for that folder ("Is this a project you created or trust?"); `deny` and `ask`
are unaffected, because they only restrict. The trust is keyed on the **git repository root** and does
NOT reach into a nested repository: trusting `~/work` does nothing for the clone at `~/work/app`, which
must be trusted on its own. The symptom is silent and easy to misread — every command still prompts, so
people answer "allow for this session" instead, which works until the process restarts and then all of
it is gone at once. Field case 2026-09-03: a five-agent project had 31 allow rules and
`hasTrustDialogAccepted: false`; the rules had never once applied, and the day every window was reopened
the crew started asking for permission on everything.

Check it before blaming the rules: `python3 -c "import json,os;d=json.load(open(os.path.expanduser('~/.claude.json')));print(d['projects'].get(os.getcwd(),{}).get('hasTrustDialogAccepted'))"`.
`false` or `None` means your allow list is decoration. Accept the dialog in an interactive session
started in that repo. (Docs: "Project allow rules and workspace trust".)

## Rules of thumb (from the Anthropic guidance)
- **"Every time X, always do Y"** or **"never do X"** → a **hook** or a **permission**, not a `CLAUDE.md`
  line. Instructions are probabilistic; only hooks/permissions are guarantees.
- **A 30-line procedure** → a **skill**, not `CLAUDE.md`. Facts go in `CLAUDE.md`; procedures go in skills.
- **A file-specific constraint** ("migrations are append-only") → a **path-scoped rule** so it stays out
  of context during unrelated work. Must it survive a mid-task compaction? → a **`paths:`-scoped
  skill** (invoked bodies re-inject, ≈5k/25k budget; a path rule waits for the next file match).
- **A read-heavy side investigation** whose details you won't reference again → a **subagent** (it returns
  only a distilled summary; the raw exploration never enters your main context).
- **Keep `CLAUDE.md` under ~200 lines** and treat it as an index pointing to the above, not a manual.
  An unscoped rule is mechanically identical to `CLAUDE.md` content: always loaded, always costing tokens.

## How Keel maps onto this
- **Always-on discipline** (`rules.md`, `HANDOVER.md`, `LESSONS.md`, `TASKS.md`) → `@`-imported by `CLAUDE.md`.
- **Procedures** → skills: `/keel-continue` (decide and continue after a compact/cold start/wake: cross-check the
  auto-loaded memory against PLAN.md + git → a "where you left off · in-flight · warnings · next step"
  brief; read-only in a worker/solo run, so even co-agents may run it — the ORCHESTRATOR branch instead syncs boards, routes Review and assigns, and writes (§10.42)),
  `/keel-agent-team-create` + `/keel-agent-team-start` (same-machine agent team: owner-only
  roster/charters · per-chat identity that survives compaction via the session map — see "Agent
  teams" under Multi-user below), `/keel-team` (human team on different machines: owner-only one-run
  setup of the whole Multi-user playbook),
  `/keel-handover`, `/keel-phase-review`, `/keel-research`, `/keel-adopt`, `/keel-distill`, `/keel-update`
  (pull the latest template with per-file approval), `/keel-audit` (rules-compliance spot-check when due),
  `/keel-plan` (phase map: status table + regenerated Mermaid DAG in `PLAN.md`), `/keel-compact`
  (pre-compact bundle: refresh the disk via `/keel-handover`, verify freshness, hand off to `/compact`),
  `/keel-pilot` (staged bulk-run gate: declare thresholds → smoke → gold-set validation → ramp → acceptance),
  `/keel-autopilot` (gated autonomy for one session: phases advance back-to-back, every gate still runs the
  full `/keel-phase-review` with real evidence, commits are local, pushes batch for ONE approval),
  `/keel-tidy` (layout-hygiene sweep, rules.md §3.10: stray/obsolete files triaged with evidence +
  approval — module-ize · delete [git is the archive] · `scratch/archive/` · gitignore the class),
  `/keel-board` (the human work board: who assigned what, who did which part), `/keel-live-round` (the owner's
  hands-on test round, marked on that board), `/keel-stats` (which rituals ran, how often), `/keel-pulse` (token cost,
  speed and test load, this window against the last).
- **Side tasks** → subagents: `researcher`, `verifier`, `auditor`, and the owner-triggered `observer`
  (`.claude/agents/`).
- **Guarantees** → hooks (`block-dangerous`, `compact-gate` (blocks a stale manual `/compact`),
  `pre-compact-snapshot`, `session-start-reground`, handover reminder, `plan-phase-nudge`,
  `owner-guard` (multi-user: blocks non-owner governance edits AND non-owner `git push` to main,
  armed by `.claude/project-owner`)) +
  `settings.json` permissions. Plus `ritual-log` telemetry: every Skill-tool invocation, every
  user-typed command (custom via `UserPromptExpansion`; built-ins like `/compact`/`/model` only
  via `UserPromptSubmit` — first token only, prose never logged), compact boundary
  (manual/auto), session start and hook BLOCK is appended to `.claude/ritual-log` (git-ignored,
  self-trimmed). **`/keel-stats`** renders it into `reports/ritual-stats.md` — PLAN.md-style
  colored Mermaid interval boxes + a counts table. **`make context-cost`** (`.claude/context-cost.py`)
  answers the cost question from the session transcripts — per agent: calls, context re-read per
  call (mean/p90), the post-compact baseline, the measured always-loaded memory and its share,
  price-weighted cost shares, and how much context sits above a window cap. Measure BEFORE cutting
  memory files: on two field teams memory was ~11% of the per-call context and the working context
  (250-280k mean on a 1M window) carried the cost; `SINCE=`/`UNTIL=` dates compare a change.
- **File-local constraints** → optional `.claude/rules/` (see the example there).
- **Task-scoped lessons (three tiers)** → `LESSONS.md` keeps only the ALWAYS-relevant core plus an
  `## Index` router (one line per graduated cluster: what → where → when it loads); file-scoped
  lesson clusters graduate to `paths:`-scoped rules — or `paths:`-scoped skills when they must
  survive compaction — and domain facts go to docs. Why this shape and not a note graph or RAG:
  `research/{articles,web}/findings.md` + the field audit `reports/2026-08-17-lessons-scope-audit.md`
  (a focused context measurably beats a full one CONTAINING the same facts; index+scoped-bodies is
  the only pattern the platform ships and enforces).

## Language: machine surfaces vs human surfaces (rules §9.31)
Split by READER, not by project. `HANDOVER.md` · `LESSONS.md` · agent-team worker boards are read by
SESSIONS and `@`-imported every time → **English by default**, because every line is a permanent
always-on token cost (a project may pick another language in an ADR). `TASKS.md` · `PLAN.md` · `reports/team/*` · `docs/` are read by
PEOPLE (the owner reviews and answers there) → the **project language**. Two carve-outs: the user's
verbatim wording may stay quoted in their language inside an EN line, and anything needing an owner
decision is raised in CHAT in the project language even though the file line is EN. Adopting this
mid-project: never bulk-translate — `/keel-distill` converts lines as it rewrites them.

## Auto memory vs Keel memory
Claude Code also keeps an **auto memory** per project (`~/.claude/projects/<project>/memory/` —
`MEMORY.md` index + topic files, on by default): the assistant's own private notes. It is
**machine-local** — it never enters git, so teammates and CI never see it. Division of labor:
auto memory = one person's scratch recall; **anything the team must know goes to `LESSONS.md` /
`HANDOVER.md`** (git-shared, `@`-imported, cap-controlled). A team-relevant lesson that lives only
in one machine's auto memory is a lesson the team does not have.

## Headless `claude` calls from inside the repo (trap)
A script or LLM-provider that shells out to the `claude` CLI **with cwd inside the project** (benchmark
runners, LLM judges, batch jobs) starts a FULL Claude Code session per call: SessionStart hooks fire
(`.claude/ritual-log` fills with `session-start startup` lines), and `CLAUDE.md` + its `@`-imports
(~500 lines of constitution) load into EVERY call — per-call token cost, plus the callee model reads
your project rules (judge-bias risk in eval pipelines). Run such calls from a neutral cwd outside the
repo; a burst of same-minute `session-start startup` lines in the ritual-log is the telltale.

## When compaction fires — the main cost lever (measure, then tune)
Every API call re-reads the whole context from cache, so cost ≈ calls × context size. Measured on two
field teams (`make context-cost`): mean context 254–281k per call on a 1M window, auto-compaction near
365–384k, post-compact baseline 112–142k, memory files ~11% of the context. Shortening memory files
moves a few percent; WHEN compaction fires moves the bulk. The knob (Claude Code docs, model-config /
env-vars): `CLAUDE_CODE_AUTO_COMPACT_WINDOW=<tokens>` (min 100000, capped at the model window) —
project-wide via the `env` block of `.claude/settings.json` (applied once the workspace is trusted);
it overrides each developer's `/autocompact` / `--autocompact` choice. Settings form: top-level
`autoCompactWindow` (all models) or `modelSettings.<model>.autoCompactWindow`. The default `auto`
window on a 1M model is 400k (compacts near ~367k — the field's 365–384k). Avoid
`CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` on 1M models outside cloud sessions: per the docs it also makes the
default window 1M.
- **No kit default** — the trade-off is project-specific: a smaller window means more compactions,
  each one a summary to write and a working set to rebuild; Keel's memory discipline is what makes
  them cheap, and a project with weak handovers pays in re-work instead.
- **Protocol:** record `make context-cost` (baseline), set the window on ONE lane or a few days, then
  `make context-cost SINCE=<day>` — compare mean context, cost shares and compactions, and note any
  quality complaint (re-reads, lost thread). Keep the change only if the cost fell and the work held.
  Rough expectation, unmeasured: the mean sits near (baseline + window) / 2. Keep the window well
  above the post-compact baseline (`make context-cost` prints it; 112–142k in the field) — the docs
  warn a window too small "can refill right after each compaction".

## Copied memory roots inside the repo (token trap)
Claude Code loads a subdirectory's `CLAUDE.md` + its `@`-imports + its `.claude/rules` the moment a
session touches a file there. A git worktree or a `scratch/` copy INSIDE the repo is therefore an OLD
copy of the whole memory loaded on top of the real one — measured on a field team at ~50k tokens per
touch, ~350 loads over 322 compactions (`reports/2026-12-02-nested-memory-probe.md`).
- **Worktrees: structural fix only** — create them OUTSIDE the repo (`git worktree add ../<repo>-wt/<id>`),
  `git worktree move` an idle one, `git worktree remove` a finished one. **No `claudeMdExcludes` is
  safe for a worktree** (probed): in `settings.json` it is checked out into the worktree, and in
  `settings.local.json` it is still read by a session started INSIDE the worktree (Claude Code
  resolves local settings to the canonical repo root) — either way that session loses its own memory.
  Worktrees that MUST stay inside the repo: `.claude/git-hooks/strip-worktree-memory.sh`, installed as
  `post-checkout` + `post-merge` + `post-commit`, marks `CLAUDE.md` + `.claude/rules/*.md` skip-worktree
  in LINKED worktrees only and deletes them from disk — commits still carry the files, `git status`
  stays clean, the main checkout is never touched (probed: 16 git steps incl. a conflicted merge, plus
  a Claude session that touched the worktree and loaded no copy). Cost: a session started INSIDE such
  a worktree has no project memory — use it only where sessions always start at the main checkout.
  It never deletes a file that differs from the index (a local edit is kept, with a warning), and in
  a bare-repo layout every worktree is linked, so none keeps memory.
- **Scratch copies** are stale leftovers: `/keel-tidy` them; or, if no session ever starts inside
  `scratch/`, `.claude/settings.local.json` → `"claudeMdExcludes": ["/abs/path/to/repo/scratch/**"]`
  (ABSOLUTE — relative globs never match; matched with picomatch: `*` stays in one path segment).
- The SessionStart hook names both kinds with the fix; submodules, nested clones of other repos and
  deliberate per-area `<area>/CLAUDE.md` files are not copies and stay silent.

## MCP (external tool servers)
The kit ships **no MCP servers** — the discipline layer needs none (files + bash + hooks cover it).
MCP itself is often essential (semantic search, vLLM endpoints, DB bridges…); what Keel standardizes
is **where each server lives**, by who needs it:

| Who needs the server | Where it goes | Why |
|---|---|---|
| **Only this project** (its own DB/API) | **root `.mcp.json`** (rules.md §5.13) | git-tracked, reviewed like config, teammates get it with the repo |
| **You, in every project** (your personal toolbelt) | `claude mcp add --scope user` | written ONCE into your user config, available machine-wide — never re-written per project |
| **A team / several machines**, versioned | a small personal **MCP plugin** in your own marketplace | one `/plugin install` distributes + updates the whole set centrally (needs marketplace access — blocked networks fall back to the row above) |

So "rewriting the same MCP config in every project" is the one option that should never happen.
The plugin-bundled variant (an `.mcp.json` at a plugin's root, as drawn in ecosystem diagrams) is that
third row — *distribution*, not project config. Agent Teams and observer agents remain experimental:
watch, don't build on them.

## Multi-user: owner vs developers (optional — off by default)
Single-user projects: skip this — no file, zero cost. When helpers join, the FOUNDER declares ownership
by writing **`.claude/project-owner`** (one line: the owner's `git config user.name`; a bootstrap run by
someone else ASKS who the owner is, never assumes). One-run setup of everything below: **`/keel-team`**
(owner-only wizard — members/@tags, contribution model + host wall, caps, author folders, team doc).
Roles from then on:
- **Owner (founder)** — the only one who changes GOVERNANCE: `PLAN.md` (the plan itself + assignments),
  `rules.md`, `CLAUDE.md`, `docs/architecture.md`, ADRs, `.claude/` config. Assigns work by tagging
  TASKS items `(@name)` / the PLAN `owner` column, then pushes.
- **Developers** — pull, work ONLY their `@name` (or unassigned) items, mark them `[x]`, add
  `## Discovered` lines, write their own HANDOVER blocks (headings carry `@<git user.name>`), append
  LESSONS. Their sessions: the re-ground hook prints the role line; `/keel-autopilot` STOPS at
  foreign-owned items; the **`owner-guard` hook BLOCKS governance edits** (exit 2, propose-to-owner
  message). Ritual surfaces stay shared — a session that cannot write HANDOVER/LESSONS/TASKS cannot
  run the discipline at all.
- **Review loop (owner verifies developer work — file-first, four states, rules §10.40/41)** — a
  developer's finished T2 item (T0/T1 close straight to the index, §10.41) is MOVED, not deleted, to
  a TASKS `## Review` section at their handover,
  and the line NAMES its evidence file (`- [x] ... (@dev) — evidence:
  reports/team/<@dev>/<task>_fix_<date>.md`). **A chat summary is not a delivery:** the re-ground hook
  flags pathless lines AND files missing on disk. Each delivery walks `wip → delivered → verified
  (owner part: <one sentence>) → closed <date> accepted|rejected`, mirrored in the
  `reports/team/README.md` index — the team's review TODOLIST ("what's finished under @X" = the `[x]`
  lines in their section). Review ROUTING is the orchestrator's alone (the owner's main session, or
  the leader agent of an agent team): the deliverer never picks their own reviewer; the MECHANICAL
  half (probes on unseen inputs, parity scripts, source reads — the suite is READ via `make
  test-check`, never re-run per review; the gate runs it fresh) is delegated to a verifier
  subagent/reviewer whose written report flips the line to `verified — owner part: <…>`; the owner
  performs that one named human step (§10.41 probe included), then **accepts** (delete → owner's
  HANDOVER (a); index `closed <date> accepted`) or **rejects** (back to `## Now`, one reason line,
  index back to `wip`). Phase grain needs no extra machinery: PLAN.md is governance, so a developer
  cannot flip a phase — the owner flips it after reviewing the gate evidence.
- **Identity = `git config user.name`** — every ownership mechanism (tags, owner-guard, autopilot
  stop, handover headings) matches this ONE string. Onboarding rule: repo-local
  `git config user.name "<tag>"`, single token, byte-for-byte the repo's `@tag` spelling (it need
  NOT equal the GitHub handle). A spaced or mismatched user.name silently unarms the machinery —
  the re-ground hook nags when it is unset.
- **Push wall (AI-side):** on armed projects `owner-guard` also blocks a non-owner session's
  `git push` that targets `main`/`master` (explicit refspec, or a bare push while checked out on
  it) — developers push topic branches and open PRs; even a fork's own main stays clean (= a clean
  PR base). The owner keeps the normal `ask`-gated push.
- **Host wall (the one humans can't bypass) — pick by hosting reality:**
  | Hosting | The wall |
  |---|---|
  | Public GitHub repo | branch ruleset on `main` (free): require PR, block force-push + deletion |
  | Private PERSONAL repo (free) | ⚠️ NO real wall: collaborators always get WRITE (no read-only role) and rulesets aren't enforced without a paid plan — hooks + discipline only |
  | Private repo in a FREE organization | transfer the repo to an org → developers get the **Read** role, org setting "allow forking of private repos" ON → they fork + PR; write access physically stays with the owner |
  | Paid GitHub (Pro/Team) · GitLab | enforced ruleset / protected branches directly on the private repo |
- **Fork-CI discipline (shape CI to the contribution flow, not the other way around):** on a fork PR
  the host injects NO repo secrets (and GitHub holds a first-time contributor's workflow run for
  approval) — so the PR-gating suite must pass SECRET-LESS: a test needing live creds/network SKIPs
  instead of failing (the CI twin of §10.40's "runs only on the owner's machine" bootstrap bug). If
  bootstrap pruned `.github/` in the solo era, team scale-up is the moment the prune is reversed —
  as a recorded ADR addendum, never a silent re-add.
- **Team etiquette on shared surfaces** (a PR should merge without stepping on anyone): sign
  LESSONS / `## Discovered` lines with your `@tag` (HANDOVER block headings carry it automatically);
  a developer PR touches only their OWN TASKS items + their OWN handover block; a HANDOVER merge
  conflict resolves as keep-both-blocks, newest first. `## Now` reads per-person on teams (~2–3
  items each). Sprint deadlines ride the item as `due: YYYY-MM-DD` — the re-ground hook surfaces
  past-due dates at session start.
- **Caps scale with the team:** the kit's memory caps are SOLO defaults — on a growing team the AI
  proposes larger ones (a starving `## Now`, a churning handover) and, with the owner's approval, pins
  them in **`.claude/keel-caps`** (`KEY=NUMBER` per line — every key the kit reads, with its default and meaning, is listed in
  `.claude/keel-caps.example`). PROTECTED + owner-guarded: `/keel-update` never resets it, developers can't edit it.
- **Spec + solution-note convention (the board stays lean):** `TASKS.md ## Now` carries only
  id + `@owner` + `due:` + done-when; the detailed SPEC of an assignment (requirements, manual test
  scripts, acceptance details) is an owner-approved `<task>_spec.md`, and every delivered fix ships a
  SOLUTION NOTE (`<task>_fix_<date>.md`: problem → root cause → fix + why → changed files → tests).
  `## Review` evidence links BOTH files — the owner verifies against the spec.
- **Team reports: per-author folders + one index (clutter control, rules §10.40):** everything under
  `reports/team/` files into the AUTHOR's own folder — `reports/team/<@tag>/` for each developer, the
  owner, and every co-agent — with task-prefixed names inside (`<task>_spec.md`, `<task>_fix_<date>.md`;
  bulky/raw evidence as a `<task>_<what>/` subfolder), **Markdown only** (no .docx/binary docs).
  `reports/team/README.md` is the single INDEX **and the review todolist**: one line per LIVE or
  CITED report (a closed, uncited one needs none — see the template's scope line) —
  `file · task · what · status` — appended at delivery (part of the solution-note step); statuses come
  ONLY from the controlled vocabulary `wip · delivered · verified — owner part: <…> · closed <date>
  accepted|rejected` (`[x]` only at closed; the author appends, the orchestrator flips — the format
  and who-flips-what live in the template README itself, and the `/keel-distill` lint checks the
  index mirrors the folders). Reports are NEVER deleted, and moved only ONE way: they are the
  permanent artifacts that Review evidence, LESSONS, ADRs, and path-scoped rules cite — an ad-hoc
  move dangles those references, and the trail costs zero always-on tokens (never `@`-imported);
  findability is the index's job. The one sanctioned move is the `/keel-distill` sweep: a `closed`
  task's files `git mv` into the author's `done/` subfolder and its index line follows; older
  citations stay as written (a cited report resolves at its old path or in `done/`), so the flat folder stays a readable picture of LIVE work (a months-long author folder
  otherwise buries its open items under dozens of finished ones — field complaint, 2026-08-19).
  Adopting mid-project: leave existing flat files exactly where they are, back-fill
  their index lines, and let NEW reports be born into author folders.
- **Human ownership (comprehension gate, rules §10.41):** AI-assisted ≠ AI-verified. At EVERY task
  start (assigned or the owner's own) the session briefs the task and confirms understanding with
  2–3 questions. **Question quality bar:** each question (1) derives from THIS task's spec/done-when —
  it names the concrete file, metric, threshold, or risk; a question that would fit any task is a
  violation; (2) is self-explanatory — it carries its own context ("X works via Y; why not Z?" — the
  assignee learns while answering), never a bare yes/no; (3) targets why · how-it-will-be-verified ·
  what-breaks — the three things a reviewer must know. The questions draw on the spec's
  **`## Required reading`** list — 3–5 targeted artifacts (relevant ADRs · doc sections · scoped
  rules) written at assignment, so the assignee reads exactly those instead of sweeping the whole
  `docs/adr/` tree "to be safe"; the list lives in the SPEC (read only when working that task),
  never in TASKS.md (paid by every session, every line). Q&A is appended DATED to the task's spec file
  (`reports/team/<@tag>/<task>_spec.md` **`## Comprehension log`**), and the gate is IDEMPOTENT: the
  session reads the log before asking and never re-asks an answered question — a task spanning
  sessions/compacts resumes from the log; only genuinely new-scope questions are added. Work doesn't
  start until confirmed. The manual/eyes-on parts of a done-when are run PERSONALLY by the assignee
  (evidence names who/how). At `## Review` the owner probes the same understanding proportionally —
  a delivery its author cannot explain is rejected ("comprehension gap"). Honesty about enforcement:
  the dev-session briefing is a NUDGE that steers the assignee into conscious, controlled work; the
  probe that BITES is the owner's — final say stays with the owner.
- **Co-agent sessions (one human, many hands — rules §10.42):** the owner may run EXTRA Claude
  sessions in the same repo as pseudo-teammates ("co-agents") — unlike a spawned sub-agent they keep
  their own chat history, so the owner inspects and steers them mid-task. Give each its own TASKS
  lane (`### <name>`) and hold it to intermediate work only: no rituals/skills, no commit/push, no
  touching anyone else's lines — memory files are single-writer surfaces and concurrent writers
  clobber each other SILENTLY; the main session reads fresh co-agent writes (`git diff`) before any
  curation pass. Honest enforcement note: a co-agent runs under the owner's git identity, so
  owner-guard cannot wall it — the rule is discipline, backed by the ritual gates it cannot pass
  (with no team identity on record its `/compact` stalls at the compact-gate, because HANDOVER is not its
  surface; the main session's handover clears it. A worker adopted with `/keel-agent-team-start` is judged on its
  own `board.md` instead). T2 deliveries land in `## Review` like any teammate's (§10.41).
- **Agent teams (structured co-agents — `/keel-agent-team-create` + `/keel-agent-team-start`):** the
  owner names a roster (ONE **orchestrator** + specialized workers — `mechanic`, `frontend`, `test`,
  `provider`…; English single tokens preferred) and each agent gets an owner-approved charter in
  `.claude/agents/team-<name>.md` (mission · scope paths · lane · author folder · FORBIDDEN list; a
  greppable `Role:` body line), plus a TASKS lane and a `reports/team/<name>/` folder. **Identity is
  per-chat and survives compaction:** `/keel-agent-team-start @<name>` runs ONCE in a new chat and
  records `session_id → agent` into git-ignored `.claude/agent-team-sessions`; the re-ground hook
  reads its own session id on every start/compact/`--resume` and re-injects the identity from disk —
  asked once, never again. The orchestrator runs rituals/assignment/review routing (mechanical half
  delegated, §10.41) and holds no work items; workers inherit the co-agent FORBIDDEN list above.
  **Write-surface split (what makes concurrency race-proof by construction, not by discipline):**
  humans on different machines are merged by GIT; same-machine sessions have no merge layer — so in
  agent-team mode the shared memory files (TASKS · LESSONS · HANDOVER · the reports index · PLAN) are
  written by the ORCHESTRATOR alone. A worker writes only inside its own author folder:
  `reports/team/<name>/board.md` (lane mirror refreshed read-only from TASKS · findings inbox on the
  §9.31 hot path — durable through compaction · requests) plus its spec/fix files, and a live round it was asked to
  prepare (`/keel-live-round`, under `reports/live/`); the orchestrator syncs boards into the shared files each work block (the re-ground hook flags boards newer than
  TASKS.md). Charters double as spawnable subagents ONLY on the orchestrator's explicit request
  (their `description` says so). Enforcement honesty: these sessions all share the owner's git
  identity, so owner-guard cannot tell them apart — the walls are the charter text, the
  create-skill's owner gate (+ owner-guard on the charter files themselves), and the compact-gate, which
  holds a worker's `/compact` until its own `board.md` is written.
- **Dev-local runs:** every developer runs the product on their OWN machine without editing tracked
  files — machine-local knobs (PORT, hosts, creds) come from their own `.env` (defaults documented in
  `.env.example`; Makefile targets accept `make run-x PORT=8135`-style overrides); scarce shared
  backends (GPU endpoints, live read-only DBs) are consumed as services named in the team doc.
- **Onboarding doc:** materialize the team's concrete flow as a project-owned `docs/team.md` (roles
  table, fork/clone + `git config` steps, secret handoff via a safe channel, ritual etiquette). The
  kit deliberately ships NO team.md template — it is project content, and `/keel-update` must never
  overwrite it.
- **Scaling beyond a few developers:** the 3-block HANDOVER cap churns when ≥~4 people write
  concurrently — then apply the per-area valve per USER: `handovers/HANDOVER-<user>.md` (same block
  format + cap), root `HANDOVER.md` becomes the program index linking them (one "latest" per person,
  no duplicated truth). Do NOT split LESSONS per user: lessons are PROJECT knowledge — one person's
  gotcha is exactly what the others need. Sign lines instead; split per AREA if the file truly hurts.

Enforcement honesty (layered): hooks stop the AI *drafting* foreign governance edits or main-pushes —
the accidental collision. The wall for intentional human action is the HOST row above — a plain
terminal bypasses any hook, and on a free private personal repo that wall DOES NOT EXIST: either move
to a free org (Read + fork PRs) or accept discipline-only and say so in the project's team doc.

## Agent teams: how a waiting agent gets woken

An agent team spends most of its time with someone blocked on someone else. The question is what a
session does while it has nothing to do — and the field has a settled answer that is worth adopting
rather than re-deriving.

### The vocabulary

| Term | Means |
|---|---|
| **attended** | a human is present and starts the work (RPA's term; "human-in-the-loop" in agent frameworks) |
| **unattended** | the agent is triggered by a schedule or an event, with no human at the keyboard |
| **hybrid** | unattended by default, escalating to a human on anything outside its rules |
| **idle** | a session with nothing to do — a legitimate state, not a failure |
| **supervisor pattern** | one lead delegates to specialised workers who report only to the lead |

Keel's agent teams are **hybrid**: workers run unattended between assignments and escalate to the
orchestrator, which escalates to the owner. Every session stays an ordinary chat the owner can open
and type into at any moment — the messaging rides on top of that, it does not replace it.

### Event-driven, never polling

The 2026 consensus across multi-agent frameworks is that idle workers should not poll; they should
be activated by events. Claude Code implements exactly that, and it was **measured here** rather
than assumed (2026-08-19, `reports/2026-08-19-agent-team-messaging.md`):

- A message sent to an **idle** peer session **wakes it**, within seconds.
- The wake arrives as the first turn of a fresh context and **fires `SessionStart`** — so the
  reground hook re-injects the agent identity from `.claude/agent-team-sessions`, and CLAUDE.md's
  `@`-imports come back from disk. A woken worker rebuilds itself before it does anything.

So there is no sleep loop and no polling interval anywhere in Keel. `/keel-continue` ends in **IDLE**
and stops; the next assignment wakes the session. Two consequences worth knowing:

- **A closed chat cannot be woken.** `/list-agents` only lists live sessions — keeping the team's
  chats open is an operating requirement, not a bug.
- **A wake re-sends the woken session's whole context.** Keep messages short; they are pointers.

### The star, and why it is a hook

Everything goes through the centre: the orchestrator assigns, workers report back to it, no worker
messages another worker. The reason is not tidiness — the shared memory files have exactly ONE
writer, so a decision two workers reach between themselves is a decision no shared file records.

`permissions.deny` cannot express this: it takes the bare tool name, so denying `SendMessage` would
also cut the worker→orchestrator path the design runs on. `.claude/hooks/star-topology.sh` decides
by TARGET instead — it blocks a worker addressing another roster worker and allows everything else
(the orchestrator to anyone, anyone to the orchestrator, subagents, `main`, unrelated sessions, and
any session that has adopted no identity).

### Addressing: the session name IS the address

`SendMessage`'s `to:` is the peer's **session name** from `/list-agents`, not the keel agent name. An
unnamed session is named after its working directory, so a five-agent team reads as `my-app-3f`,
`my-app-a1`… mutually indistinguishable. `/keel-agent-team-start` therefore has each chat run
**`/rename <agent>`**; after that `to: "<agent>"` reaches it, the star wall recognises the roster,
and the `@<agent>` tag on every ritual-log line matches the address people actually use.

**Identity and addressing are two different layers, and only one survives a client restart.**
Field case, 2026-08-19: closing and reopening VS Code left the session id and
`.claude/agent-team-sessions` mapping completely intact (the reground hook re-injected "@frontend"
correctly, confirmed by the worker itself) — but `/list-agents` went back to showing the window
under its directory-derived name. The orchestrator read "the name I know is unreachable" as "the
session is dead" and broadcast a needless re-identify to three live workers.

**"Name unreachable" is never proof of death — diagnose in this order:**
1. Check `.claude/agent-team-sessions` for the lane's agent. The date column is a **last-seen
   heartbeat** (the reground hook touches it to today on every resolve, not just at first adopt).
2. Recent heartbeat (~2 days) → the session is alive; the DISPLAY NAME reset, the identity did not.
   Message the last-known name, or ask the owner to confirm the window before broadcasting anything.
3. Only a stale-or-absent heartbeat is grounds to treat the lane as free.

The same incident surfaced a second, rarer case worth watching for: two live windows resolving to
the **same** `session_id` (a duplicated client connection, not a duplicated agent). The
double-claim guard in `/keel-agent-team-start` (§2) catches the agent-level version of this — a
second session adopting an already-recently-claimed name — but a session-id collision is a client
bug, not something a hook can distinguish from normal reconnection; if it recurs, treat it as a
signal to restart the client cleanly rather than to reassign the lane.

**The resolver: `python3 .claude/team-addresses.py`** (backported from a live team, 2026-08-24)
turns each registered identity into its CURRENT message name by reading the process-local session
files, and flags all four failure shapes: closed window (NO_PROCESS) · reverted display name
(NAME_MISMATCH, with the `/rename` fix named) · one identity driven from two windows (the
silent-clobber shape) · an unregistered live session working the repo with no charter. Its
`--hook` mode runs at SessionStart — one line when healthy, warnings only when something is off.
An address is never remembered, it is resolved.

**Why the name keeps vanishing — and the launch wrapper that ends it (measured 2026-09-03).**
`/rename` writes an `agent-name` record into the session TRANSCRIPT (110 such lines in one real
session), but a process started with `--resume <sid>` does not copy that name into its messaging
record `~/.claude/sessions/<pid>.json` (under `$CLAUDE_CONFIG_DIR` where that is set) — it comes up `nameSource=derived` as `<repo>-xx`. Compaction
keeps the name (same process); a reopen, a Remote-SSH reconnect or `--resume` loses it. So
"forgot to rename" is the product's behaviour, not the owner's memory. `claude --name <n>` at launch
is the documented launch flag for that record (`claude --help`) and the VS Code extension's machine-scoped
`claudeCode.claudeProcessWrapper` lets a script front the binary: `.claude/claude-launch-wrapper.sh`
prepends `--name <agent>` on every resume, from `.claude/agent-team-sessions` first and the
transcript's own last rename second, and fails open to the original launch on any doubt. Install
once per machine (`/keel-agent-team-start` §2b); the `team-addresses.py --hook` SessionStart line
remains the safety net and now addresses THIS window by name when its address has diverged.
CONFIRMED through the IDE on 2026-09-03: with the wrapper installed, three reopened tabs came up
`nameSource=user` under their own agent names while the un-reopened twins stayed `derived`. Prove it
with the wrapper's opt-in trace (`touch ~/.claude/keel-launch-wrapper.log`), never with `ps` — the
`exec` is transparent, so a wrapped and an unwrapped launch have identical process cmdlines.

**Twins — one session id, several processes.** Every reconnect — machine sleep or restart, a
Remote-SSH tunnel re-established, a second machine on another VS Code build — spawns a NEW `claude`
process that RESUMES THE SAME session id; the old one stays asleep. So twins are not a user error,
they accumulate on their own (measured 2026-09-06: 6 identities, 2–3 processes each), and every twin
writes ONE transcript (the silent-clobber shape). The first fix (2026-09-03) picked the live twin by
whether its VS Code server had a CLIENT attached; that axis is BLIND — `attached` is computed per VS
Code BUILD, not per session, so 11 of 11 processes read attached. The axis that discriminates is
START TIME: the NEWEST process of a session id is live, older ones are reconnect leftovers, and
closing a leftover is LOSSLESS (same session, transcript on disk). `team-addresses.py` prints
live/LEFTOVER per twin and never a `kill <pid>` (pids are recycled — a frozen kill command in a record
is a security error); `make team-clean` prints the table, the owner closes the leftover WINDOWS.
Prevention: close the Claude tabs before disconnecting or sleeping; a pile-up clears in one move with
"Remote-SSH: Kill VS Code Server on Host". A pid with no measurable start time is never called a
leftover — unknown is not old.
**The bare agent name IS the address** (`review`, `provider`): one live, mapped process named
its agent is healthy, and nothing asks for a rename. The twin the old date-suffix convention
(`<agent>_<MM_DD>`) guarded against is now detected on both axes: same session-id in two processes
(reconnect leftover, lossless to close) and one identity across two session-ids (re-registered
under a new id while the old process lives — two transcripts, NOT lossless). The suffix stays accepted as an address
(`review_09_24` is @review) but nothing requires it; a team that wants it writes it in the
orchestrator's charter. Whatever the name, "this window is @X" comes from THIS project's
`.claude/agent-team-sessions` plus liveness — never from recency or a name prefix, since other
projects' sessions run on the same machine. Addresses stay RESOLVED (`team-addresses.py` /
`ListAgents` at send time), never remembered.

**A lost lane is never re-spawned as a subagent.** When a worker cannot be reached by name, ask
the owner — do NOT `Agent`-spawn its charter as a subagent "to keep things moving": the spawn is a
history-less copy, invisible in the owner's dialog list, and it silently duplicates whatever the
real session had in flight (measured on a live team: ~40 min / ~360k tokens of doubled work,
twice). Subagents are for the orchestrator's own side-work and delegated verification, never for
impersonating a lane.

### The message protocol

Two fixed forms, deliberately terse:

```
<id> yours     · done-when: <criterion> · spec: reports/team/<name>/<id>_spec.md
<id> delivered · evidence: reports/team/<name>/<id>_fix_<date>.md
```

**A message is a pointer, never the delivery.** The delivery is the file (rules §10.40); a chat
summary is not one, and the reground hook flags a `## Review` line whose evidence file is missing.
Waking a worker does not start its work either: it lands at the §10.41 comprehension gate first.

### The outside eye: `observer` (optional, owner-triggered)
`/keel-audit` asks *"were the written rules followed?"*; the `observer` agent
(`.claude/agents/observer.md`) asks *"is the rule RIGHT, is the process healthy?"* — it may report that
a rule was obeyed and still did harm. It sits OUTSIDE the roster: no lane, never spawned or briefed by
the orchestrator (a critic working from the agenda of what it criticises is not independent — one
layer above "the deliverer does not pick its reviewer"), one write folder
(`reports/team/<owner-tag>/observer/`), and every round opens with what became of the LAST round's
findings plus its own refuted/total ratio. Field origin (5-agent team, 2026-09-05/06): 30
recommendations were evaluated, 24 accepted, and none TRACKED until that follow-up duty existed —
*a disposition is not an item*.

### Claude Code's own agent teams (optional accelerator)

Claude Code ships an experimental agent-teams feature — a lead spawning teammates, a shared task
list, a mailbox, idle notifications, and a `TeammateIdle` hook that can keep a teammate working by
exiting 2. Where it is available it is a fine accelerator, and a keel charter doubles as a teammate
definition (its body is appended to the teammate's system prompt).

Keel does not depend on it, for two reasons. It is **disabled by default** and unavailable on some
platforms and providers; and its documented limitation is precisely Keel's thesis — *"`/resume` and
`/rewind` do not restore in-process teammates"*. Keel's session map plus the reground hook rebuild
an identity from disk after any compaction or resume, which is the gap. File-based roster is the
base; the built-in feature is the option.

## Distribution: clone-only (and the double-fire trap)
Keel ships as a **clone**, one channel. The plugin/marketplace half was retired in v0.8.23 (it
shipped through v0.8.22): a plugin
structurally cannot carry `rules.md`, the memory files, or `settings.json` permissions — so it always
delivered a partial kit — while adding a second hook registration and needing marketplace access that
locked-down networks block. `/keel-update` is the update path (pull, reviewed, per-file).

**Double-firing hooks** (every nudge printed twice; the `session-start-reground` detector flags
same-second identical `.claude/ritual-log` lines) means the SAME hook is registered twice: a plugin
that registers keel-style hooks (`keel@keel` from the retired marketplace, or any other) enabled at
**user scope** (`~/.claude/settings.json` `enabledPlugins`) fires alongside the clone's own
`.claude/settings.json` registration. A project-scope `false` *should* win by settings precedence,
but a plugin whose hooks load before the enable-filter (a stale/`failed to load` cache) fires anyway.
Fix, in order: (1) `.claude/settings.local.json` (Local scope, higher precedence, git-ignored) with
`"enabledPlugins": {"<name>": false}`, then a **fresh session** (`enabledPlugins` is read at session
start, not hot-reloaded); (2) if it still fires, remove/uninstall the plugin at user scope — a clone
is self-contained and needs no plugin at all. The other cause is mundane: a long-lived session that
predates a settings change; refreshing the session clears it.

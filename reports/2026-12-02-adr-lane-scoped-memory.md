# ADR (kit) — Role- and lane-scoped memory for agent teams

**Status:** Accepted, with the two probe amendments in §6a (Date: 2026-12-02). The owner approved the
direction, the premise is measured (§2), and the live probe passed (§6a).

> Kit decision record. The kit's `docs/adr/` ships to downstream projects as a template, so the kit's
> own decisions live in `reports/` (protected from `/keel-update`).

## 1. Context

On a same-machine agent team every session — the orchestrator and every worker — loads the same
always-on memory after each compaction: `CLAUDE.md`, `rules.md`, `HANDOVER.md`, `LESSONS.md`,
`TASKS.md`. The owner raised two problems:
- **cost**, because each worker pays for every line;
- **relevance**, because a worker sees the orchestrator's ritual and git lessons and the other lanes'
  lessons, which are distractors for its own work.

What is already known:
- **Memory is not the main cost.** Field transcripts show memory files at ~11% of per-call context.
  The cost lever is when compaction fires, which is Phase 1 and is documented in `docs/steering.md`.
  See `reports/2026-12-02-nested-memory-probe.md`. This ADR is mainly about **relevance**. Its cost
  effect is expected to be small, and it is not claimed until measured.
- **File-scoped lessons already have a channel:** `paths:`-scoped rules and skills. See
  `reports/2026-08-17-lessons-scope-audit.md`, where bucket B was ~52% of one field file. This ADR
  adds the two axes that `paths:` cannot express: **role** (orchestrator-only) and **lane**.

What Claude Code allows (checked in the kit's earlier probes and in the vendor docs):
- **The root `CLAUDE.md` and its `@imports` always load** for a session started anywhere in the repo.
  A per-agent folder therefore cannot remove the core. `claudeMdExcludes` excludes whole files only,
  and for worktrees it blinds the sessions started inside them (probe run H).
- **Nested `CLAUDE.md` files and `paths:` rules are lost after compaction** until a matching file is
  touched again, so they cannot carry lane memory reliably.
- **SessionStart hooks run on `startup|resume|clear|compact`,** and their stdout is added to the
  context. Each hook's output is capped at 10k characters.
- **A skill body loads only when the skill is invoked,** and invoked bodies are re-injected after
  compaction (`.claude/rules/README.md`).
- **The session's identity is already resolved from disk** by `session-start-reground.sh`, through
  `.claude/agent-team-sessions` and `.claude/agents/team-<name>.md`.

The owner's isolation decision is **"default not-loading"**: no hook blocks reads. A worker may still
open any file, but it is not handed one by default.

## 2. Premise measurement (filled before acceptance)

**Measured 2026-12-02.**
- **Corpus:** the same two field teams as the nested-memory probe. Team A has 64 entries and 51k
  characters. Team B has 104 entries and 27k characters. Each team has four lanes and an orchestrator.
- **Method:**
  - One reader gave every entry ONE scope: ALL, ORCH, LANE:<name>, FILE or DEAD. When in doubt the
    entry counted as ALL.
  - A script summed the entry characters per scope. I re-ran the script independently and got the
    same output.

| | team A | team B |
|---|---|---|
| ALL, needed by every role | 74.0% | 48.4% |
| ORCH, orchestrator duties only | 20.9% | 25.4% |
| LANE, one lane only (all lanes summed) | 2.8% | 26.1% |
| FILE / DEAD | 2.3% / 0 | 0 / 0 |
| **a worker would not need, mean** | **23.0%** (25.3% with FILE) | **45.0%** (range 34–50%) |
| the orchestrator would not need | 5.1% | 26.1% |
| borderline calls / ORCH if every borderline flips | 18 / 25.0% | 28 / 34.9% |

**Reading it:**
- **The premise holds.** The ORCH share is **21–25%** on both teams, and up to 35% if the borderline
  calls flip. That alone justifies the Role layer.
- **The Lane layer depends on the team.**
  - On team A, lane-only lessons are about 3%. There, the lane layer is cheap insurance, not the gain.
  - On team B they are 26%, most of it one lane's failed-approach history, so a per-lane split pays.
- **The limits of this measurement:**
  - It is a classification by reading, not an observation of which lessons sessions acted on.
  - Long, mixed-theme entries were judged from their first ~500 characters.
  - Characters stand in for tokens.
  - The "not needed" figures are lower bounds, because the ALL default was inclusive.
- **Decision impact:**
  - Build the Role layer first. It has the bigger, more uniform effect and no new hook.
  - Build the Lane layer second. On a team without lane-shaped lessons it costs nothing, because the
    hook prints nothing when `memory.md` is absent or empty.

## 3. Decision

There are three layers. Each has exactly one loading channel and one writer.

| Layer | Content | Channel | Loaded by | Writer |
|---|---|---|---|---|
| **Core** | `CLAUDE.md`, `rules.md`, `TASKS.md`, `HANDOVER.md`, and the `[all]` lessons in `LESSONS.md` | root `@import` (unchanged) | everyone | orchestrator (§10.42, unchanged) |
| **Role** | `[orch]` lessons: staging/commit, rituals, routing, assignment, curation | `reports/team/<orchestrator>/memory.md`, injected by `agent-memory.sh` (amendment 3, §6a) | only the orchestrator | orchestrator, at `/keel-distill` |
| **Lane** | `[lane:<name>]` lessons, plus a short lane state note | `reports/team/<name>/memory.md`, injected by the same SessionStart hook, `agent-memory.sh` | only the worker whose identity resolves to `<name>`; the orchestrator gets a one-line-per-lane index | orchestrator, at sync/distill |

**Why the orchestrator writes `memory.md`:**
- §10.42 gives every curated memory surface exactly one writer.
- The worker's hot-path findings keep their existing route, the findings inbox in `board.md`.
- The orchestrator already syncs that inbox. From now on it files each finding into `LESSONS.md` with
  a scope tag, or, for a `[lane:x]` finding, directly into that lane's `memory.md`.
- A worker never writes its own `memory.md`, so it never races the curator.

**The `agent-memory.sh` hook** (named `lane-memory.sh` until amendment 3; as built):
- It resolves identity the same way the reground hook does: exact session-id match in
  `.claude/agent-team-sessions`, plus a `team-<agent>.md` charter. A name that could be a path is
  rejected.
- **Any agent:** prints its own `reports/team/<agent>/memory.md`. A symlinked file is ignored.
- **Orchestrator:** additionally gets `@<lane>: N entries, M bytes` for up to 20 other lanes, then
  "… and K more".
- **Cap:** the body is capped at `AGENT_MEMORY` bytes (new `.claude/keel-caps` key, default 8000).
  The index is subtracted from that budget, so the whole output stays under 9500 bytes, below
  Claude Code's 10k-per-hook limit. An overflow prints the whole-line head plus a warning, so the
  cap is never silently exceeded.
- **No identity** (solo project, unmapped session): prints nothing. Solo behaviour is unchanged.
- It always exits 0 and never blocks a session.

**Scope tags:**
- New `LESSONS.md` entries carry `[all]`, `[orch]` or `[lane:<name>]` next to the kind tag.
- `entry-budget.py` blocks a NEW untagged entry only on a team project, detected the same way as
  above (team charters exist). Old entries are grandfathered until their first line is edited.
- `/keel-distill` gets two exits:
  - `[orch]` entry → the orchestrator's `reports/team/<orchestrator>/memory.md` (amendment 3);
  - `[lane:x]` entry → that lane's `memory.md`.

  Each move keeps one router line in `## Index` only when the cluster needs one.
- **Escalation keeps knowledge from being trapped in a lane:** when the same lesson appears in two
  lanes' memories, distill lifts it to `[all]`.

## 4. Alternatives considered

- **A per-agent folder with its own `CLAUDE.md`.** Rejected: the root `CLAUDE.md` loads regardless,
  and nested memory is lost after compaction (§1).
- **`claudeMdExcludes` per agent.** Rejected: it works per file, not per `@import`, and it blinds
  sessions in worktrees (probe run H).
- **A hook that blocks reads of other lanes' files.** Rejected by the owner (default not-loading). It
  would also block legitimate cross-lane reads, such as reviewing another lane's delivery.
- **Worker writes its own `memory.md`.** Rejected: a second writer on a curated surface reopens the
  2026-08-12 clobber case that §10.42 closed.
- **Split `TASKS.md` by lane.** Deferred, by owner decision. `TASKS.md` is the single source of truth,
  and a split multiplies the sync load. Revisit only with a measurement showing that other lanes'
  `TASKS.md` lines are a large share.

## 5. Consequences

- (+) A worker no longer loads the orchestrator's ritual and git lessons or other lanes' lessons.
- (+) The orchestrator's own lessons appear exactly when it runs the ritual they govern.
- (−) A `[lane:x]` lesson that later turns out to matter elsewhere is invisible to other lanes until
  distill escalates it. The mitigation is the escalation rule plus the inclusive tagging default: in
  doubt, tag `[all]`.
- (−) There is more machinery: one hook, one caps key, a tag rule, and two distill exits. Solo projects
  pay nothing.
- (−) The orchestrator's sync gains a filing step.
- Cost: expected to be small (§1). It is reported with `make context-cost` before and after, and is
  not claimed in advance.

## 6. Verification plan

1. **Live probe — DONE 2026-12-02 (results in §6a).** Setup: a throwaway repo, an orchestrator and a
   worker session, marker lessons in each layer, and a prototype `lane-memory.sh`. Expected:
   - the worker sees only `[all]` and its own lane;
   - the orchestrator sees `[orch]` markers only while a ritual skill is invoked;
   - lane memory survives compaction.
2. **Unit tests in `tests/unit/test_keel_hooks.py`:**
   - identity resolves to the right file;
   - another lane's file is never printed;
   - solo and unmapped sessions are silent;
   - the cap prints head plus warning;
   - the orchestrator index appears;
   - the `compact` source re-prints the memory;
   - `entry-budget` blocks an untagged NEW entry on a team and stays silent solo.
3. **Revert-sensitivity:** commit, remove the hook registration, show the test break, restore.
4. **Independent verifier review before commit; then `make test`.**
5. **Field A/B after adoption:** `make context-cost`, plus the owner's note on any lost-context
   complaints.

## 6a. Probe results (2026-12-02)

**Setup:**
- Claude Code 2.1.259, headless `claude -p --model haiku`, run in a scratchpad repo.
- **Identity:** `--session-id` was pre-mapped in `.claude/agent-team-sessions`.
- **Markers:** one each in `CLAUDE.md`, `LESSONS.md` `[all]`, `reports/team/wk1/memory.md`,
  `reports/team/wk2/memory.md`, and a skill's `## Lessons`.
- **How each run was read:**
  - The model listed every marker it could see, with no tools allowed.
  - The transcript showed which attachment carried each marker.
  - In every compaction the `/compact` instruction forbade copying markers into the summary, so a
    marker seen after the boundary was re-injected, not remembered.

| run | session | what it showed | verdict |
|---|---|---|---|
| R1 | worker wk1, startup | core + `[all]` + wk1's lane; no wk2 lane, no `[orch]` | as designed |
| R3 | orchestrator, startup | core + `[all]` + the lane index; no lane bodies, no `[orch]` | as designed |
| R2 | worker; lane file edited V1→V3 between turns; `/compact` | after the boundary only **V3**, carried by the `SessionStart:compact` hook attachment | lane memory survives compaction AND reflects the CURRENT file |
| R4 | orchestrator invokes the ritual skill | `[orch]` marker visible | role lessons load on invocation |
| O2 | the same skill, then `/compact`, in ONE process | `[orch]` marker re-injected after the boundary by an `invoked_skills` attachment | role lessons survive an in-process compaction |
| R5 | skill invoked in one process; `/compact` in a later `--resume` process | `[orch]` marker **gone** | a process restart forgets which skills were invoked; the lessons return the next time the ritual runs, which is when they are needed |
| O3 | a 40k-character skill with a `[orch]` marker at the top AND at the end; `/compact` in one process | re-injected body cut at **20,000 characters**, top kept: the top marker survived, the tail marker was lost | **`## Lessons` must sit at the TOP of the skill** |

**Design amendments from the probe:**
1. **Place `## Lessons` directly under the skill's title.** Compaction cuts a re-injected skill at
   20,000 characters and keeps the top. `keel-continue` is ~14.8k characters alone, and the field's
   ORCH share (7–11k characters) appended at the end would be cut. Distill keeps each skill's section
   under `SKILL_LESSONS` characters (new caps key, default 4000), so the procedure below it is never
   pushed out of the cut either.
2. **After a process restart (VS Code reload, `--resume`) role lessons are absent until the ritual
   runs again.** This is accepted: a role lesson governs the ritual, and invoking the ritual reloads
   it. It is not a reason to put them back in the always-loaded core.

3. **Role lessons move from skills to `reports/team/<orchestrator>/memory.md`** (decided while
   implementing, 2026-12-02). `/keel-update` classes `.claude/skills/**` as TOOLING. A project that
   commits its own lessons into a kit skill turns that skill into a REVIEW file: every later kit change
   to it becomes a hunk-by-hunk merge.

   The orchestrator is an agent with its own folder, so one mechanism now serves both layers: the
   `agent-memory.sh` hook injects the session's own `memory.md`. For the orchestrator, that file holds
   the `[orch]` lessons.

   This also removes amendment 2's restart gap. A SessionStart hook runs after a restart as well, so
   role lessons no longer wait for the next ritual. The cost is that the orchestrator loads its role
   lessons even when it is not running a ritual. Most of its work is rituals, routing and curation, so
   that cost is accepted.

   The `SKILL_LESSONS` key from amendment 1 is dropped. The one cap, `AGENT_MEMORY`, covers both
   layers.

## 7. Files touched (as built)

- **New:** `.claude/hooks/agent-memory.sh`.
- **Hook and config updates:**
  - `.claude/settings.json` (SessionStart registration);
  - `.claude/hooks/README.md` (hook row);
  - `.claude/keel-caps.example` (`AGENT_MEMORY`);
  - `.claude/hooks/entry-budget.py` (scope tag on team projects; `AGENT_MEMORY` added as a known key).
- **Skill updates:**
  - `.claude/skills/keel-distill/SKILL.md` (scope routing plus escalation);
  - `.claude/skills/keel-continue/SKILL.md` (SYNC tags findings);
  - `.claude/skills/keel-agent-team-create/SKILL.md` (seed `memory.md`).
- **Docs and rules:**
  - `rules.md` §10.40 key list and a two-line §10.42 invariant;
  - `docs/memory-files.md` ("Agent teams — scope by ROLE and LANE");
  - the `LESSONS.md` header.
- **Tests:**
  - `tests/unit/test_keel_hooks.py` (agent-memory);
  - `tests/unit/test_keel_entry_budget.py` (scope gate);
  - `tests/unit/README.md`.

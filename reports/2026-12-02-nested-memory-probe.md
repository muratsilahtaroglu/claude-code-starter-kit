# Copied memory roots inside the repo — measurement + probe (2026-12-02)

**Question.** On two field agent teams the owner saw context "fill very fast" right after a compaction.
What fills it, and is it something the kit causes or can prevent?

## 1. Field measurement (read-only, session transcripts)

Instrument: `.claude/context-cost.py` plus throwaway probes over `~/.claude/projects/<repo>/*.jsonl`.
Window: each compact boundary (deduplicated by uuid) and the first 40 API calls after it.

| | team A | team B |
|---|---|---|
| compact boundaries | 724 | 322 |
| context just before compaction, p50 | 384k | 365k |
| call 1 after compaction, p50 / p90 | 142k / 249k | 112k / 139k |
| call 40 after compaction, p50 | 220k | 216k |

**Team B — growth over calls 1–40, by kind** (content chars / 4). `prompt_snapshot` is excluded: it
records the system prompt and adds nothing to the context.

| kind | ~tokens per boundary |
|---|---|
| `nested_memory`: worktree copies of CLAUDE.md + @imports | ~23k on average, ~50k per load |
| tool results: `sed`/`cat`/`git`/test output | ~18k |
| tool inputs: Bash/Write | ~9k |
| hook output | ~2.5k |

**Team B — the nested loads.** Over 322 compactions there were about 350 loads each of
`worktrees/<id>/CLAUDE.md`, `HANDOVER.md` (67 KB), `LESSONS.md` (77 KB), `TASKS.md` (22 KB), `rules.md`
(37 KB) and `.claude/rules/README.md`. Together that is about 210 KB per load. Each load is an **old**
copy of the memory, the one checked out in that worktree.

**Team A — oversized memory, already fixed.** In 192 of 723 boundaries call 1 started above 200k.
In those boundaries the `instructions` set was about 93k tokens, against about 31k otherwise. By month,
the largest files in that set were:

| month | HANDOVER.md | LESSONS.md |
|---|---|---|
| 2026-09 | 238 KB | 115 KB |
| 2026-10 | 22 KB | 56 KB |
| 2026-11 | 20 KB | 60 KB |

This is the incident that led to the v0.8.37 KB caps. Since then the always-loaded set is normal size.
Team A's nested loads are mostly `paths:` rules, which are intended. There were 6 loads of
`scratch/<x>/` memory copies.

## 2. Probe: what `claudeMdExcludes` actually does

Setup: Claude Code 2.1.259, headless `claude -p --model haiku`, run in a throwaway repo (scratchpad).
It has a root `CLAUDE.md` that imports `@LESSONS.md`, plus three copies:
- `worktrees/wt1/` with `CLAUDE.md` importing `@LESSONS.md` and `@HANDOVER.md`, and `.claude/rules/README.md`
- `scratch/x1/` with `CLAUDE.md` importing `@LESSONS.md`

Each file holds a unique MARKER. An `InstructionsLoaded` hook logged `load_reason` and `file_path`, and the
model was asked to list every MARKER it could see. Both signals agreed in every run.

| run | where the exclude is | cwd | loaded besides the root | verdict |
|---|---|---|---|---|
| A | none | repo | wt copy + 2 imports + wt rules; scratch copy + import | reproduces the field case |
| B | `settings.json` `**/worktrees/**/CLAUDE.md` | repo | wt `.claude/rules/README.md` only | an excluded CLAUDE.md drops its @imports too; rules still load |
| C | `settings.json` `worktrees/**` (relative) | repo | everything, as in A | **relative globs never match**: patterns are matched against absolute paths |
| D | `settings.json` `**/worktrees/**`, `**/scratch/**` | repo | nothing | full exclusion |
| F | the worktree's OWN `settings.json` with D's patterns | inside the worktree | nothing; the session saw **NONE** of its own memory | **D in the kit's settings.json would blind every session started in a worktree**, because a worktree checks out settings.json too |
| G | `settings.local.json` with **absolute** paths `<repo>/worktrees/**` and `<repo>/scratch/**` | repo | nothing | looked safe, but this run only tested a session started in the repo root (see H) |
| H | the same main `settings.local.json`; a real `git worktree add` worktree with no local settings of its own; also Claude Code's own `--worktree` | **inside the worktree** | control: the worktree's own memory; treatment: **NONE** | **refutes G for worktrees.** Claude Code resolves local settings to the canonical repo root, so ANY exclude of a worktree blinds the sessions started inside it. First found by the independent review, then reproduced here with a control run. |

## 3. What the kit ships (and why)

- **Detection, not configuration.** `session-start-reground.sh` names two kinds of copy:
  - a **git worktree of this repo** (a `.git` file pointing into `<repo>/.git/worktrees/`) that has a
    `CLAUDE.md`;
  - a **`scratch/` copy** that a `claudeMdExcludes` does not already cover. The covered check uses
    picomatch semantics, which is what Claude Code uses: `*` stays within one path segment.
- **Worktrees get the structural fix only:** keep them outside the repo, and use `git worktree move`
  or `git worktree remove`. Runs F and H rule out every exclude.
- **Scratch copies get `/keel-tidy`,** or an absolute-path local exclude where no session starts.
- **No suggestion ever covers the root.** The first version suggested `<repo>/**` for a top-level copy,
  which would have excluded the project's real memory. Found by the review.
- **Silent:** submodules and nested clones of OTHER repos (another project's own memory), and
  deliberate per-area `<area>/CLAUDE.md` files.

## 3b. Git-level fix for worktrees that must stay inside the repo

A field team cannot place paths outside its repo under its own rules. That team ran this first; the kit
then re-probed it.

- **The fix:** `.claude/git-hooks/strip-worktree-memory.sh`, installed as `post-checkout`, `post-merge`
  and `post-commit`.
- **What it does:** in a LINKED worktree only, it marks `CLAUDE.md` and `.claude/rules/*.md` as
  skip-worktree and deletes them from disk. A linked worktree is recognised by its absolute git-dir
  differing from the git-common-dir.

Kit probe on git 2.25 — every step passed:
- a new worktree comes up stripped, and `LESSONS.md` is kept;
- the main checkout is untouched, with no `S` flags in its index;
- `status` stays clean;
- `add -A` and `commit -a` keep `CLAUDE.md` in the commit tree;
- a clean merge of main that changes `CLAUDE.md` is re-stripped by `post-merge`, and the merge commit
  carries main's new file;
- `reset --hard` and a branch checkout stay stripped;
- `worktree remove` followed by `worktree add` comes up stripped.

**Gap the kit's probe found:** a CONFLICTED merge does not run `post-merge`, so `CLAUDE.md` sits on disk
(staged) until the resolving commit. That is why `post-commit` is part of the install: the probe shows
it strips the file again.

**Claude probe:** a session started in the main checkout read a file in a stripped worktree. It loaded
only the root memory, and a marker in the worktree's `LESSONS.md` was NOT visible.

**Cost:** a session started INSIDE a stripped worktree has no project memory. Use this only where
sessions always start at the main checkout.

Regression tests are in `tests/unit/test_keel_hooks.py`.

## 4. Not covered / open

- Not probed: whether `claudeMdExcludes` also stops a nested `.claude/rules/*.md` that has `paths:`.
  Run D shows that an unscoped nested rules file is excluded by a `**` pattern.
- A project whose own rules forbid paths outside the repo cannot take the structural fix without
  changing that rule. This is an owner decision; there is no safe config workaround (runs F and H).
- Not measured: the effect on cost after a team adopts the fix. Re-run `make context-cost` with
  `SINCE=` the adoption day.
- A separate finding: on team B's tree, the reground hook itself takes about 28 s and on team A's about
  12 s, both measured before this change. That is a separate item, not caused by this check, which adds
  under 1 s.

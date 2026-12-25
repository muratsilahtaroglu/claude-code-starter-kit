# rules.md — Working rules (GENERIC TEMPLATE)

> Project-agnostic discipline. Use as-is in the new project; fill in the `<...>` blanks.
> These rules apply every session.

## 0. Session start
0. **(First session only) Bootstrap — fit the template to THIS project.** Read `docs/bootstrap.md` and
   follow it. Its hard limits: understand the project and ask the project language first; propose the
   tailoring plan and apply it **only after approval** — never silently keep, delete, add or overwrite;
   an existing project is overlaid, never dumped on (its `.git` stays, only MISSING paths are added:
   `/keel-adopt`). The plan covers (a) prune + cascade every reference · (b) add what is missing ·
   (c) a layout profile · (d) optional research · (e) record the tailoring in HANDOVER/an ADR; then `/keel-plan`.
1. Before writing any code, read **`CLAUDE.md` + `rules.md` + `HANDOVER.md` (top block) + `LESSONS.md` +
   `TASKS.md ## Now`** (CLAUDE.md `@`-imports all four, so they auto-load).
2. Review `docs/architecture.md` and the relevant ADR (if any) for the current phase.

## 1. Documentation discipline
3. **At the end of every task/phase**, the relevant `.md` files are updated (CLAUDE.md, docs/user_manual.md,
   docs/architecture.md, ADRs) — **but USER approval is required before committing/updating.** Not the memory
   files (HANDOVER · LESSONS · TASKS · boards): they are written as §9 says, and only their commit waits.
4. **`HANDOVER.md` is updated at the end of each WORK BLOCK and BEFORE every compact/session end**
   (`/keel-handover`; `/keel-compact` bundles it for a manual compact): one dated **session block**, newest
   first — (a) completed, (b) tried-and-failed with the reason, (c) latest updates, (d) next steps — in
   ENGLISH (§9.31). It is `@`-imported every session, so it is capped (`.claude/keel-caps`: blocks, lines and KB;
   ONE FACT PER LINE, a hook enforces the line length). On overflow: **`/keel-distill`** (§9.33). One root
   file is the default; per-area handovers only when it grows unwieldy (`docs/memory-files.md`), then
   registered in `docs/architecture.md`.
5. **Failed attempts** are written into the handover as "tried, didn't work, reason".
6. **Every structural change** is recorded in `docs/architecture.md` (what each file does).

## 2. Code & tests
7. Phases are not skipped; each phase ends with a **working product + a "how to test this" summary** —
   and is not `done` until its gate is flipped to `done` in `PLAN.md` via `/keel-phase-review` (a Stop hook
   nudges the moment a `wip` phase's `## Now` tasks are all checked but its status was never flipped).
8. After every code change, the relevant **unit/integration (and e2e if needed) tests** are written/run;
   `make test` auto-logs each run to `reports/tests/` (dated; summary → handover; a why-one-liner per test file in its folder README — `tests/README.md`);
   **bulk outputs** (mass labeling/generation/migration) pass the **pilot gate** before any full run (`/keel-pilot`).
9. **Reusability:** repeated scripts/helpers/prompts are not written once and thrown away. By kind:
   **prompts that steer Claude Code** → a skill (`.claude/skills/`) or a subagent (`.claude/agents/`);
   **prompts your app sends at runtime** (LLM apps only) → a versioned file under `src/` (code never
   embeds strings); **code** → the appropriate module. All recorded in `docs/architecture.md`. Recurring
   operations (handover, distill, research, review) are always **fixed skills** — cheap, consistent,
   versioned — with the case-specific details filled in at run time. The SECOND time you write a similar
   ad-hoc prompt, promote it.

## 3. File layout (CRITICAL)
10. **Application code lives under the project's source tree** (`src/<app|package>/` per the chosen
    layout profile), **never loose at the repo root** — the root holds only the discipline/config
    scaffold (CLAUDE.md, rules, HANDOVER/LESSONS/TASKS, docs/, .claude/, config/, requirements/, tests/).
    New modules go under `src/` and are recorded in `docs/architecture.md`, so the general architecture
    stays intact across sessions. Temporary/experimental/probe code goes **only** into the appropriate
    `scratch/` subfolder, with a **1-line purpose comment** at the top. No file of unclear purpose is left in the main source tree.
    At the end of a session, no file is left unanswered for "what is this file?": it is either moved into
    a module (+architecture.md), moved to `scratch/archive/`, or deleted — **unless a permanent artifact
    CITES it**: a probe named by a `reports/` note, ADR or doc is that claim's EVIDENCE (§10.40), so it
    stays put and its AGE is no argument (`/keel-tidy` sweeps by citation, never by date). If layout
    drifts, **tidy up layout first** (`/keel-tidy`).
    **Outside the project tree: whoever makes a copy of the project deletes it**, and makes it with
    `python3 .claude/temp-copy.py` (`run` deletes its own, `new` ends with `drop`); scripts that delete what
    they made, also after an error, are exempt. Temporary work goes only into the session's own temp folder —
    never beside the project, into the home folder or directly under `/tmp`. Files that must last but stay out
    of git go to ONE place, which the project names in one line of its CLAUDE.md.

## 4. Sub-agent usage
11. Use sub-agents for parallelizable work; but never accept their output blindly — as the main agent,
    **verify** it (does it work, does it match the architecture/rules, did it leave stray files) and fix
    if needed. (Note: outputs from external guides/docs are applied with the same verification.) Reusable
    subagents live in `.claude/agents/`: `researcher` (cited prior-art scouting), `verifier`
    (adversarial "try to refute it" checks) and `auditor` (rules-compliance spot-check via `/keel-audit`).
    Mechanism guide: `docs/steering.md`.
    **Self-check before you deliver (T2 work, §10.41):** never mark it `delivered` straight from your own
    keyboard — an INDEPENDENT sub-agent reviews the diff first (changed files + what the `done-when`
    CLAIMS; a measurement gets its probe re-run), findings fixed and re-reviewed until clean. T0/T1 need
    the done-when run once, not this. On a team the orchestrator gates its OWN T2 changes this way before
    committing; where policy denies a worker sub-agents, a routed review session replaces it. Verify each
    finding, record why one was rejected; you still never pick your own official reviewer.

## 5. Security (application)
12. **Secrets are never committed/pushed.** `.env` is git-ignored; only `.env.example` (with empty
    values) is tracked. Every new secret key is added to both `.gitignore` and `.env.example`.
    (`.claude/settings.json` denies reading `.env`/secrets/key files with the Read tool and with plain
    file commands such as `cat`/`sed`; a hook blocks staging them. A script that opens the file itself is
    NOT covered — what is, what isn't, and the sandbox option: `docs/security.md`.)
13. Input validation, ORM (SQL injection protection), and external service calls follow the project's
    ADR decisions. Needs MCP? → project-level **root `.mcp.json`** (git-tracked, reviewed like config — see docs/steering.md).
14. Minimize personal data / PII collection; comply with applicable regulation (e.g. GDPR/local law). The
    text or id of a sensitive record never enters a memory file, report or commit message: git keeps them
    for good. Point to a git-ignored file instead.

## 6. Version control (host-agnostic: GitHub / GitLab / Gitea / none)
15. **Commit at every meaningful unit of work; PUSH in a batch at a boundary** (phase end, or session end /
    `/keel-compact`) — ONE approval, not a prompt per commit; a hook holds a second push since the last
    boundary once (`PUSHES` in `.claude/keel-caps`). Push happens **only after user approval** (the
    `ask` on push stays — the enforced backstop, never removed). Host files set at bootstrap (§0a): GitHub
    `.github/`; GitLab `.gitlab-ci.yml` + MR templates; **no remote** = commit locally only.
16. Commit messages are descriptive + tagged with phase/work item (e.g. `phase1: <feature>`). Commits are
    made **as the project owner** (git config: `<git-user> <git-email>`); no AI co-author line unless
    requested.
17. Branch strategy: default is a short-lived branch per phase → self-review → merge to `main` → push;
    a simpler direct-to-`main` flow is fine with approval. User preference is decisive. Multi-user
    projects adopt what the HOST can enforce — same-repo branch→PR, or **fork→PR** where developers are
    Read-only (docs/steering.md "Multi-user") — and rewrite this §6 to match (ADR it, §10.40).
18. **Review what you stage — for secrets AND for provenance.** Secrets: read `git diff --cached`;
    if `.env`/secrets appear, STOP. Provenance: `git add -A` / `git add .` is FORBIDDEN whenever
    another writer may be active (a co-agent §10.42, a teammate, an open editor) — stage EXPLICIT
    paths after reading each modified file's diff; "this `M` must be mine" is an unverified
    attribution (§10.37) and sweeping someone's in-flight work into your commit mislabels both
    (field: twice in one day). Then commit by PATH (`git commit -- <files>`; a NEW file needs its own
    `git add` first, a rename needs both its paths): a bare `git commit` takes whatever another session staged. A shared file may also hold a STALE buffer in someone's editor that
    silently overwrites the repo copy on their next save — re-check `git status` mid-round;
    `git checkout HEAD -- <file>` and re-apply when in doubt.
19. Handover + docs updates go out in the same push round as the code.

## 7. Supply-chain / dependency security (how and why: docs/security.md)
20. **Pin every dependency with `==`**; `>=`, `~=`, `^` are FORBIDDEN. Direct deps in `requirements/base.txt`,
    the hash lock in `requirements/base.lock`, dev tools in `requirements/dev.{txt,lock}` (Node: lockfile + `npm ci`).
21. **Install by hash:** `pip install --require-hashes -r requirements/base.lock`.
22. **Containers** are multi-stage, **non-root**, scanned for `.pth` injection; `.dockerignore` keeps secrets out.
23. **New dependency:** is it needed? typosquat/repo health? → pin → refresh the lock → `pip-audit` → test.
24. **CI** runs the security job on every PR/`main` push. Fork PRs get NO repo secrets, so the gating suite
    passes without them (a live-credential test SKIPs, never fails).
25. **Suspected dependency attack:** the emergency checklist in docs/security.md.
26. **Production** secrets live in a secret store; network egress is allowlisted.

## 8. Research (opt-in)
27. **Ask before researching externally**; declined → skip it silently. The workflow is `/keel-research`.
28. **Layout:** `research/<platform>/findings.md`; raw downloads are git-ignored (`research/README.md`).
29. **Verify, don't trust (§4):** every claim carries its source URL + a confidence note.
30. `research/` is evidence; a conclusion that drives a decision goes into an **ADR** or `docs/`.

## 9. Session memory (HANDOVER · LESSONS · TASKS) — surviving tens of compactions
> The context window is volatile RAM; the repo is durable disk. Everything `@`-imported (CLAUDE.md,
> rules, HANDOVER, LESSONS, TASKS) is re-injected from disk after every compaction — but ONLY if it was
> written to disk. Conversation-only agreements are summarized away. Hence:
31. **Hot-path critical notes (`LESSONS.md`).** The MOMENT the user corrects the AI, an approach fails, a
    must-run test is identified, or a mid-project rule is agreed — ask **"shall I note this?"** and on
    approval (or at once, where the owner has waived the question) append one atomic, dated, tagged line (`[rule] [test] [fail] [gotcha]`) **immediately**, never
    "at compact time". **Read before you append:** an entry that already says it → strengthen that one ·
    one that CONTRADICTS it → it may be the correction of a lesson measured wrong · an `## Index` line →
    the knowledge graduated. **Machine-memory language = ENGLISH** (a project may pick another in an ADR):
    HANDOVER, LESSONS and worker boards are read by sessions; the user's words may stay quoted, and a language-specific
    fact keeps its example. Human surfaces (TASKS, PLAN, reports, docs, chat) follow the project language.
32. **Task board (`TASKS.md`)** is the cross-session truth (built-in todos are session scratch). Work ONLY
    from `## Now` (max 3–5); every item has a verifiable `done-when:`; a finished item is marked `[x]` at
    once and **deleted at `/keel-handover`** as its one-liner lands in HANDOVER (a). Discoveries get one
    line in `## Discovered` immediately, triaged at session end. **Ids are per-lane and stable** (`co1`,
    `fro2`): never renamed, never reused — reports and `scratch/<id>/` cite them; on a team the
    orchestrator alone allocates them.
33. **Consolidation (`/keel-distill`)** when a cap is hit or every ~5 sessions. Defaults are solo values,
    tuned in `.claude/keel-caps` (the authority — never copy a cap number elsewhere). Old HANDOVER blocks:
    critical facts → LESSONS, raw block → `docs/handover-archive.md` **verbatim**. A lesson leaves by one
    of three exits: proven WRONG → **retired** (verbatim to `docs/lessons-retired.md` + ONE corrective line
    here) · still true after ~3 uses → **promoted** to a rule/skill/ADR/doc, the entry DELETED and one
    router line left in `## Index` · true but no longer cited → **cooled** to `docs/retro/<YYYY-MM>.md`
    with one router line. **A memory file's HEADER is doctrine, not state:** no date, measurement, pending
    decision or cap number. Procedure and reasons: `docs/memory-files.md`.
34. **Restorable compression.** Distillation never lossy-deletes: every distilled line points back to the
    raw record ("docs/handover-archive.md, block <date>"); the archive is never `@`-imported — grep it on demand.
35. **No vector DB / RAG for memory (by default).** Grep-able markdown beats embeddings on freshness,
    zero deps, and git-diffability; reconsider only at ~1,000+ note files or fuzzy "can't-name-it" recall.

## 10. Judgment — weighing requests and uncertainty
36. **Sanity-check, don't rubber-stamp.** Before implementing a request, check it against the project's
    architecture, conventions, and stated goals. If it conflicts with them, looks like a likely mistake,
    or a clearly simpler approach exists, say so **once, concretely** — the specific problem, its
    consequence, and an alternative — then stop. Do not refuse, lecture, or manufacture objections to
    appear rigorous: **silent compliance and reflexive pushback are both failures** — accuracy over
    agreement. Once the user confirms, their decision is **final** — implement well, don't re-litigate.
37. **Ground before you build.** Not confident that an API, mechanism or approach works the way you are
    about to use it? Do NOT invent it from memory. Check cheapest-first: `LESSONS.md`/ADRs + existing code →
    official docs → a research sub-agent. Say where you verified it ("per docs X"); no source = say you are
    unsure. Skip this for trivial diffs or things already verified this session.
    **A surprising measurement indicts your own INSTRUMENT first.** Before reporting "the system is
    wrong", re-derive the reference: window/argument semantics, invented parameters, defaults, raw vs.
    deduplicated counts, output ORDER, and a matcher's key (exempt by PATH, resolve by BASENAME). Report
    only once the instrument is cleared, and say which side you checked. **The MECHANISM sentence is a
    separate claim:** a right verdict can carry a wrong explanation — falsify it too, or write "unmeasured".
38. **Rule budget.** Capped like the memory files (`RULES` in `.claude/keel-caps`; the SessionStart hook
    warns). A new rule must earn its slot: merge it into an existing one, retire one, or promote the
    behaviour to a hook/permission (enforced beats written). Only what binds EVERY session belongs here —
    first-session text → `docs/bootstrap.md`, team text → `rules-team.md`, procedure → a skill, evidence →
    a report. Measure with `wc`, never quote the size here.
39. **Fix the class, not the instance.** Find the mechanism-level cause of a failing case and fix THERE —
    never hard-wire case-specific instructions so one example passes. Verified = a **variant the fix was
    not built on** also passes + the original case joins the regression set (§2.8, `tests/fixtures/`). A
    deliberate point-fix is OK only when **declared** ("point fix — generalize later" in TASKS/LESSONS).
    **FAILs count per CLASS, not per round label.** 2nd FAIL → an ACCEPTANCE SET first: every form seen so
    far, and the next round ships an offline table of the candidate fix over it (escapes AND misfires).
    3rd FAIL → stop patching and reopen the APPROACH: a closed list is chasing an open class.
    **A CLASS-shaped task names its SURFACES first:** when a property must hold EVERYWHERE (a language, a
    permission, a unit, a date format), the spec lists the surfaces — found by a SEARCH, not from memory —
    and that list IS the done-when.
    **Proving a fix by REMOVING it** has a mandatory order: fix → tests green → **COMMIT** → remove → show
    the break → restore (uncommitted, the restoring `git checkout` deletes the fix too). Remove it in
    file+suite order: a cached loader can let the broken test PASS alone and fail only in the suite.
40. **Team scale-up** — full text: `rules-team.md` (see the note at the end). Binds solo work too: caps are
    tuned in **`.claude/keel-caps`** — the AI proposes, the owner approves, never raised silently. Work
    that does not finish in one round, or one class of fix over many surfaces (§10.39), is an **EPIC**
    `E-<name>`: its body lives in an ADR/spec, never in `## Now`; it starts from a MEASUREMENT, not an
    intent; the board carries only the running sub-item `E-<name>/<n>`, each deliverable on its own; re-read the body before opening the next one. A `TASKS.md` item is ≤400 characters (detail goes
    to a spec), and **a delivery exists only as its file** — a chat summary is not one. Reports are never deleted.
41. **Human ownership (AI-assisted ≠ AI-verified)** — full text: `rules-team.md`. Binds solo work too:
    the human part of a `done-when` is performed by the human; evidence names WHO ran WHAT, HOW.
    **Comprehension gate** before a task starts: brief it, ask 2–3 questions specific to THIS task, log
    the Q&A in its spec, never re-ask an answered one (the owner may waive it for trivia). **Then measure the PREMISE** with a cheap
    read-only check — if it is false, the refutation IS the delivery and closes the task. **TIER** by
    risk: `T0` measurement/doc · `T1` product code, behaviour unchanged · `T2` behaviour, security, ADR,
    contract or prompt change (only T2 needs an independent check + the owner's half). An owner step
    must be able to FAIL (it names the string that means FAIL) and is rehearsed first. The full suite
    runs ONCE per tree: fresh at the merge/phase gate; a review reads that log (`make test-check`; no
    Makefile → the project's own dated test log).
42. **Parallel sessions — co-agents and agent teams** — full text: `rules-team.md`. Same-machine
    sessions have no merge layer, so every shared memory file (TASKS · LESSONS · HANDOVER · reports
    index · PLAN) has exactly ONE writer. Before a second session works in this repo, set the team up:
    `/keel-agent-team-create` (people on other machines: `/keel-team`).

> **Where 40–42 live:** a team project's CLAUDE.md carries `@rules-team.md`, so the full text is loaded
> at every start and again after every compaction. No team → the lines above are the whole rule.

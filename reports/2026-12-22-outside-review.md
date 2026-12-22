# 2026-12-22 — outside review of the kit: what changed and why

An outside session reviewed the kit at `82f4fc9`. The owner approved the changes below and asked for a pass
over `rules.md`. This file keeps the evidence that used to sit inside the rules.

## What the review found, checked
| Claim | Verdict |
|---|---|
| ~49 KB loaded in every session, 37 KB of it `rules.md` | true (48,953 bytes measured) |
| `block-dangerous.sh` lets 12 listed commands through | true; 4 were inside the hook's own stated scope, the rest are project-specific or the permission layer's job |
| Secret files can be read with `cat` | false: the `Read` deny rules stop `cat` and `sed` (tried). A script that opens the file is not covered |
| No measurement shows the kit helps | true. Plan: `reports/2026-12-22-kit-vs-no-kit-plan.md` |

## Size of the always-loaded files (bytes)
| File | Before | After, solo | After, team |
|---|---|---|---|
| `CLAUDE.md` | 3,833 | 3,942 | 3,942 |
| `rules.md` | 37,103 | 18,932 | 18,932 |
| `rules-team.md` | — | not loaded | 12,302 |
| `HANDOVER.md` | 3,070 | 3,070 | 3,070 |
| `LESSONS.md` | 3,580 | 3,580 | 3,580 |
| `TASKS.md` | 1,367 | 1,367 | 1,367 |
| **total** | **48,953** | **30,891** | **43,193** |

Whole context at the first call of a session (system prompt included), same instrument, one run each:
before **41,207** tokens · solo **34,464** (−6,743) · team **39,155** (−2,052).

## What left `rules.md`
- **§10.40–42 in full** → `rules-team.md`, imported by CLAUDE.md on team projects only. The parts that bind
  a solo project stay in `rules.md` under the same numbers.
- **§0 bootstrap text** → `docs/bootstrap.md` (needed in the first session only).
- **§1.4, §9.31–33, §10.37–39** were shortened: prose repeated in `docs/memory-files.md`, and field stories.
  §7 and §8 became one-liners: the detail is
  in `docs/security.md`, `/keel-research` and `research/README.md`. No rule number was removed. The old wording is kept below, verbatim.

A hook cannot load the team rules itself: Claude Code cuts hook output over 10,000 characters to a preview
([hooks docs](https://code.claude.com/docs/en/hooks.md)), and that file is larger. So the import line does the
loading, and the SessionStart hook only checks that a team has it.

- Rules 11, 12 and 15 changed in content, not only in length: see the two sections below. Rule 31 gained one
  exception: where the owner has waived the "shall I note this?" question, the note is written at once.

### `block-dangerous.sh`: from patterns to a reader
Closing the four holes with four more regexes made it worse in both directions. An independent check found 25
new false alarms in 98 harmless commands (a commit message that MENTIONS a forbidden command) and about 20
escapes one spelling away (`/bin/bash -c`, `bash -euo pipefail -c`, `| python3 2>/dev/null`). The class was "text
is not a command line" (rule 39), so the patterns were replaced by `shell_read.py`: it splits the command into
words like a shell and judges what runs. All reported forms of both kinds are the acceptance set in
`tests/unit/test_keel_hooks.py`. The old patterns remain only as the fallback when the reader cannot run.

A second check found that the first reader still SEARCHED for closing brackets: an apostrophe in a commit message
written as `-m "$(cat <<'EOF' …)"` hid the push after it (86 of 208 of this repo's own messages). The reader now
parses every bracket to its own end, and follows what reaches a shell's stdin. A third check found commands in
`( … )` after a keyword (`do (cd x && …)`) unread; lists of examples kept missing positions, so the tests now cross
45 positions a command can stand in with every class of command, and check the positions themselves with `bash -n`.

Replayed as text, never run, over 197,022 distinct Bash commands from this machine's past sessions:

| Question | Result |
|---|---|
| Does the reader fail? | 0 times; slowest 0.010 s |
| What does it block? | 4 commands, and all 4 really wipe the current folder (`cd x && rm -rf *`) |
| Does anything hide a `git push --force` added as the next line? | 92 commands; bash itself (`bash -n`) calls all 92 broken or unfinished |

### From a field team's review of the shorter `rules.md`
- Rule 11 asked for an independent review of every delivery, rule 41 only of T2 work. Both now say T2.
- One removed sentence came back (rule 39: remove a fix in file+suite order). The team had measured it: with the
  fix removed, the test passed alone and failed in the suite.
- The most-broken rule there is "push in one batch" (rule 15): six recorded violations. It is now a hook,
  `push-batch.sh`, at the owner's request.
- `rules-team.md` now has its own size gate (`RULES_KB`).

### Live check that the import does what it should (2026-12-22, Claude Code 2.1.351)
Headless sessions in two copies of the template that differ only in the `@rules-team.md` line. A probe word was
put into `rules-team.md` only; an `InstructionsLoaded` hook logged every loaded file.

| Copy | Startup | `--resume` | After a real `/compact` |
|---|---|---|---|
| solo (no import) | not loaded, word unknown | not loaded, word unknown | not loaded, word unknown |
| team (import) | loaded, word known | loaded, word known | loaded, word known |

Instrument note: the first runs sat in Claude Code's own scratch folder, where NO project memory loads, and
read as "the import does not work". Run such a probe in an ordinary directory.

## The old wording, verbatim

### Rule 4

> 4. **`HANDOVER.md` is updated BEFORE every compact/session end** (before a manual compact, the
>    `/keel-compact` skill bundles this + the cap check, then hands off to `/compact`) — one dated **session block** (newest
>    first) with (a) completed, (b) tried-and-failed (so they aren't retried), (c) latest updates,
>    (d) next steps — in ENGLISH (machine-read memory, §9.31). **Hard cap: max 3 blocks / ~150 lines** (it is `@`-imported into every session — bloat
>    is a per-session token tax and an adherence tax) — and in KB, ONE FACT PER LINE (a per-line cap is enforced: a line
>    cap alone stayed green while one line reached 135 KB). Refresh the block at each WORK BLOCK's end, not only
>    at session end. On overflow run **`/keel-distill`** (§9.33): oldest
>    block's critical facts → `LESSONS.md`, raw block → `docs/handover-archive.md` verbatim. Default is a
>    **single root** handover. On large multi-area projects the AI may create **per-area handovers**
>    (`<area>/HANDOVER.md`, e.g. backend/frontend/agent) when an area needs its own — the root then indexes
>    them (program-level + links). Whenever it creates one it **registers the structure in
>    `docs/architecture.md`** (§1.6) and wires a nested `<area>/CLAUDE.md` `@`-import. Split only when the
>    single file grows unwieldy — see `HANDOVER.md` → "Scaling: per-area handovers".

### Rule 31

> 31. **Hot-path critical notes (`LESSONS.md`).** The MOMENT the user corrects the AI, an approach fails,
>     a must-run/periodic test is identified, or a mid-project rule is agreed — the AI asks **"shall I
>     note this?"** and on approval appends an atomic, dated, tagged line (`[rule] [test] [fail] [gotcha]`)
>     to `LESSONS.md` **immediately** — never "at compact time" (a session can die before compact runs).
>     **Read before you append** (the file is already in context — this costs nothing): does an entry
>     already say it (strengthen that one, keep its date), CONTRADICT it (the older one may be the
>     retired-correction line of a lesson measured wrong — then you are about to re-learn it), or has
>     it graduated (a `## Index` router line means the knowledge lives in a rule/skill/ADR/doc now)?
>     `LESSONS.md` differs from `rules.md`: rules = the constitution written at project start; lessons =
>     critical user↔AI knowledge **accumulated during** the project. **Machine-memory language =
>     ENGLISH:** HANDOVER/LESSONS/worker boards are read by sessions, not humans — EN costs fewer
>     tokens per always-imported line; write them in English on every project regardless of the
>     project language (the user's verbatim words may stay quoted in their language; human surfaces —
>     TASKS/PLAN/reports/docs — follow the project language; owner-facing questions are surfaced in
>     CHAT in the project language (on teams: by the orchestrator only, §10.42), the file line stays EN — and a LANGUAGE-SPECIFIC domain fact
>     (morphology, a locale's casing/collation trap) keeps its example in that language: translating
>     the example destroys the lesson).

### Rule 32

> 32. **Task board (`TASKS.md`).** Cross-session tasks live in `TASKS.md` (built-in todos are session
>     scratch only). Work ONLY from `## Now` (max 3–5); every item has a verifiable `done-when:`; a
>     finished item is marked `[x]` immediately and **deleted at `/keel-handover`** as its one-liner lands in
>     the new HANDOVER block (a) — git is the archive; mid-session discoveries get one line in
>     `## Discovered` immediately, triaged at session end.
>     **Ids are per-lane and stable** (`co1`,`fro2`): a lane's lowercase prefix is fixed when the
>     lane is born, numbers are allocated by the ORCHESTRATOR only, and an id is NEVER renamed or
>     reused — reports, `scratch/<id>/` and citations carry it (§10.40). Reassignment moves the id
>     WITH the work; per-agent throughput is counted from the author folder, not the prefix.

### Rule 33

> 33. **Consolidation (`/keel-distill`).** The caps are SOLO DEFAULTS — a team project tunes them in
>     `.claude/keel-caps` (§10.40); the SessionStart hook reads that file, skills/headers follow it. Memory
>     written but never reviewed degrades: when caps hit (defaults: HANDOVER > 3 blocks/~150 lines, LESSONS > ~250, TASKS >
>     ~100 lines) or every ~5 sessions, run `/keel-distill` — rotate old blocks (critical → LESSONS,
>     raw → `docs/handover-archive.md` **verbatim**), dedup/merge lessons, and work BOTH exits — the
>     file has an inflow valve (the per-entry budget) and fills to its cap whenever these idle: a lesson
>     proven WRONG is **retired** (moved verbatim to `docs/lessons-retired.md` with its refutation;
>     ONE corrective line stays here — never silently deleted, never left as a `SUPERSEDED` stub paying
>     rent in an always-loaded file); a lesson still TRUE after ~3 applications is **promoted** into
>     rules (conduct) / skills (procedure) / ADRs (decision) / docs (domain fact) (file-scoped ones → a
>     `paths:`-scoped `.claude/rules/` rule, or a `paths:`-scoped SKILL when the cluster must survive
>     a mid-task compaction; **promotion DELETES the entry** — its one pointer is a router line in
>     LESSONS `## Index`, never a "moved to X" stub), and lint for contradictions. **A third exit —
>     COOL:** an entry still true but no longer CITED (from `## Index` or any report/spec/ADR — the
>     measurable proxy for "applied") moves verbatim to `docs/retro/<YYYY-MM>.md` with one router line
>     left; cooling is neither deletion nor retirement (`docs/retro/README.md`).
>     **A memory file's HEADER is doctrine, not state:** it says how the file works, is written once and
>     frozen, and carries no date, measurement, pending decision, cap NUMBER (`.claude/keel-caps` is the
>     authority — a copy drifts) or chat quote; those go in the BODY or the proper board. Detail that
>     merely restates these rules lives in `docs/memory-files.md`, not in a header paid every session.

### Rule 37

> 37. **Ground before you build.** When not confident that an API, mechanism, or approach works the way
>     you're about to use it (unfamiliar library, framework hook, architectural pattern), do NOT invent it
>     from memory — hallucinated APIs are common and confidently wrong. Check prior art cheapest-first:
>     `LESSONS.md`/ADRs + existing code patterns → official docs → a research sub-agent for anything bigger.
>     State where you verified it ("per docs X"); no citable source = say you're unsure and check first.
>     **Proportionality:** skip for trivial one-sentence diffs or things already verified this session.
>     **A surprising measurement indicts your own INSTRUMENT first.** Before reporting "the system is
>     wrong", re-derive the reference: assumed window/argument semantics, invented parameters, defaults
>     that don't match, raw vs. deduplicated counting, output ORDER, and a matcher's AXIS — basename and
>     path are different keys and mixing them fails BOTH ways: an exemption keyed by basename spares every
>     same-named file (one `README.md` entry exempted 25), a check matching only paths calls basename-only
>     references dead (~54% false staleness). Exempt by PATH, resolve by BASENAME. Report the discrepancy
>     only once the instrument
>     is cleared — and say which side you checked. **The MECHANISM sentence is a separate claim:** a right verdict
>     can carry a wrong explanation nobody re-checks (field: six in one day) — falsify it too, or write
>     "unmeasured". (Field: bit four times in one project; a probe's
>     exclusive `< end` against a tool's inclusive end manufactured a suspiciously clean ratio, and a
>     raw `count()` reference read ~17% high on unmerged row versions — the TOOL was right both times.)

### Rule 38

> 38. **Rule budget.** Capped like the memory files: **~400 lines**, `.claude/keel-caps`-tunable (the
>     SessionStart hook warns on overflow). A new rule must earn its slot — merge it into an existing
>     rule, retire one, or promote the behavior to a hook/permission (enforced beats written); a
>     constitution too long to hold in attention is decoration. **Measure, do not quote:** the stock
>     TEMPLATE is what `wc -l rules.md` says on a fresh clone (~393 at v0.8.39), so your project's own
>     rules get the REMAINDER — check it before adding, and if the remainder is too thin the answer is
>     to retire template text or raise `RULES` in `.claude/keel-caps`, not to squeeze. A hard-coded
>     pair here rots: the previous "~290 / ~110" was written once and was 50 lines stale within a
>     fortnight, in the very rule that forbids a copied cap number (§9.33). (It was ~300 total until
>     2026-08-18, which measured out as ~6 lines for the project and
>     forced every real project to raise the cap on day one — the default was wrong, not the projects.)
>     Template text that merely restates a skill is compressed to the invariant + the pointer.

### Rule 39

> 39. **Fix the class, not the instance.** When a fix targets one failing case (a query, a test, an input),
>     find the mechanism-level cause and fix THERE — never hard-wire case-specific instructions into
>     runtime prompts or code so one example passes. Verified = a **variant case the fix was not built on**
>     also passes + the original failing case joins the regression/golden set (§2.8, `tests/fixtures/`).
>     A deliberate point-fix is OK only when **declared**: "point fix — generalize later" in TASKS/LESSONS.
>     **FAILs count per CLASS, not per round label** (r8b, r9c, a sibling id on the same defect = ONE
>     tally). **2nd FAIL of a class → ACCEPTANCE SET first:** every form seen so far in one set; the next
>     round ships an offline table of the candidate fix over it (escapes AND misfires) before any wip.
>     **3rd FAIL stops the patch loop:** reopen the APPROACH (epic? wrong layer? owner desk?) — one escape
>     closed per round is a closed list chasing an open class (field: grammar rules r9/r11; a class ran
>     14+ rounds while counted per label).
>     **A CLASS-shaped task names its SURFACES first.** When the done-when is a property that must hold
>     EVERYWHERE (a language, a permission, a unit, a date format), the spec enumerates the surfaces —
>     found by a SEARCH, not from memory — and that list IS the done-when. Skip it and the property is
>     fixed one surface per round, each next one discovered only when the owner tests again: field case,
>     one product's English support took 28 deliveries across 4 lanes over 20 days, every one correct.
>     Proving a fix by REMOVING it (revert-sensitivity) has a mandatory order: fix → tests green →
>     **COMMIT** → remove → show the break → restore (on an UNCOMMITTED fix the `git checkout` ending
>     the probe deletes the fix too); remove in file+suite order — a cached loader hides it otherwise.

### Sections 7 and 8

> ## 7. Supply-chain / dependency security (details: docs/security.md)
> 20. **Exact version pinning:** all dependencies pinned with `==`; **`>=`, `~=`, `^` are FORBIDDEN**
>     (supply-chain attack prevention). All dependency files live in `requirements/`: direct deps in
>     `requirements/base.txt`; full transitive + **hash** lock in `requirements/base.lock`
>     (`pip-compile --generate-hashes`); dev tooling in `requirements/dev.{txt,lock}`. (For Node: lockfile + `npm ci`.)
> 21. **Hash-verified install:** `pip install --require-hashes -r requirements/base.lock`.
> 22. **Container:** multi-stage build + **non-root** (`USER appuser`) + **`.pth` injection scan**
>     (high-signal pattern). `.dockerignore` prevents `.env`/secrets from leaking into the image.
> 23. **New dependency:** question its necessity + check for typosquatting/repo health → add with `==` →
>     refresh the lock → `pip-audit` → rebuild/test.
> 24. **CI:** a security job runs on every PR/`main` push (pip-audit + hash-verify + `.pth` scan) —
>     **shaped to the §6 contribution model:** fork PRs receive NO repo secrets, so the gating suite must
>     pass secret-less (a live-cred/network test SKIPs, never fails); a bootstrap that pruned `.github/`
>     reverses the prune at team scale-up (ADR addendum, never a silent re-add).
> 25. **If a dependency-attack is suspected:** follow the **emergency checklist** in docs/security.md.
> 26. In production, secrets live in Vault/a secret store; network egress is allowlisted. Roadmap: SBOM,
>     Sigstore, Dependabot/Renovate + manual approval, private package mirror.
>
> ## 8. Research (optional, opt-in — ask first)
> 27. **Ask before researching.** External research (GitHub, articles/papers, LinkedIn, Hugging Face, the
>     web) runs **only when the user opts in** — offered at bootstrap (§0d) or on request. If declined, skip
>     it silently. The reusable workflow is the `/keel-research` skill (`.claude/skills/keel-research/`), which
>     delegates to the `researcher` subagent (`.claude/agents/`).
> 28. **Layout:** findings live under `research/<platform>/` — one subfolder per source (`github/`,
>     `articles/`, `linkedin/`, `huggingface/`, `web/`, ...). Each keeps a `findings.md` (distilled, cited
>     notes) + raw downloads under `research/<platform>/downloads/` (git-ignored — large/copyrighted, not
>     committed). See `research/README.md`.
> 29. **Verify, don't trust (per §4).** Web/sub-agent findings are verified before use; every claim in a
>     `findings.md` carries its **source URL** + a confidence note, and low-signal/paywalled sources are flagged.
> 30. `research/` is the **evidence trail**, not the final architecture — conclusions that drive a decision
>     go into an **ADR** or `docs/`.

### Rule 11

> 11. Use sub-agents for parallelizable work; but never accept their output blindly — as the main agent,
>     **verify** it (does it work, does it match the architecture/rules, did it leave stray files) and fix
>     if needed. (Note: outputs from external guides/docs are applied with the same verification.) Reusable
>     subagents live in `.claude/agents/`: `researcher` (cited prior-art scouting), `verifier`
>     (adversarial "try to refute it" checks) and `auditor` (rules-compliance spot-check via `/keel-audit`).
>     Mechanism guide: `docs/steering.md`.
>     **Self-check before you deliver:** nothing is marked `delivered` straight from your own keyboard —
>     an INDEPENDENT sub-agent code-reviews the diff first (scope: changed files + what the `done-when`
>     CLAIMS; a measurement claim gets its probe re-run — where policy denies a worker sub-agents, §10.41
>     names the routed-review substitute), findings fixed and re-reviewed until clean;
>     the orchestrator gates its OWN changes the same way before committing. Its output still isn't
>     taken blindly (verify each finding, record why one was rejected), and it never replaces §10.41's
>     routed review — you still don't pick your own official reviewer.

### Rule 12

> 12. **Secrets are never committed/pushed.** `.env` is git-ignored; only `.env.example` (with empty
>     values) is tracked. Every new secret key is added to both `.gitignore` and `.env.example`.
>     (Enforced, not just advised: `.claude/settings.json` denies reading `.env`/secrets and a
>     `PreToolUse` hook blocks staging a `.env` — see `.claude/hooks/`.)

### Rule 15

> 15. **Commit at every meaningful unit of work; PUSH in a batch at a boundary** (phase end, or session end /
>     `/keel-compact`) — ONE approval, not a prompt per commit. Push happens **only after user approval** (the
>     `ask` on push stays — the enforced backstop, never removed). Host files set at bootstrap (§0a): GitHub
>     `.github/`; GitLab `.gitlab-ci.yml` + MR templates; **no remote** = commit locally only.

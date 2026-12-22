# docs/bootstrap.md — fitting the template to a project (rules.md §0, item 0 in full)

> Needed in the FIRST session only, so it is not loaded with the rules. `rules.md §0` keeps the hard
> limits and the (a)–(e) letters other files cite.

0. **(First session only) Bootstrap — fit the template to THIS project.** Before anything else, understand
   the project (goal, type, constraints, target platforms/hosts) and ask the **project language** (e.g.
   Turkish or English) for docs — that choice governs the HUMAN surfaces (docs, TASKS.md, PLAN.md,
   `reports/team/*`); the MACHINE-memory files (HANDOVER.md · LESSONS.md · worker boards) are
   English by default (§9.31; another choice is written as an ADR). Then propose a tailoring plan and **apply it only after user approval** —
   never silently keep, delete, add, or **overwrite**. First pick the mode:

   - **Mode A — New / greenfield project** (empty or near-empty repo): the template files are the starting
     point. Go straight to the tailoring plan (a)–(e) below.
   - **Mode B — Adopt into an EXISTING project** (brownfield): the project already has code + history;
     the template is *overlaid, never dumped on top*. **Non-destructive is the hard rule** — their
     `.git` is KEPT (never re-init, no `rm -rf .git`), only MISSING paths are added, and anything
     present or conflicting is merged from a shown diff with approval, never overwritten. Run
     **`/keel-adopt`**, which carries the procedure (inventory & classify · back-fill
     `docs/architecture.md` + HANDOVER (a) from the REAL code, not placeholders · adopt §7 security as
     a migration that doesn't break a working build · record the adoption as an ADR) before (a)–(e).

   The tailoring plan (both modes) covers:
   - **(a) Prune what's unneeded** — list template parts to remove *with reasons*, then **cascade the
     removal**: grep the removed part's name across every `.md` (README.md, CLAUDE.md, docs/* incl.
     `docs/user_manual.md`, HANDOVER.md, folder READMEs) and **update or delete every reference** so no
     dangling mention or architectural confusion remains — dropping GitHub means `.github/` AND §6 AND
     every README mention, in the same pass.
   - **(b) Add what's missing** — if the project needs files/folders the template lacks (a specific source
     layout, a service/worker dir, a data pipeline, etc.), propose them and create **only after approval**.
   - **(c) Instantiate a layout profile** from `docs/layouts.md` (ML, service/API, CLI, ...) or a mix.
     (Mode B: **map the existing layout** to the nearest profile — don't create parallel folders beside it.)
   - **(d) Optional research** — ask whether to run external research first (see §8); skip silently if declined.
   - **(e) Record the tailoring** — note what was removed/added/renamed and why in the first
     `HANDOVER.md` session block (a) (or a short ADR), so later sessions understand why the tree differs
     from the stock template.

   After the tailoring is applied, run **`/keel-plan`**: propose the phase DAG (phases · gates ·
   dependencies) and, on approval, seed `PLAN.md` + `TASKS.md ## Now` from its first wip leaf.

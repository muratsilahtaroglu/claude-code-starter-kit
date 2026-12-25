---
name: keel-adopt
description: Adopt Keel's discipline into an EXISTING project (brownfield) — inventory, non-destructive merge, back-fill docs from real code, migrate security. Never overwrites.
---

# /keel-adopt — bring an existing project under Keel discipline (brownfield)

Use when the project **already has code + history** (docs/bootstrap.md, Mode B). Goal: overlay the template's
discipline **without clobbering anything**. Non-destructive is the hard rule — propose the full plan, get
approval, then act. Nothing is overwritten without a shown diff + an explicit yes.

## 1. Inventory & classify
Bucket every template path against the repo and report the three lists **before touching anything**:
- **missing** → safe to add as-is.
- **present** (project already has its own: `README.md`, `.gitignore`, `pyproject.toml`, `Makefile`,
  `CLAUDE.md`, `Dockerfile`, ...) → **merge**, never replace.
- **conflicting** (same path, different intent) → show a diff, ask.

Safe bulk-add of only-missing files (never `cp -r` over the top; never `rm -rf .git`). Copy from a FRESH
CLONE, never from a kit folder somebody works in: such a folder also holds git-ignored files (its
`settings.local.json`, `ritual-log`, snapshots of its memory, test logs). `<keel>` = the kit's URL or a local
kit folder; `<scratch>` = this session's own temp folder (rules.md §3.10). Run it with `-n` first and read the list:
```bash
rm -rf <scratch>/keel-latest && git clone --depth 1 <keel> <scratch>/keel-latest &&
rsync -av --ignore-existing <scratch>/keel-latest/ ./ --exclude=/.git --exclude=/README.md --exclude=/LICENSE \
  --exclude='/reports/2*.md' --exclude='/research/*/findings.md' \
  --exclude=/.claude/last-audit
```
The excludes are the kit's OWN record (its reports, findings, README, license, audit clock), not discipline. No `rsync`
(Windows): copy with `robocopy /E /XC /XN /XO` and leave the same paths out. Done with the clone, also for the
hunk-by-hunk merges below? `rm -rf <scratch>/keel-latest`.

**Will git carry it?** `git add -n .claude/settings.json .claude/hooks/block-dangerous.sh rules.md` must not
say "ignored". A project that ignores `.claude/` keeps the hooks and skills on this ONE machine: propose
un-ignoring them (the kit's `.gitignore` lists the few files under `.claude/` that stay local).

## 2. Back-fill the living docs from real code
- `docs/architecture.md` ← reverse-engineer the **current** module map (what each real dir/file does; status ✅).
- `HANDOVER.md` ← write the FIRST session block: (a) what already exists / works **today** (not blank
  placeholders); seed `LESSONS.md` with known gotchas and `TASKS.md ## Now` with the actual next work.
- Capture the adoption itself as an ADR in `docs/adr/` (what was added / merged / deferred and why).

## 3. Reconcile discipline
- **Merge, don't replace** an existing `CLAUDE.md` and `.claude/settings.json` (union the permissions; keep the project's).
- Map the existing source layout to the nearest `docs/layouts.md` profile — don't create parallel folders beside it.
- Prune template parts the project won't use, cascading reference cleanup (rules.md §0a).
- **Multi-user team?** Ask who the project OWNER (founder) is — default the adopter, never assumed —
  and write their `git config user.name` into `.claude/project-owner`: governance files become
  owner-only via the `owner-guard` hook (docs/steering.md "Multi-user"). Single-user: skip, no file.

## 4. Security migration (rules.md §7 — as a migration, not a rewrite)
- Freeze **currently-installed** versions into `==` in `requirements/base.txt`; `pip-compile --generate-hashes`.
- `pip-audit`; fix criticals first. **Don't break a working build** chasing the ideal — stage it over phases.

- **CI:** the kit's `kit-tests` job installs pytest and pytest-xdist from `requirements/dev.lock`. rsync kept the
  project's own lock if it had one: add the two pins (the kit's `dev.txt` has them) and refresh the lock, or
  leave that job out of `ci.yml`. Otherwise the first CI run is red.

## 5. Approve → commit
Present the plan as three columns — **add · merge · defer** — with reasons. On approval, apply, then propose
an approved commit (rules.md §6). Update `HANDOVER.md` before ending the session (rules.md §1.4).

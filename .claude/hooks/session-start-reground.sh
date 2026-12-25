#!/usr/bin/env bash
# SessionStart hook (sources: startup|resume|clear|compact). stdout IS added to Claude's context
# (unlike PreCompact, which cannot inject). On a context RESET (compact|resume|clear) it emits a
# re-read directive to recover lost state; on a cold startup it emits a lighter orientation nudge
# (nothing was lost — no need to command "work only on ## Now"). Always emits memory-file cap
# warnings. Always exits 0 — never blocks a session.
set -u
DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"

# Extract ONE '## <name>' section body from a memory file. The terminator is "the next '## '
# heading, whatever it is" — never a named one: TASKS.md section ORDER is not fixed ('## Review'
# is created on first use and no document says where), so a hard-coded /^## Next/ silently ran to
# EOF and swallowed every later section. Measured: 12 of the 24 possible orderings mis-parsed,
# producing up to 3 phantom "no evidence" warnings (audit 2026-08-18,
# reports/2026-08-18-hook-audit.md). '### <lane>' subheadings are kept — worker lanes live there.
section() { # $1 = file · $2 = heading alternation, e.g. 'Now' or 'Now|Review'
  sed -n "/^## \($2\)/,/^## /{/^## /d; p}" "$1" 2>/dev/null
}

# Claude Code pipes a JSON payload with the trigger "source" on stdin; read it (non-fatal if absent).
payload="$(cat 2>/dev/null || true)"
source="$(printf '%s' "$payload" | sed -n 's/.*"source"[[:space:]]*:[[:space:]]*"\([a-zA-Z]*\)".*/\1/p')"

# Session baseline (session_tree.py): what the tree looked like when THIS session started, so the Stop
# nudge, the manual-compact gate and the STALE-DISK marker judge this session's work, not a team
# tree that is never clean. Written once per session id (a compact/resume keeps the first one);
# silent and non-fatal — without it those hooks fall back to the old dirty-tree test.
bl_sid="$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
bl_tp="$(printf '%s' "$payload" | sed -n 's/.*"transcript_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
[ -n "$bl_sid" ] && python3 "$(dirname "$0")/session_tree.py" baseline "$DIR" "$bl_sid" "$bl_tp" >/dev/null 2>&1

case "$source" in
  compact|resume|clear)
    echo "[keel] Context was reset ($source) — re-read HANDOVER.md (TOP block = current state), LESSONS.md, TASKS.md '## Now', and PLAN.md (current focus) to recover state before continuing; resume from a '## Now' item (or run /keel-continue: it does this actively and ends in one of resume / take the next assigned item / idle)."
    echo "[keel] Post-reset self-check (30s, inline — no sub-agent): does the in-flight work still respect rules.md §3 layout / §5 security / §2 tests? Catch drift at the reset point; /keel-audit is the deep pass when due." ;;
  *)
    echo "[keel] Keel project — skim HANDOVER.md (top block) · LESSONS.md · TASKS.md '## Now' · PLAN.md (current focus) to get oriented (rules.md §1); /keel-continue does this actively (cross-checks memory vs git, then resumes, takes the next assigned item, or reports idle)." ;;
esac
# HANDOVER.local.md (git-ignored) replaces HANDOVER.md as the session record where it exists: a repo whose
# HANDOVER.md is a shipped template (docs/memory-files.md). Nothing @-imports it, so say it here.
hand="HANDOVER.md"
if [ -f "$DIR/HANDOVER.local.md" ]; then
  hand="HANDOVER.local.md"
  hand_ag=""
  [ -n "$bl_sid" ] && [ -f "$DIR/.claude/agent-team-sessions" ] \
    && hand_ag="$(grep -m1 "^${bl_sid} " "$DIR/.claude/agent-team-sessions" 2>/dev/null | awk '{print $2}')"
  # A worker writes its own board, never the handover (rules §10.42).
  if [ -z "$hand_ag" ] || ! grep -q '^Role: worker' "$DIR/.claude/agents/team-${hand_ag}.md" 2>/dev/null; then
    echo "[keel] This repo's session record is HANDOVER.local.md (NOT auto-loaded) — READ its top block now; write session blocks there, never in HANDOVER.md."
    git -C "$DIR" check-ignore -q HANDOVER.local.md 2>/dev/null   # 1 = not ignored (or tracked) · 128 = not a repo
    [ $? -eq 1 ] && echo "[keel] HANDOVER.local.md is NOT git-ignored here: add it to .gitignore, or a commit may publish it. Already tracked? Also 'git rm --cached HANDOVER.local.md'."
  fi
fi

# Cap checks (rules.md §9.33): warn when a memory file needs /keel-distill. The numbers below are the
# SOLO DEFAULTS — a team project tunes them in .claude/keel-caps (PROTECTED: /keel-update never touches
# it; owner-only via owner-guard; rules.md §10.40), one KEY=NUMBER per line:
#   HANDOVER=150  LESSONS=250  TASKS=100  RULES=400  HANDOVER_BLOCKS=3  REVIEW_DAYS=3  AUDIT_COMMITS=25
#   HANDOVER_KB=24  LESSONS_KB=40  TASKS_KB=16  RULES_KB=48  CLAUDE_KB=16  CONTEXT_KB=120
# The _KB caps exist because a LINE cap is blind to line LENGTH: measured on a live project, HANDOVER
# read 146/150 lines (green) at 244 KB — one line held 135 KB — and auto-compact fired 3x in 5 min.
# The AI PROPOSES a raise (headcount grew, board starves), the USER approves, the file pins it — never
# raised silently. Skills (distill/compact) and template headers defer to this same file.
cap_H=150; cap_L=250; cap_T=100; cap_R=400; cap_B=3; cap_RD=3; cap_AU=25
kb_H=24; kb_L=40; kb_T=16; kb_R=48; kb_C=16; kb_ALL=120
if [ -f "$DIR/.claude/keel-caps" ]; then
  while IFS='=' read -r k v || [ -n "$k" ]; do   # `|| [ -n ]`: a last line without a newline still counts
    # Strip an inline "# comment" BEFORE keeping digits: `HANDOVER_KB=10  # lowered 2026-09-25` read
    # as 1020260925 (found in review — the Python readers split on '#', this reader did not).
    v="${v%%#*}"
    k="$(printf '%s' "$k" | tr -d '[:space:]\r')"; v="$(printf '%s' "$v" | tr -cd '0-9')"
    [ -n "$v" ] || continue
    case "$k" in
      HANDOVER) cap_H=$v ;; LESSONS) cap_L=$v ;; TASKS) cap_T=$v ;;
      RULES) cap_R=$v ;; HANDOVER_BLOCKS) cap_B=$v ;; REVIEW_DAYS) cap_RD=$v ;; AUDIT_COMMITS) cap_AU=$v ;;
      HANDOVER_KB) kb_H=$v ;; LESSONS_KB) kb_L=$v ;; TASKS_KB) kb_T=$v ;;
      RULES_KB) kb_R=$v ;; CLAUDE_KB) kb_C=$v ;; CONTEXT_KB) kb_ALL=$v ;;
    esac
  done < "$DIR/.claude/keel-caps"
fi
# A RAISED line cap scales its KB default in the same proportion (unless <FILE>_KB is set): an owner
# who chose LESSONS=1000 must not meet a second, hidden 40 KB limit. Same rule as
# .claude/keel-compact-check.py (pinned equal by a test).
kbset() { [ -f "$DIR/.claude/keel-caps" ] && grep -qE "^[[:space:]]*$1[[:space:]]*=[[:space:]]*[0-9]" "$DIR/.claude/keel-caps"; }
kbscale() { # $1=kb_default $2=line_cap $3=line_default
  if [ "$2" -gt "$3" ]; then echo $(( ($1 * $2 + $3 - 1) / $3 )); else echo "$1"; fi
}
kbset HANDOVER_KB || kb_H=$(kbscale 24 "$cap_H" 150)
kbset LESSONS_KB  || kb_L=$(kbscale 40 "$cap_L" 250)
kbset TASKS_KB    || kb_T=$(kbscale 16 "$cap_T" 100)
kbset RULES_KB    || kb_R=$(kbscale 48 "$cap_R" 400)
if ! kbset CONTEXT_KB; then
  d=$(( (kb_H + kb_L + kb_T + kb_R + kb_C) * 5 / 6 )); [ "$d" -gt "$kb_ALL" ] && kb_ALL=$d
fi
warn_cap() { # $1=file $2=max_lines
  [ -f "$DIR/$1" ] || return 0
  lines=$(wc -l < "$DIR/$1" 2>/dev/null || true)
  lines=${lines:-0}
  if [ "$lines" -gt "$2" ]; then
    echo "[keel] $1 is ${lines} lines (cap ~$2, project-tuned via .claude/keel-caps) — run /keel-distill before adding more."
  fi
}
warn_cap "$hand" "$cap_H"
warn_cap "LESSONS.md" "$cap_L"
warn_cap "TASKS.md" "$cap_T"

# Size check (bytes), per always-loaded file and in total — the axis the line caps cannot see.
# Names the longest line too: in the field case one line WAS the overflow, and "split that line"
# is a different remedy from "rotate a block".
total_b=0
warn_kb() { # $1=file $2=max_kb $3=who pays for it
  [ -f "$DIR/$1" ] || return 0
  b=$(wc -c < "$DIR/$1" 2>/dev/null || echo 0); b=${b:-0}
  total_b=$((total_b + b))
  if [ "$b" -gt $(( $2 * 1024 )) ]; then
    longest=$(awk '{ if (length($0) > m) { m = length($0); n = NR } } END { printf "line %d, %d chars", n, m }' "$DIR/$1" 2>/dev/null)
    echo "[keel] $1 is $((b / 1024)) KB (cap ${2} KB, .claude/keel-caps) — longest: ${longest}. ${3:-Every session loads it IN FULL}: split long lines into one fact each (narrative → a report) or /keel-distill."
  fi
}
warn_kb "HANDOVER.md" "$kb_H"; warn_kb "LESSONS.md" "$kb_L"; warn_kb "TASKS.md" "$kb_T"
warn_kb "rules.md" "$kb_R"; warn_kb "CLAUDE.md" "$kb_C"
# The local record has the same cap, but it is read on demand: not part of the always-loaded total.
if [ "$hand" != "HANDOVER.md" ]; then keep_b=$total_b; warn_kb "$hand" "$kb_H" "Every session reads it"; total_b=$keep_b; fi
# rules-team.md (§10.40-42 in full) is always-loaded only where CLAUDE.md imports it: a solo project
# does not pay for the team rules. Imported -> counted in the total like the rest.
team_import=0
grep -qE '(^|[[:space:]])@(\./)?rules-team\.md([[:space:],;)]|$)' "$DIR/CLAUDE.md" 2>/dev/null && team_import=1
[ "$team_import" = 1 ] && warn_kb "rules-team.md" "$kb_R"
if [ "$total_b" -gt $(( kb_ALL * 1024 )) ]; then
  echo "[keel] always-loaded memory totals $((total_b / 1024)) KB (cap ${kb_ALL} KB, CONTEXT_KB) — paid by EVERY session start and again after every compaction."
fi

# STALE-DISK debt (written by pre-compact-snapshot.sh): a compaction — usually AUTO — crossed a
# dirty tree whose durable surface was untouched, so the WHY of that work may live only in the
# summary. A systemMessage dies with the context it warns; this line is what survives.
# ROLE-AWARE (rules §10.42 — found in review: the first version told EVERY session, workers included,
# to run /keel-handover, a ritual workers may not run): a WORKER sees only its OWN tagged markers and
# settles them in its board; the orchestrator / a solo session sees the rest and settles them in
# HANDOVER. Cleared once that surface is newer than the marker. GNU date/stat; elsewhere this check is
# skipped with one line saying so (never silently).
if [ -f "$DIR/.claude/ritual-log" ]; then
  sd_sid="$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
  sd_me=""
  [ -n "$sd_sid" ] && [ -f "$DIR/.claude/agent-team-sessions" ] \
    && sd_me="$(grep -m1 "^${sd_sid} " "$DIR/.claude/agent-team-sessions" 2>/dev/null | awk '{print $2}')"
  is_worker() { grep -q '^Role: worker' "$DIR/.claude/agents/team-$1.md" 2>/dev/null; }
  if [ -n "$sd_me" ] && is_worker "$sd_me"; then
    sd_surface="reports/team/${sd_me}/board.md"
    sd=$(grep -F " STALE-DISK @${sd_me}:" "$DIR/.claude/ritual-log" 2>/dev/null | tail -1 | cut -c1-19)
    sd_fix="write the WHY into your board's findings inbox (${sd_surface}) — never HANDOVER, the orchestrator syncs it —"
  else
    sd_surface="$hand"
    sd=""
    while IFS= read -r l; do
      tag=$(printf '%s' "$l" | sed -n 's/.* STALE-DISK @\([^:]*\):.*/\1/p')
      if [ -z "$tag" ] || ! is_worker "$tag"; then sd=$(printf '%s' "$l" | cut -c1-19); fi
    done <<EOF
$(grep ' STALE-DISK' "$DIR/.claude/ritual-log" 2>/dev/null | tail -200)
EOF
    sd_fix="write/refresh this session's block in ${hand} (/keel-handover)"
  fi
  if [ -n "$sd" ]; then
    sd_s=$(date -d "$sd" +%s 2>/dev/null || echo "")
    h_s=$(stat -Lc %Y "$DIR/$sd_surface" 2>/dev/null || echo 0)
    if [ -z "$sd_s" ]; then
      echo "[keel] STALE-DISK marker at ${sd} could not be timed here (GNU date needed) — check ${sd_surface} by hand."
    elif [ "$sd_s" -gt "${h_s:-0}" ]; then
      echo "[keel] STALE-DISK debt: at ${sd} a compaction crossed a dirty tree with ${sd_surface} untouched — the WHY of that work may exist only in the summary. ${sd_fix} BEFORE new work."
    fi
  fi
fi

# Rule-budget check (rules.md §10.38): the constitution is capped like the memory files — a rules.md
# nobody can hold in attention stops steering anything.
if [ -f "$DIR/rules.md" ]; then
  rlines=$(wc -l < "$DIR/rules.md" 2>/dev/null || true)
  rlines=${rlines:-0}
  if [ "$rlines" -gt "$cap_R" ]; then
    echo "[keel] rules.md is ${rlines} lines (budget ~${cap_R} lines — rules.md §10.38; project-tuned via .claude/keel-caps): merge/retire a rule or promote it to a hook instead of appending."
  fi
fi

# Copied memory roots INSIDE the repo (git worktrees of THIS repo · scratch copies). Claude Code loads a
# subdirectory's CLAUDE.md + its @imports + its .claude/rules the moment a session touches a file there —
# an OLD copy of the whole memory, every time. Measured on a field team: ~50k tokens per touch, ~350 loads
# over 322 compactions (reports/2026-12-02-nested-memory-probe.md).
# NO claudeMdExcludes fixes a WORKTREE copy (probed, both ways): in settings.json it is checked out into the
# worktree; in settings.local.json it is STILL read by a session started inside the worktree (Claude Code
# resolves local settings to the canonical repo root) — either way that session loses its own memory. The
# only safe fix is structural: worktrees OUTSIDE the repo. Scratch copies are stale leftovers: tidy them, or
# exclude scratch/ locally when no session ever starts in there. Submodules / nested clones of OTHER repos
# outside scratch/, and deliberate per-area <area>/CLAUDE.md files, are not copies and stay silent. Detection only.
copies_msg=$(python3 - "$DIR" <<'COPYPY' 2>/dev/null || true
import json, os, re, sys
root = os.path.realpath(sys.argv[1])
PRUNE = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build"}


def glob_re(p):
    """Claude Code matches claudeMdExcludes with picomatch: `*` stays inside one path segment, `**` crosses."""
    out, i = "", 0
    while i < len(p):
        seg_start = i == 0 or p[i - 1] == "/"
        if p.startswith("**/", i) and seg_start:
            out, i = out + "(?:.*/)?", i + 3
        elif p.startswith("**", i) and seg_start and i + 2 == len(p):
            out, i = out + ".*", i + 2
        elif p.startswith("**", i):
            out, i = out + "[^/]*", i + 2
        elif p[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif p[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(p[i]), i + 1
    return re.compile(out + r"\Z")


pats = []
for name in ("settings.local.json", "settings.json"):
    try:
        v = json.load(open(os.path.join(root, ".claude", name))).get("claudeMdExcludes")
        pats += [glob_re(x) for x in (v if isinstance(v, list) else []) if isinstance(x, str)]
    except (OSError, ValueError, AttributeError):
        pass


try:
    import subprocess
    r = subprocess.run(["git", "-C", root, "rev-parse", "--git-common-dir"], capture_output=True,
                       text=True, timeout=5)
    common = r.stdout.strip() if r.returncode == 0 else ""
    common = os.path.realpath(os.path.join(root, common)) if common else os.path.join(root, ".git")
except (OSError, subprocess.SubprocessError):
    common = os.path.join(root, ".git")
REGISTRY = os.path.join(common, "worktrees") + os.sep


def own_worktree(d):
    """True when d is a `git worktree` of THIS repo: a .git FILE pointing into the common dir's worktrees/."""
    try:
        line = open(os.path.join(d, ".git"), encoding="utf-8").readline()
    except OSError:
        return False
    m = re.match(r"gitdir:\s*(.+)", line.strip())
    if not m:
        return False
    target = os.path.realpath(os.path.join(d, m.group(1)))
    return target.startswith(REGISTRY)


worktrees, scratch = [], []
for d, dirs, files in os.walk(root):
    rel = os.path.relpath(d, root)
    depth = 0 if rel == "." else rel.count(os.sep) + 1
    has_git = ".git" in files or ".git" in dirs
    dirs[:] = sorted(x for x in dirs if x not in PRUNE) if depth < 6 else []
    if rel == ".":
        continue
    if has_git:
        dirs[:] = []  # a worktree / submodule / nested clone: judge its root, never walk the checkout
        if "CLAUDE.md" in files and own_worktree(d):
            worktrees.append(rel)
            continue
        if not ("CLAUDE.md" in files and rel.split(os.sep)[0] == "scratch"):
            continue  # outside scratch/, a submodule / clone is another project's own memory
        # under scratch/ a clone is a throwaway copy like any other — fall through to the scratch test
    if "CLAUDE.md" in files and rel.split(os.sep)[0] == "scratch":
        dirs[:] = []
        if not any(p.match(os.path.join(d, "CLAUDE.md")) for p in pats):
            scratch.append(rel)


def weight(rel):
    d = os.path.join(root, rel)
    try:
        size = os.path.getsize(os.path.join(d, "CLAUDE.md"))
        for line in open(os.path.join(d, "CLAUDE.md"), encoding="utf-8", errors="replace"):
            m = re.match(r"^@(\S+)\s*$", line)
            if m and os.path.isfile(os.path.join(d, m.group(1))):
                size += os.path.getsize(os.path.join(d, m.group(1)))
        return size
    except OSError:
        return 0


def names(xs):
    return ", ".join(xs[:4]) + (f" +{len(xs) - 4} more" if len(xs) > 4 else "")


if worktrees:
    big = max(weight(r) for r in worktrees)
    print(f"[keel] {len(worktrees)} git worktree(s) INSIDE the repo ({names(worktrees)}) — a session that touches a "
          f"file there loads that worktree's CLAUDE.md + @imports (up to {big // 1024} KB ≈ {big // 4000}k tokens, an "
          f"OLD copy of the memory) on top of the real one. Fix: create worktrees OUTSIDE the repo "
          f"(git worktree add ../<repo>-wt/<id>); move an idle one with git worktree move, drop a finished one with "
          f"git worktree remove. Must they stay inside? .claude/git-hooks/strip-worktree-memory.sh drops the copy "
          f"at git level (only if no session ever STARTS inside a worktree). NOT claudeMdExcludes — any exclude "
          f"blinds sessions started inside the worktree (docs/steering.md \"Copied memory roots\").")
if scratch:
    big = max(weight(r) for r in scratch)
    wt_in_scratch = any(r.split(os.sep)[0] == "scratch" for r in worktrees)
    alt = ("" if wt_in_scratch else
           f", or — if no session ever starts inside scratch/ — .claude/settings.local.json \"claudeMdExcludes\": "
           f"{json.dumps([os.path.join(root, 'scratch', '**')])} (absolute path; relative globs never match)")
    print(f"[keel] {len(scratch)} scratch cop(ies) of the memory ({names(scratch)}; up to {big // 1024} KB with "
          f"@imports) load whenever a session touches a file there. Fix: /keel-tidy them (archive or delete){alt}.")
COPYPY
)
[ -n "$copies_msg" ] && echo "$copies_msg"
# Copies and temp folders of this project OUTSIDE its tree: one line above COPIES / COPY_GB. Reads only,
# about 2 s, cut off at 4 s (field: 712 GB of forgotten copies under /tmp, found by another project's agent).
CLAUDE_PROJECT_DIR="$DIR" python3 "$(dirname "$0")/../temp-copy.py" --hook "$bl_sid" 2>/dev/null

# Block-count check: >3 SESSION blocks in HANDOVER.md → rotation due.
# Count only dated block headings (### YYYY-MM-DD ...) — other ### headings (e.g. the area-handover
# index) and the unfilled <YYYY-MM-DD> placeholder must not inflate the count.
if [ -f "$DIR/$hand" ]; then
  blocks=$(grep -cE '^### [0-9]{4}-[0-9]{2}-[0-9]{2}' "$DIR/$hand" 2>/dev/null || true)
  blocks=${blocks:-0}
  if [ "$blocks" -gt "$cap_B" ]; then
    echo "[keel] ${hand} has ${blocks} session blocks (max ${cap_B}) — run /keel-distill to rotate the oldest to docs/handover-archive${hand#HANDOVER}."
  fi
fi

# Handover-staleness check (rules.md §1.4): commits kept landing but HANDOVER.md didn't move — the top
# block may no longer describe reality (ritual decay, caught early). Threshold: 10 commits (~2 sessions
# at normal commit cadence); tune freely. Skips quietly when HANDOVER.md has no commit history yet.
if git -C "$DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  last=$(git -C "$DIR" log -1 --format=%H -- HANDOVER.md 2>/dev/null)
  if [ -n "$last" ] || [ "$hand" != "HANDOVER.md" ]; then
    if [ "$hand" = "HANDOVER.md" ]; then
      behind=$(git -C "$DIR" rev-list --count "${last}..HEAD" 2>/dev/null || true)
    else   # ignored by git: count the commits made since it was last written
      hm=$(stat -Lc %Y "$DIR/$hand" 2>/dev/null || stat -L -f %m "$DIR/$hand" 2>/dev/null || echo "")
      behind=$([ -n "$hm" ] && git -C "$DIR" rev-list --count --since="@$hm" HEAD 2>/dev/null || echo 0)
    fi
    behind=${behind:-0}
    if [ "$behind" -gt 10 ]; then
      echo "[keel] ${hand} last changed ${behind} commits ago — its top block may be stale; run /keel-handover (or verify it still matches reality) before relying on it."
    fi
  fi
fi

# Audit-due nudge (/keel-audit): deterministic detection ONLY — the hook never spawns the auditor itself.
# Marker: .claude/last-audit (the audited HEAD sha, written by /keel-audit; committed, so the whole team
# shares one clock). Threshold: AUDIT_COMMITS in .claude/keel-caps (default 25, ~5 sessions). No marker = count from the
# beginning of history — right for brownfield adopts, quiet on young repos.
# ⚠ Read the FIRST TOKEN of the FIRST LINE, and nothing else. The original scraped hex characters out
# of the WHOLE file (`tr -cd '0-9a-fA-F'`), so any prose after the sha donated its a-f letters: a
# marker written short was silently topped up from the comment below it into a sha that exists
# nowhere (field case 2026-09-02 — the hook then reported 1190 commits, i.e. all of history). A
# downstream project had to defend itself with a warning comment in the marker file; the parser is
# the thing that should be strict, not the file.
# And an INVALID marker no longer looks like a missing one: counting from the root is the honest
# answer for a repo that was never audited, but for a corrupt marker it hides the corruption behind a
# number that merely looks alarming — the two need different sentences.
if git -C "$DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  base=""; marker=0
  if [ -f "$DIR/.claude/last-audit" ]; then
    marker=1
    base="$(head -n 1 "$DIR/.claude/last-audit" 2>/dev/null | awk '{print $1}' | tr -cd '0-9a-fA-F')"
    case "${#base}" in 7|8|9|1[0-9]|2[0-9]|3[0-9]|40) ;; *) base="" ;; esac
  fi
  if [ -n "$base" ] && git -C "$DIR" cat-file -e "${base}^{commit}" 2>/dev/null; then
    n=$(git -C "$DIR" rev-list --count "${base}..HEAD" 2>/dev/null || true)
  else
    [ "$marker" -eq 1 ] && echo "[keel] .claude/last-audit does not start with a commit sha this repo knows — the audit clock is UNREADABLE, not merely old. Its first line must be the audited sha and nothing else (put any note on later lines); re-run /keel-audit or write the correct sha."
    n=$(git -C "$DIR" rev-list --count HEAD 2>/dev/null || true)
  fi
  n=${n:-0}
  if [ "$n" -gt "$cap_AU" ]; then
    echo "[keel] ${n} commits since the last rules audit (threshold ${cap_AU}, AUDIT_COMMITS in .claude/keel-caps) — run /keel-audit at the next natural boundary (it skips itself on a phase-0 project)."
  fi
fi

# PLAN drift check (warn-only): PLAN.md's phase table is the source of truth; the mermaid block between
# the KEEL_PLAN_DIAGRAM markers is REGENERATED from it, and TASKS '## Now' carries the wip work.
# Deterministic detection only — regenerating is /keel-plan | /keel-handover's job. Skips the untouched template.
if [ -f "$DIR/PLAN.md" ] && ! grep -q 'REPLACE this example at bootstrap' "$DIR/PLAN.md"; then
  tbl=$(awk -F'|' '$2 ~ /^ *[a-z][a-z0-9_]* *$/ && $4 ~ /^ *(todo|wip|done) *$/ {gsub(/ /,"",$2); gsub(/ /,"",$4); print $2":"$4}' "$DIR/PLAN.md" 2>/dev/null | sort)
  dgm=$(sed -n '/KEEL_PLAN_DIAGRAM_BEGIN/,/KEEL_PLAN_DIAGRAM_END/p' "$DIR/PLAN.md" 2>/dev/null \
        | grep -oE '^ *[a-z][a-z0-9_]*\["[^"]*"\]:::(todo|wip|done)' \
        | sed -E 's/^ *([a-z][a-z0-9_]*)\["[^"]*"\]:::/\1:/' | sort)
  if [ -n "$tbl" ] && [ "$tbl" != "$dgm" ]; then
    echo "[keel] PLAN.md drift: the phase table and the diagram block disagree — regenerate the diagram from the table (/keel-plan step 2)."
  fi
  if printf '%s\n' "$tbl" | grep -q ':wip$' && [ -f "$DIR/TASKS.md" ]; then
    nowopen=$(sed -n '/^## Now/,/^## Next/p' "$DIR/TASKS.md" 2>/dev/null | grep -c '^- \[ \]')
    if [ "${nowopen:-0}" -eq 0 ]; then
      echo "[keel] PLAN.md has a wip phase but TASKS.md '## Now' is empty — refill Now from the wip gate (or flip the phase)."
    fi
  fi
  # Dependency-consistency check: a `done` phase whose `after` names a non-done phase is a contradiction —
  # the DAG says it cannot have finished before its dependency. Usually the edge is too loose or the gate
  # needs rescoping (the "p6 done but p3 still wip" confusion). Warn only; fixing is /keel-plan's job.
  # Header-aware: find the `status` and `after` column indices from the table header, so an inserted
  # `owner` column (or any reordering) doesn't shift the parse (old tables have no owner col; both work).
  bad=$(awk -F'|' '
    /\| *id *\|/ && /status/ && /after/ {
      for (i=1;i<=NF;i++){c=$i; gsub(/^ +| +$/,"",c); if(c=="status")si=i; if(c=="after")ai=i} next }
    si && ai && $2 ~ /^ *[a-z][a-z0-9_]* *$/ {
      st=$si; gsub(/ /,"",st); if(st!="todo"&&st!="wip"&&st!="done") next
      id=$2; a=$ai; gsub(/ /,"",id); gsub(/ /,"",a); status[id]=st; after[id]=a }
    END { for (id in status) if (status[id]=="done") {
      n=split(after[id],d,","); for (i=1;i<=n;i++)
        if (d[i]!="" && d[i]!="-" && status[d[i]]!="" && status[d[i]]!="done")
          printf "%s<-%s(%s) ", id, d[i], status[d[i]] } }' "$DIR/PLAN.md" 2>/dev/null)
  if [ -n "$bad" ]; then
    echo "[keel] PLAN.md dependency contradiction — done phase(s) depend on non-done: ${bad}— tighten the 'after' edge or rescope the gate (/keel-plan)."
  fi
  # User-manual placeholder check (rules.md §1.3): phases keep shipping but the manual is still the
  # untouched template — the phase-review Docs item FAILs on this; warn early, at session start.
  if [ -f "$DIR/docs/user_manual.md" ] && grep -qE '<PROJECT NAME>|\(TEMPLATE\)' "$DIR/docs/user_manual.md"; then
    done_n=$(awk -F'|' '$2 ~ /^ *[a-z][a-z0-9_]* *$/ && $4 ~ /^ *done *$/' "$DIR/PLAN.md" 2>/dev/null | wc -l)
    if [ "${done_n:-0}" -ge 2 ]; then
      echo "[keel] docs/user_manual.md is still the untouched template while ${done_n} phases are done — fill it (or state why nothing is user-facing yet); the phase-review Docs item fails on this."
    fi
  fi
fi

# Doc-drift check (rules.md §1.6): source commits kept landing but docs/architecture.md didn't move —
# module rows and the component overview rot silently (the PLAN table→diagram problem, minus the hook).
# Deterministic detection only — updating the map is a ritual/task job. Skips the untouched template.
if git -C "$DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1 \
   && [ -f "$DIR/docs/architecture.md" ] && ! grep -q '(TEMPLATE)' "$DIR/docs/architecture.md"; then
  la=$(git -C "$DIR" log -1 --format=%H -- docs/architecture.md 2>/dev/null)
  if [ -n "$la" ]; then
    drift=$(git -C "$DIR" rev-list --count "${la}..HEAD" -- . ':(exclude)docs' ':(exclude).claude' \
            ':(exclude)reports' ':(exclude)scratch' ':(exclude)research' \
            ':(exclude).github' ':(exclude)*.md' 2>/dev/null || true)
    if [ "${drift:-0}" -gt 10 ]; then
      echo "[keel] docs/architecture.md hasn't moved for ${drift} source commits — record the structural changes: module rows AND the component overview (the table is the source of truth; rules.md §1.6)."
    fi
  fi
fi

# Role line (multi-user, .claude/project-owner): tell a DEVELOPER session whose project it acts in —
# governance surfaces are owner-only (enforced by the owner-guard PreToolUse hook, docs/steering.md).
if [ -f "$DIR/.claude/project-owner" ]; then
  own="$(head -n1 "$DIR/.claude/project-owner" 2>/dev/null | tr -d '\r' | sed 's/^ *//;s/ *$//')"
  me_o="$(git -C "$DIR" config user.name 2>/dev/null)"
  if [ -n "$own" ] && [ -n "$me_o" ] && [ "$own" != "$me_o" ]; then
    echo "[keel] Multi-user project — you are DEVELOPER '@${me_o}' (owner: @${own}). Governance (PLAN/rules/CLAUDE/architecture/ADR/.claude) is owner-only — owner-guard blocks those edits; work your @-assigned TASKS items — START each with the spec briefing (task-SPECIFIC, self-explanatory questions; READ the spec's Comprehension log first — an answered question is never re-asked; rules.md §10.41) — and PROPOSE the rest to the owner."
  elif [ -n "$own" ] && [ -z "$me_o" ]; then
    echo "[keel] .claude/project-owner exists but git user.name is UNSET — owner-guard cannot attribute you (it fails open). Set: git config user.name '<you>'."
  fi
fi

# Team rules loaded? A team = a declared owner or agent charters. CLAUDE.md is project-owned, so an
# update cannot add the import for the project; this line is what keeps a team from silently running
# without §10.40-42. It cannot print the rules itself: hook output over 10,000 characters is cut to a
# preview, and that file is larger. Fires at startup, resume and after every compaction until fixed.
if [ -f "$DIR/.claude/project-owner" ] || ls "$DIR"/.claude/agents/team-*.md >/dev/null 2>&1; then
  if [ "$team_import" = 0 ] && [ -f "$DIR/rules-team.md" ]; then
    echo "[keel] TEAM project, but CLAUDE.md does not import the team rules. READ rules-team.md now (§10.40-42 bind this session). Permanent fix, owner/orchestrator: add the line '@rules-team.md' under '@rules.md' in CLAUDE.md."
  elif [ "$team_import" = 0 ] && grep -q 'rules-team\.md' "$DIR/rules.md" 2>/dev/null; then
    # rules.md is already the short version that points at the file, but the file never arrived. (A project
    # whose rules.md still holds 40-42 in full does not mention it and hears nothing.)
    echo "[keel] TEAM project, but rules-team.md is MISSING and CLAUDE.md does not import it — the team rules (§10.40-42) are not loaded, rules.md holds only their short form. Bring the file with /keel-update, then add '@rules-team.md' under '@rules.md' in CLAUDE.md."
  elif [ "$team_import" = 1 ] && [ ! -f "$DIR/rules-team.md" ]; then
    echo "[keel] CLAUDE.md imports rules-team.md but the file is MISSING — the team rules (§10.40-42) are not loaded. Restore it (/keel-update brings it)."
  fi
fi

# Agent-team identity (rules §10.42, /keel-agent-team-*): when team charters exist, resolve THIS
# session's adopted agent from .claude/agent-team-sessions (session_id → agent, written once per
# chat by /keel-agent-team-start) and re-inject it — identity survives compaction/--resume from
# DISK, never re-asked. The printed Session-id is what lets the start skill write the mapping.
if ls "$DIR"/.claude/agents/team-*.md >/dev/null 2>&1; then
  sid="$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
  ag=""
  if [ -n "$sid" ] && [ -f "$DIR/.claude/agent-team-sessions" ]; then
    ag="$(grep -m1 "^${sid} " "$DIR/.claude/agent-team-sessions" 2>/dev/null | awk '{print $2}')"
  fi
  if [ -n "$ag" ] && [ -f "$DIR/.claude/agents/team-${ag}.md" ]; then
    # LIVENESS HEARTBEAT (field case 2026-08-19): the mapping's date was write-once ("adopted on"),
    # so a returning orchestrator had no way to tell a quiet-but-alive lane from a dead one and
    # over-read "name unreachable" (client-side, resets on e.g. a VS Code restart) as "session
    # gone". Touching this session's date to TODAY on every resolve turns it into a last-seen
    # stamp `/keel-continue`'s ASSIGN step can check before declaring a lane free.
    today="$(date '+%F')"
    tmp="$DIR/.claude/agent-team-sessions.tmp.$$"
    awk -v sid="$sid" -v ag="$ag" -v d="$today" \
      '{ if ($1 == sid) print sid, ag, d; else print }' \
      "$DIR/.claude/agent-team-sessions" > "$tmp" 2>/dev/null \
      && mv "$tmp" "$DIR/.claude/agent-team-sessions" 2>/dev/null || rm -f "$tmp" 2>/dev/null
    if grep -q '^Role: orchestrator' "$DIR/.claude/agents/team-${ag}.md" 2>/dev/null; then
      echo "[keel] Agent identity (from disk): this session is @${ag} — the ORCHESTRATOR (charter: .claude/agents/team-${ag}.md). Duties: rituals · lane/@tag assignment · review ROUTING with the mechanical half DELEGATED (rules §10.41) · memory curation (read git diff for fresh worker writes first, §10.42) — and NO work items of your own. Session-id: ${sid}"
      # Sync nudge (§10.42 write-surface split): worker boards updated after TASKS.md last moved =
      # unsynced progress/findings — read them BEFORE any curation, or the curation clobbers/misses.
      nb=$(find "$DIR"/reports/team/*/board.md -newer "$DIR/TASKS.md" 2>/dev/null | wc -l)
      if [ "${nb:-0}" -gt 0 ]; then
        echo "[keel] ${nb} worker board(s) changed since TASKS.md last moved — read reports/team/*/board.md and SYNC first (statuses/Review moves → TASKS · findings → LESSONS with @attribution · index lines), then curate."
      fi
    else
      echo "[keel] Agent identity (from disk): this session is @${ag} (charter: .claude/agents/team-${ag}.md · lane: TASKS '### ${ag}' · author folder: reports/team/${ag}/). Re-adopt silently. FORBIDDEN: write-rituals, commit/push, anyone else's lines (rules §10.42). Session-id: ${sid}"
    fi
  elif [ -n "$sid" ]; then
    roster="$(ls "$DIR"/.claude/agents/team-*.md 2>/dev/null | sed 's/.*team-//;s/\.md$//' | tr '\n' ' ')"
    echo "[keel] Agent team exists (roster: ${roster}) but THIS session has adopted no identity — run /keel-agent-team-start @<name> once; it records session-id ${sid} into .claude/agent-team-sessions so the identity survives compaction."
  fi
fi

# Ownership check (multi-user, rules: TASKS ## Now @owner tag): warn when open ## Now items are ALL
# owned by others — so the AI doesn't do work assigned to someone else (the parallel-work collision the
# tag exists to prevent). Silent when no @owner tags exist (single-user projects pay nothing). The tag
# value is the owner's `git config user.name`; a spaced user.name won't match a single-token tag.
if git -C "$DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1 && [ -f "$DIR/TASKS.md" ]; then
  me=$(git -C "$DIR" config user.name 2>/dev/null)
  owners=$(section "$DIR/TASKS.md" 'Now' | grep '^- \[ \]' \
           | grep -oE '@[A-Za-z0-9_.-]+' | sed 's/^@//' | sort -u)
  if [ -n "$owners" ] && [ -n "$me" ] && ! printf '%s\n' "$owners" | grep -qixF "$me"; then
    echo "[keel] TASKS.md '## Now' is owned by others ($(printf '@%s ' $owners)) but you are '${me}' — don't do another owner's assigned work; take an unassigned/your-own item or hand back (TASKS ownership tag). If one of those tags IS you under another spelling, your git identity is MIS-WIRED and every ownership mechanism sees a stranger — fix: repo-local git config user.name '<your-@tag>' (identity invariant, docs/steering.md 'Multi-user')."
  fi
  # Owner review queue: on owner-run projects, developer-completed items wait in '## Review' for the
  # OWNER to verify (accept = delete → owner HANDOVER (a); reject = back to ## Now). Owner-session only.
  if [ -f "$DIR/.claude/project-owner" ] && [ -n "$me" ]; then
    own_r="$(head -n1 "$DIR/.claude/project-owner" 2>/dev/null | tr -d '\r' | sed 's/^ *//;s/ *$//')"
    if [ "$me" = "$own_r" ]; then
      rq=$(section "$DIR/TASKS.md" 'Review' | grep -c '^- \[')
      if [ "${rq:-0}" -gt 0 ]; then
        echo "[keel] ${rq} completed developer item(s) await YOUR review in TASKS.md '## Review' — verify each done-when (run/observe it; verifier agent when in doubt, rules.md §4.11) AND, where the work carries verification claims, the author's own understanding (§10.41 comprehension probe: can they explain it? no → reject 'comprehension gap'), then accept (delete → your HANDOVER (a) as 'reviewed') or reject (back to ## Now with one reason line)."
        rv=$(section "$DIR/TASKS.md" 'Review' | grep -c 'owner part:')
        if [ "${rv:-0}" -gt 0 ]; then
          echo "[keel] ${rv} of them already read 'verified — owner part: …' (mechanical review done) — only the named human step remains; doing those first unblocks deliveries fastest."
        fi
      fi
    fi
  fi
fi

# Evidence-link check: every '## Review' delivery must link its proof ("— evidence: <path>") — an
# evidence-less claim can't be verified (rules.md §10.41; keel-handover Review flow). Deterministic
# only: presence of the token, not its quality — quality is the owner's probe.
if [ -f "$DIR/TASKS.md" ]; then
  noev=$(section "$DIR/TASKS.md" 'Review' | grep -E '^- \[' | grep -cv 'evidence:')
  if [ "${noev:-0}" -gt 0 ]; then
    echo "[keel] ${noev} '## Review' item(s) carry NO 'evidence:' link — an unverifiable delivery; add the proof (reports/team/ solution note / test report) to the item line before the owner reviews."
  fi
fi

# A closed report moves into its author's done/ and older citations stay as written (rules §10.40).
cited() { [ -f "$DIR/$1" ] || [ -f "$DIR/$(dirname "$1")/done/$(basename "$1")" ]; }

# LESSONS router-index integrity (rules §9.33): '## Index' lines point at graduated lesson files —
# a dead target hides lessons that still exist (index rot is the default failure of index systems).
# Placeholder lines with <angle-bracket> blanks don't match the path regex, so templates stay quiet.
if [ -f "$DIR/LESSONS.md" ]; then
  lidx=$(section "$DIR/LESSONS.md" 'Index' | grep -E '^- ' \
         | grep -oE '(\.claude|docs|reports)/[A-Za-z0-9_./@-]+\.(md|yaml|yml)' | sort -u)
  lmiss=""
  for p in $lidx; do cited "$p" || lmiss="$lmiss $p"; done
  if [ -n "$lmiss" ]; then
    echo "[keel] LESSONS '## Index' points at MISSING file(s):${lmiss} — a dead router line hides graduated lessons; fix the line or restore the file (/keel-distill lints both directions)."
  fi
fi

# Evidence-FILE existence check (rules §10.40 file-first): a '## Review' line may cite a path that
# doesn't exist on disk — a chat-only "delivery". Repo paths are space-free by convention, so plain
# word-splitting over the extracted list is safe.
if [ -f "$DIR/TASKS.md" ]; then
  evp=$(section "$DIR/TASKS.md" 'Review' | grep -E '^- \[' \
        | grep -oE 'reports/[A-Za-z0-9_./@-]+\.md' | sort -u)
  evmiss=""
  for p in $evp; do cited "$p" || evmiss="$evmiss $p"; done
  if [ -n "$evmiss" ]; then
    echo "[keel] evidence file(s) cited in '## Review' but MISSING on disk:${evmiss} — a chat summary is not a delivery (rules §10.40): write the solution note into the author's reports/team/ folder (+ its 'delivered' index line) before review."
  fi
fi

# Review-DECAY check (rules §10.41): the chain is wip -> delivered -> verified -> closed, and the
# step that needs a HUMAN is where it stalls — measured on a live 5-agent project 2026-09-03: of 106
# delivery rows, 49% closed but 40% still sat at `delivered` and only 6% had ever reached `verified`.
# Nothing in the kit measured that: the queue-size line above says HOW MANY wait, never HOW LONG, so
# a backlog that is three items deep and three weeks old reads exactly like a fresh one. AGE is the
# signal a lone reviewer needs, because their constraint is time, not count.
# The delivery's age = the FIRST commit of its evidence file (when the note landed), not its last —
# a later touch must not reset the clock. Uncommitted evidence has no age yet and is skipped.
# Threshold: REVIEW_DAYS in .claude/keel-caps (default 3). Fail-open, and silent when nothing is old.
if [ -f "$DIR/TASKS.md" ] && [ -d "$DIR/.git" ]; then
  now=$(date +%s); stale=""; oldest=0
  for p in $(section "$DIR/TASKS.md" 'Review' | grep -E '^- \[' \
             | grep -oE 'reports/[A-Za-z0-9_./@-]+\.md' | sort -u); do
    [ -f "$DIR/$p" ] || continue
    born=$(git -C "$DIR" log --diff-filter=A --format=%at -1 -- "$p" 2>/dev/null | tail -1)
    [ -n "$born" ] || continue
    age=$(( (now - born) / 86400 ))
    if [ "$age" -ge "$cap_RD" ]; then
      stale="$stale $(basename "$p")(${age}d)"
      [ "$age" -gt "$oldest" ] && oldest=$age
    fi
  done
  if [ -n "$stale" ]; then
    echo "[keel] delivery(ies) waiting ${cap_RD}+ days in '## Review', oldest ${oldest}d:${stale} — the chain stalls at the HUMAN step: delegate re-runnable done-whens to the verifier subagent, keep only the owner sentence (§10.41; REVIEW_DAYS in .claude/keel-caps)."
  fi
fi

# Retirement-candidate signal (rules §9.33). LESSONS has an INFLOW valve (entry-budget.py holds
# lines per entry) and, on paper, two OUTFLOWS — promote what is still true, retire what proved
# wrong — and NEITHER has a signal: nothing says which entry is a candidate, so neither happens.
# Measured 2026-09-03 on a live project: /keel-distill ran three times in four days and the entry
# count still rose 123 -> 129; the per-entry budget had done its job (10.6 -> 7.8 lines/entry) while
# the count climbed 60 -> 129 in 15 days and the Index grew by 3. Not one entry was older than the
# project itself — nothing had ever been retired. A file whose only exit has no trigger sits at its
# cap forever, and raising the cap cannot fix that (it was frozen there for that reason).
# This line does not JUDGE staleness (a gate that guesses trains people to walk past it); it names
# the oldest unpromoted entries so the next /keel-distill has something to ask about. Fires only
# above 70% of the cap — outflow matters exactly then, and a line paid every session must earn it.
if [ -f "$DIR/LESSONS.md" ]; then
  llines=$(wc -l < "$DIR/LESSONS.md")
  if [ "$llines" -ge $(( cap_L * 7 / 10 )) ]; then
    lentries=$(grep -cE '^- 20[0-9]{2}-[0-9]{2}-[0-9]{2}' "$DIR/LESSONS.md")
    since=""
    ldist=$(grep -E ' (skill|command) keel-distill' "$DIR/.claude/ritual-log" 2>/dev/null | tail -1 | cut -d' ' -f1)
    if [ -n "$ldist" ]; then
      newer=$(grep -oE '^- 20[0-9]{2}-[0-9]{2}-[0-9]{2}' "$DIR/LESSONS.md" | cut -c3- | awk -v d="$ldist" '$1 > d' | wc -l)
      since=" (+${newer} dated after the last /keel-distill, ${ldist})"
    fi
    oldest=$(grep -E '^- 20[0-9]{2}-[0-9]{2}-[0-9]{2}' "$DIR/LESSONS.md" | sort | head -3 | cut -c3-72 | paste -sd '|' | sed 's/|/ · /g')
    if [ "${lentries:-0}" -gt 0 ]; then
      echo "[keel] LESSONS.md ${llines}/${cap_L} lines, ${lentries} entries${since} — the entry budget holds LINES but nothing LEAVES; oldest unpromoted: ${oldest}. Triage at the next /keel-distill: still true → promote · proven wrong → retire to docs/lessons-retired.md · resolved → delete (rules §9.33)."
    fi
  fi
fi

# ADR orphan check (same disease, decision layer): an Accepted ADR that NO permanent record outside
# docs/adr/ cites — not CLAUDE.md "Key decisions", not a rule, not a report, not LESSONS — is either
# foundational and unlinked, or overtaken and never marked Superseded. /keel-distill PROPOSES the
# status flip and the owner makes it (docs/steering.md); this only names the candidates. The ADR is
# matched by its filename OR its `ADR-<nnnn>` number, the two forms records actually use. The
# handover archive is excluded: it is frozen verbatim and cites everything that ever existed.
if [ -d "$DIR/docs/adr" ]; then
  orph=""; accepted=(); gargs=()
  for f in "$DIR"/docs/adr/[0-9][0-9][0-9][0-9]-*.md; do
    [ -f "$f" ] || continue
    b=$(basename "$f"); num=${b%%-*}
    case "$num" in 0000) continue ;; esac
    grep -qiE '^\*\*Status:?\*\*:? *Accepted' "$f" 2>/dev/null || continue
    accepted+=("$b"); gargs+=(-e "$b" -e "ADR-${num}")
  done
  # ONE pass over the tree for every ADR (was one full `grep -r` per ADR: 18 ADRs × a big tree measured
  # several seconds of SessionStart on a field team). Fixed strings; `-o` keeps file:match pairs so the
  # same exclusions apply per citing file. -a: a NUL byte made grep -o print "Binary file" and drop the match.
  if [ "${#accepted[@]}" -gt 0 ]; then
    cited=$(grep -raoF --include='*.md' --exclude-dir=.git --exclude-dir=node_modules "${gargs[@]}" "$DIR" 2>/dev/null \
      | grep -v "/docs/adr/" | grep -v "handover-archive.md" | grep -v "lessons-retired.md" \
      | sed 's/^.*\.md://' | sort -u)
    for b in "${accepted[@]}"; do
      num=${b%%-*}
      printf '%s\n' "$cited" | grep -qxF -e "$b" -e "ADR-${num}" || orph="$orph ADR-${num}"
    done
  fi
  if [ -n "$orph" ]; then
    echo "[keel] Accepted ADR(s) cited by NOTHING outside docs/adr/:${orph} — unlinked foundation (add a pointer) or overtaken and never marked Superseded (owner flips; /keel-distill proposes, §9.33)."
  fi
fi

# Memory-file HEADER hygiene (rules §9.33): a header states how the file WORKS — it is doctrine,
# written once and frozen. State in a header (a date, a measurement, a pending decision, a cap NUMBER
# copied out of .claude/keel-caps) never gets triaged: nobody reads a header as a todo, so it becomes
# a permanent complaint, and a copied cap drifts from the file that actually sets it. Only the
# blockquote (^>) doctrine block is examined, so HANDOVER's `_Last updated:` stamp is untouched, and
# path-like tokens are stripped first so citing reports/2026-08-17-x.md is not a date.
for hf in TASKS.md LESSONS.md HANDOVER.md PLAN.md; do
  [ -f "$DIR/$hf" ] || continue
  hdr=$(sed -n "1,/^## /p" "$DIR/$hf" 2>/dev/null | grep -E '^>' | sed -E 's#[^[:space:]]*/[^[:space:]]*##g')
  [ -n "$hdr" ] || continue
  hdate=$(printf '%s\n' "$hdr" | grep -cE '[0-9]{4}-[0-9]{2}-[0-9]{2}')
  hcap=$(printf '%s\n' "$hdr" | grep -ciE 'cap[^0-9]{0,40}[0-9]{2,}')
  if [ "${hdate:-0}" -gt 0 ] || [ "${hcap:-0}" -gt 0 ]; then
    why=""
    [ "${hdate:-0}" -gt 0 ] && why="${why} ${hdate} dated line(s)"
    [ "${hcap:-0}" -gt 0 ] && why="${why} ${hcap} hard-coded cap number(s)"
    echo "[keel] ${hf} header carries STATE, not doctrine —${why}. A header says how the file works and is frozen; move a measurement/debt to '## Discovered' (then a '## Next' item with a done-when), a pending decision to the board, and write 'cap: .claude/keel-caps' instead of copying the number (a copy drifts from the file that sets it). Detail belongs in docs/memory-files.md — rules §9.33."
  fi
done

# Task-id integrity (rules §9.32): ids are per-lane, stable and unique — they name the item, its
# reports (reports/team/<author>/<id>_*.md), its scratch/<id>/ probes and every citation, so a
# DUPLICATE silently merges two work streams' evidence and a CASE split (r1 vs R1) makes every count
# wrong. Presence-only: this flags collisions, never invents or renames an id (that is the
# orchestrator's call, and a renamed id dangles permanent artifacts, §10.40).
if [ -f "$DIR/TASKS.md" ]; then
  ids=$(grep -E '^- \[.\]' "$DIR/TASKS.md" 2>/dev/null \
        | sed -nE 's/^- \[.\][[:space:]]*([A-Za-z]{1,6}[0-9]{1,4})([^A-Za-z0-9].*)?$/\1/p')
  if [ -n "$ids" ]; then
    dup=$(printf '%s\n' "$ids" | sort | uniq -d | tr '\n' ' ')
    [ -n "$dup" ] && echo "[keel] TASKS.md has DUPLICATE task id(s): ${dup}— an id names its reports, its scratch/<id>/ probes and every citation, so two items sharing one merges their evidence trail. Give the newer item the next free number in its lane; never renumber the older one (rules §9.32)."
    casedup=$(printf '%s\n' "$ids" | tr 'A-Z' 'a-z' | sort -u | while read -r low; do
      n=$(printf '%s\n' "$ids" | grep -icx "$low"); v=$(printf '%s\n' "$ids" | grep -ix "$low" | sort -u | wc -l)
      [ "${v:-1}" -gt 1 ] && printf '%s ' "$(printf '%s\n' "$ids" | grep -ix "$low" | sort -u | paste -sd/ -)"
    done)
    [ -n "$casedup" ] && echo "[keel] TASKS.md task id(s) differ only by CASE: ${casedup}— pick one casing for the whole series; a series split across two cases makes every case-sensitive count and grep wrong (field case: r1 alongside R28)."
  fi
fi

# Discovered-inbox age check: '## Discovered*' sections are an INBOX — lines converge OUT at
# handover/distill (keel-handover step 5, distill §3). Week-old dated lines mean it isn't draining:
# they belong in ## Next / docs / LESSONS / an ADR — or deleted if resolved. Presence-only, no judgment.
if [ -f "$DIR/TASKS.md" ]; then
  cutoff=$(date -d '7 days ago' +%F 2>/dev/null || true)
  if [ -n "$cutoff" ]; then
    stale_d=$(awk -v c="$cutoff" '
      /^## Discovered/ {f=1; next}
      /^## / {f=0}
      f && /^- 20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]/ {d=substr($0,3,10); if (d < c) n++}
      END {print n+0}' "$DIR/TASKS.md" 2>/dev/null)
    if [ "${stale_d:-0}" -gt 0 ]; then
      echo "[keel] ${stale_d} '## Discovered' line(s) are older than 7 days — the inbox isn't draining (token tax + buried finds); converge them at handover/distill: ## Next with a done-when · docs known-limitations · LESSONS · ADR · delete if resolved."
    fi
  fi
fi

# Due-date nudge: open '## Now' and '## Review' items may carry `due: YYYY-MM-DD` (both are named
# explicitly — the old range assumed Review sat BETWEEN Now and Next; sprint targets and
# multi-user assignments, docs/steering.md "Multi-user"). Surface past dates at
# session start; the fix is finishing, re-scoping, or re-dating WITH the owner — never silent rot.
if [ -f "$DIR/TASKS.md" ]; then
  today=$(date +%F)
  overdue=$(section "$DIR/TASKS.md" 'Now|Review' | grep -E '^- \[.\]' \
            | grep -oE 'due: ?[0-9]{4}-[0-9]{2}-[0-9]{2}' | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' \
            | awk -v t="$today" '$0 < t' | sort -u)
  if [ -n "$overdue" ]; then
    n=$(printf '%s\n' "$overdue" | wc -l)
    echo "[keel] ${n} TASKS.md due-date(s) already passed ($(printf '%s ' $overdue)· today ${today}) — finish, re-scope, or re-date the item(s) with the owner; a silently stale due: is a broken promise."
  fi
fi

# Decorative-hook check: a hook FILE that no registration references NEVER fires — enforcement that
# looks installed but is off (live case: owner-guard.sh shipped in v0.8.9 but its settings.json entry
# was skipped in a tailored REVIEW merge — the wall stood unplugged for two releases, caught only by
# /keel-update's mechanical diff). Name-level presence only; matcher-level completeness stays
# /keel-update's consistency re-diff job.
if [ -d "$DIR/.claude/hooks" ] && [ -f "$DIR/.claude/settings.json" ]; then
  unreg=""
  for h in "$DIR"/.claude/hooks/*.sh; do
    [ -f "$h" ] || continue
    hb="$(basename "$h")"
    grep -q "$hb" "$DIR/.claude/settings.json" 2>/dev/null || unreg="$unreg $hb"
  done
  if [ -n "$unreg" ]; then
    echo "[keel] Hook file(s) present but NOT registered in .claude/settings.json:${unreg} — they never fire (decorative enforcement). Wire each under its matcher (template: settings.json in the kit), or delete it if pruned on purpose."
  fi
fi

# Double-fire check: back-to-back IDENTICAL ritual-log lines mean hooks fired twice for one event —
# either a stale long-lived session that predates a settings change, or plugin + settings dual
# registration (docs/steering.md). Detect only; NEVER auto-dedup the log (that masks the cause).
if [ -f "$DIR/.claude/ritual-log" ]; then
  # Only EVENT lines can prove double-firing: one session start, one compact boundary, one skill
  # call must appear once. A repeated BLOCK line is normal behaviour — the same guard legitimately
  # stops two commands of the same class in a row — and counting those made this detector cry
  # "uninstall your plugin" for two days over a plugin that was not installed; 10 of its 11 hits
  # were a test matrix writing into the live log (both halves fixed 2026-08-19). Timestamps differ
  # between lines, so an identical line means the SAME event was recorded twice.
  dup=$(tail -40 "$DIR/.claude/ritual-log" 2>/dev/null \
        | grep -E ' (session-start|compact|skill|command) ' \
        | awk '$0==p&&$0!=""{n++} {p=$0} END{print n+0}')
  if [ "${dup:-0}" -gt 2 ]; then
    echo "[keel] ritual-log has ${dup} back-to-back duplicate lines — hooks are double-firing (stale long-lived session, or a PLUGIN registering the same hooks on top of this clone's settings.json). Refresh the session; if it persists, disable/uninstall that plugin — a clone needs none (docs/steering.md 'Distribution')."
  fi
fi
# Workspace-trust check: a project's permissions.allow rules GRANT capability, so Claude Code withholds
# them until the workspace trust dialog has been accepted for this folder — deny/ask are unaffected
# (they only restrict). The trust is keyed on the GIT REPO ROOT and does not reach into a nested
# repository, so trusting the directory that holds your clones does nothing for a clone inside it.
# The failure is silent: every command keeps prompting, people answer "allow for this session", and
# that works until the process restarts and the whole grant set dies at once ("it worked yesterday").
# Field case 2026-09-03: a five-agent project ran with 31 allow rules that had never applied.
# Fires only when there ARE allow rules to lose. Fail-open: any error prints nothing.
if [ -f "$DIR/.claude/settings.json" ]; then
  trust_msg=$(python3 - "$DIR" <<'TRUSTPY' 2>/dev/null || true
import json, os, subprocess, sys
d = sys.argv[1]
try:
    allow = (json.load(open(os.path.join(d, ".claude", "settings.json")))
             .get("permissions", {}).get("allow") or [])
except Exception:
    sys.exit(0)
if not allow:
    sys.exit(0)
try:
    root = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"],
                          capture_output=True, text=True, timeout=5).stdout.strip() or d
except Exception:
    root = d
cfg = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), ".claude.json")
if not os.path.exists(cfg):
    cfg = os.path.expanduser("~/.claude.json")
try:
    projects = json.load(open(cfg)).get("projects", {})
except Exception:
    sys.exit(0)
entry = projects.get(root) or projects.get(d) or {}
if entry.get("hasTrustDialogAccepted"):
    sys.exit(0)
print("[keel] %d permissions.allow rule(s) in .claude/settings.json are NOT in effect — this workspace (%s) "
      "has not been trusted, and allow rules are withheld until the trust dialog is accepted (deny/ask still "
      "apply). Accept the prompt in an interactive session here; trust is keyed on the repo root and does NOT "
      "inherit from a parent (docs/steering.md 'Rules of thumb')." % (len(allow), root))
TRUSTPY
)
  [ -n "$trust_msg" ] && echo "$trust_msg"
fi

exit 0

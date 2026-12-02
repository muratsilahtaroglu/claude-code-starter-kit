#!/usr/bin/env bash
# strip-worktree-memory.sh — git post-checkout / post-merge hook: a LINKED worktree inside the repo keeps
# no CLAUDE.md copy, so a session in the main checkout that touches a file there does not load an OLD
# copy of the whole memory (~50k tokens per touch measured on a field team —
# reports/2026-12-02-nested-memory-probe.md). For projects that cannot put worktrees outside the repo.
#
# WHAT: only in a linked worktree (absolute git-dir != git-common-dir; the main checkout is never touched)
#   mark CLAUDE.md + .claude/rules/*.md skip-worktree and delete them from disk. The files stay in the
#   index and in every commit made from the worktree; `git status` stays clean.
# TRADE-OFF: a Claude session started INSIDE such a worktree has no project memory. Use it only when
#   sessions always start at the main checkout and worktrees are build/test/lane checkouts.
# INSTALL (per clone, hooks are not versioned; the main repo's hooks serve all its worktrees):
#   for h in post-checkout post-merge post-commit; do
#     cp .claude/git-hooks/strip-worktree-memory.sh .git/hooks/$h && chmod +x .git/hooks/$h; done
#   (an existing hook of that name: call this script from it instead of overwriting)
#   post-commit is not optional: a CONFLICTED merge skips post-merge and leaves CLAUDE.md on disk until
#   the resolving commit (probed, git 2.25).
# OPT ONE WORKTREE OUT (restores its memory; the hook would re-strip a plain checkout immediately):
#   touch "$(git rev-parse --git-dir)/keel-keep-memory"
#   git ls-files -z -- CLAUDE.md '.claude/rules/*.md' | xargs -0 git update-index --no-skip-worktree --
#   git checkout -- CLAUDE.md .claude/rules
# UNDO EVERYWHERE: delete the three hooks from .git/hooks/, then the last two lines in each worktree.
# A file that differs from the index (a local edit) is never deleted — kept with a warning on stderr.
# Bare-repo layout: EVERY worktree is linked, so none keeps memory.
# Never blocks git: always exits 0.

gd=$(git rev-parse --absolute-git-dir 2>/dev/null) || exit 0
cd_=$(git rev-parse --git-common-dir 2>/dev/null) || exit 0
top=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
case "$cd_" in /*) ;; *) cd_="$PWD/$cd_" ;; esac   # rev-parse answers relative to the CURRENT dir, not $top
cd_real=$(cd "$cd_" 2>/dev/null && pwd -P) || exit 0  # unresolvable → do nothing (never guess "linked")
[ "$(cd "$gd" && pwd -P)" = "$cd_real" ] && exit 0   # main checkout: untouched
[ -e "$gd/keel-keep-memory" ] && exit 0               # this worktree opted out (see OPT ONE WORKTREE OUT)

cd "$top" || exit 0
# NUL-delimited: core.quotePath would hand update-index a quoted, non-matching name for non-ASCII paths.
git ls-files -z -- CLAUDE.md '.claude/rules/*.md' 2>/dev/null | while IFS= read -r -d '' f; do
  [ -e "$f" ] || continue
  # Delete ONLY a file byte-identical to the index: a local edit (or a file recreated after a strip,
  # which skip-worktree hides from `git status`) would be lost unrecoverably. Keep it and say so.
  if [ "$(git hash-object -- "$f" 2>/dev/null)" != "$(git ls-files -s -- "$f" | awk '{print $2}')" ]; then
    # a recreated file under the flag is invisible to `git status` and `git add` — make it visible again
    case "$(git ls-files -v -- "$f")" in S*) git update-index --no-skip-worktree -- "$f" 2>/dev/null ;; esac
    echo "[strip-worktree-memory] kept $f in $(basename "$top"): it differs from the index — commit or discard it, the next checkout strips it" >&2
    continue
  fi
  git update-index --skip-worktree -- "$f" 2>/dev/null && rm -f -- "$f"
done
exit 0

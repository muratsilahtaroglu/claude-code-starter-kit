#!/usr/bin/env python3
"""The human-facing work board — where are we, who did which part, who assigned it, what is unplanned.

    python3 .claude/keel_board/board.py --refresh       # rebuild the snapshot .keel/board.json
    python3 .claude/keel_board/board.py                 # serve the LAST snapshot (make board)
    python3 .claude/keel_board/board.py --json OUT      # write the Board JSON somewhere else
    python3 .claude/keel_board/board.py --summary       # one screen of text, no server
    python3 .claude/keel_board/board.py --schema        # regenerate board.schema.json

Options: --root DIR (another Keel project, read-only) · --snapshot FILE · --port N ·
--git-days N (0 = no git log).
Config (optional): .claude/keel-board.json — {"lang": "tr"|"en", "port": 8765, "git_days": 30,
"proposals_per_board": 10, "status_map": {"<token>": "<status>"}, "reserved_ports": [8035]}
— plus the live-round keys documented in live.py.

REFRESHED ON DEMAND, NOT LIVE. The snapshot is rebuilt only when `/keel-board` runs (the
orchestrator, or a solo session) — no hook, no background rebuild; the page shows when it was
taken. STEP 1 OF 2 — READ-ONLY. The board is DERIVED from the markdown surfaces the team already writes
(TASKS · PLAN · reports/team index · specs · status files · boards); nothing here writes them
(rules §10.42: one writer per shared file). Fields it can only GUESS are badged as inferred.
Needs pydantic (requirements/tools.txt): `make tools-install`.
"""

from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

try:
    import pydantic  # noqa: F401
except ImportError:
    sys.stderr.write("[keel] the work board needs pydantic — install the pinned tool deps:\n"
                     "       make tools-install   (pip install --require-hashes -r "
                     "requirements/tools.lock)\n")
    sys.exit(3)

import importer  # noqa: E402
from models import Board  # noqa: E402


def write_schema(path: str):
    import json
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(Board.model_json_schema(), fh, indent=2, ensure_ascii=False, sort_keys=True)
        fh.write("\n")


def summary(board) -> str:
    s = board.stats
    lines = ["%s — kit %s" % (board.project, board.kit_version or "?"),
             "current version(s): %s" % (", ".join(board.current_versions) or "—"),
             "focus: %s" % (board.current_focus or "—")[:200],
             "phases: %d (%s)" % (len(board.phases), ", ".join(
                 "%s %s" % (p.id, p.status) for p in board.phases if p.status == "wip") or "none wip"),
             "items: %d · %s" % (s.items, " · ".join("%s %d" % kv for kv in
                                                    sorted(s.by_status.items()))),
             "assigner: %s" % " · ".join("%s %d" % kv for kv in
                                          sorted(s.assigner_confidence.items())),
             "index lines: %d (%d without an id)" % (s.index_lines, s.index_lines_unparsed),
             "warnings: %d · built in %.2fs" % (len(board.warnings), s.build_seconds)]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    ap.add_argument("--json", metavar="OUT")
    ap.add_argument("--refresh", action="store_true", help="rebuild the default snapshot")
    ap.add_argument("--snapshot", help="snapshot file (default <root>/.keel/board.json)")
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--schema", action="store_true")
    ap.add_argument("--port", type=int)
    ap.add_argument("--git-days", type=int)
    a = ap.parse_args(argv)
    root = os.path.abspath(a.root)
    if a.schema:
        write_schema(os.path.join(HERE, "board.schema.json"))
        return 0
    cfg = importer.load_config(root)
    snapshot = os.path.abspath(a.snapshot) if a.snapshot else os.path.join(root, ".keel",
                                                                             "board.json")
    if a.refresh:
        a.json = a.json or snapshot
    if a.json or a.summary:
        board = importer.build_board(root, git_days=a.git_days, cfg=cfg)
        if a.json:
            d = os.path.dirname(os.path.abspath(a.json))
            os.makedirs(d, exist_ok=True)
            if os.path.abspath(a.json) == snapshot:
                # the snapshot holds owner quotes and spec summaries: never committable, even in a
                # project whose .gitignore predates `.keel/` (it is a REVIEW-bucket file)
                gi = os.path.join(d, ".gitignore")
                if not os.path.exists(gi):
                    with open(gi, "w", encoding="utf-8") as fh:
                        fh.write("# derived by /keel-board — machine-local, never committed\n*\n")
            with open(a.json, "w", encoding="utf-8") as fh:
                fh.write(board.model_dump_json(indent=1))
            print("[keel] board JSON → %s (%d items)" % (a.json, board.stats.items))
        if a.summary:
            print(summary(board))
        return 0
    import server
    return server.serve(root, a.port or int(cfg.get("port") or 8765), snapshot,
                        str(cfg.get("lang") or "en"), cfg.get("reserved_ports") or ())


if __name__ == "__main__":
    sys.exit(main())

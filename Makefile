SHELL := /bin/bash  # the test target needs bash (pipefail); assumed at /bin/bash like everywhere mainstream
.PHONY: setup setup-dev tools-install lint test test-check test-status test-fast run lock audit team-clean team-status copies context-cost board board-json

setup:  ## Install pinned runtime deps with hash verification
	pip install --require-hashes -r requirements/base.lock

setup-dev:  ## Install dev tooling (pytest/ruff/...) with hash verification
	pip install --require-hashes -r requirements/dev.lock

tools-install:  ## Install the kit tools' deps (pydantic for /keel-board) with hash verification
	pip install --require-hashes -r requirements/tools.lock

lock:  ## Refresh the lock files from the .txt files
	pip-compile --generate-hashes -o requirements/base.lock requirements/base.txt
	pip-compile --generate-hashes -o requirements/dev.lock requirements/dev.txt
	pip-compile --generate-hashes -o requirements/tools.lock requirements/tools.txt

audit:  ## Check locked deps for known CVEs
	pip-audit -r requirements/base.lock
	pip-audit -r requirements/dev.lock
	pip-audit -r requirements/tools.lock

lint:  ## Lint + format-check with ruff (config in pyproject.toml)
	ruff check .
	ruff format --check .

PYTEST ?= pytest
SEL ?= tests/

# `test` runs FRESH every time — it is also the gate. The wrapper writes rc · counts (from junit, not
# pytest's -q output) · duration into the log trailer, blocks network in tests (keel_netguard) and
# keys a receipt by inputs+env+selection. Narrow it with SEL (`make test SEL="tests/unit -k parser"`).
# `test-check` is for review/GO: it RECOMPUTES the fingerprints, believes a receipt only while its
# log still ends GREEN for it, and says REUSE (exit 0 — read that log) or RUN (exit 1).
# FROZEN=1 (team repos): run in a throwaway worktree frozen at the current tree, so edits other
# sessions make during a long gate run cannot spoil its receipt. Rationale, trust model + limits:
# .claude/test-receipt.py.
FROZEN ?=
# KIT=1: also run the kit's own tests (tests/**/test_keel_*.py). Without it the DEFAULT selection
# skips them while the tooling they test (.claude/, Makefile, test config) is byte-identical to their
# last green run — they test kit tooling, not your product (field: ~5 of a gate's minutes). The phase
# gate (/keel-phase-review) runs KIT=1; /keel-update changes the tooling, so they run after it anyway.
KIT ?=
test:  ## Run the suite FRESH (the gate) — log reports/tests/<date>/<time>-pytest.log + a receipt
	@python3 .claude/test-receipt.py run $(if $(FROZEN),--frozen) $(if $(KIT),--kit always) --pytest "$(PYTEST)" -- $(SEL)

test-check:  ## Review/GO: green run of exactly this tree+env+selection? REUSE (read its log) or RUN
	@python3 .claude/test-receipt.py check $(if $(KIT),--kit always) --pytest "$(PYTEST)" -- $(SEL)

test-status:  ## Open test waivers + the newest test receipts
	@python3 .claude/test-receipt.py status

test-fast:  ## Commit-time subset (seconds, not minutes) — wire it into pre-commit (see .pre-commit-config.yaml)
	# Measured on a live project: `make test` had produced no log for 11 days and .git/hooks was
	# empty — a 10-40 commit regression window. Keep this to the tests that run in seconds
	# (`-m "not slow"` needs a `slow` marker in pyproject.toml); the full suite stays `make test`.
	pytest tests/unit -x -m "not slow"

team-clean:  ## Agent team: SHOW the twin table (one session-id, several processes) — never kills
	# A reconnect (sleep · tunnel · second machine) resumes the SAME session id in a NEW process, so
	# twins accumulate on their own; the NEWEST is live, older ones are lossless leftovers (rules
	# §10.42, docs/steering.md). This prints the resolver's table and the WINDOWS to close. It runs
	# no `kill`: pids are recycled, a frozen `kill <pid>` is a security error — you close the windows.
	@python3 .claude/team-addresses.py || true

copies:  ## Temp copies/folders of this project OUTSIDE its tree: size, last change, who made them (deletes nothing)
	@python3 .claude/temp-copy.py list $(if $(CHECK),--check) $(if $(ALL),--all)

team-status:  ## Agent team: what is each lane doing RIGHT NOW (each lane's one-line status file)
	# The board shows open vs delivered; "being worked on" has no state there. Each worker writes ONE
	# line to its own `reports/team/<name>/status` (single writer — §10.42), this prints them all.
	@for f in reports/team/*/status; do [ -f "$$f" ] && printf '%-18s %s\n' "$$(basename "$$(dirname "$$f")")" "$$(head -1 "$$f")"; done; true

context-cost:  ## Where the tokens go, per agent (from session transcripts) → reports/context-cost-<date>.md
	# Read-only over ~/.claude/projects/<this repo>/*.jsonl. Compare a change with SINCE/UNTIL dates
	# (e.g. `make context-cost SINCE=2026-12-01`) — measure before cutting memory files (rules §10.37).
	@python3 .claude/context-cost.py $(if $(SINCE),--since $(SINCE)) $(if $(UNTIL),--until $(UNTIL))

board:  ## Work board for humans: serve the LAST snapshot at 127.0.0.1 (refresh it with /keel-board; PORT=N)
	# Read-only page over .keel/board.json — version/phase, who assigned each item, who did which
	# part, unplanned work. The snapshot changes only when /keel-board (or `make board-json`) runs.
	@PY=.venv/bin/python; [ -x "$$PY" ] || PY=python3; "$$PY" .claude/keel_board/board.py $(if $(PORT),--port $(PORT))

board-json:  ## Rebuild the work-board snapshot (.keel/board.json) + print its summary
	@PY=.venv/bin/python; [ -x "$$PY" ] || PY=python3; "$$PY" .claude/keel_board/board.py --refresh --summary

run:  ## <wire up the app entrypoint>
	@echo "TODO: configure run command"

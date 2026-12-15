# tests/ — organized test folder (rules.md §2)

- `unit/` — pure unit tests.
- `integration/` — tests against real dependencies (DB/services).
- `e2e/` — end-to-end smoke tests.
- `fixtures/` — saved inputs and reusable case sets as DATA (no live requests in CI). Any format that
  fits the test — `.json` / `.jsonl` / `.yaml` / `.parquet` / `.html` / …

**Two kinds of cases — different rules.** Ordinary unit-test edge cases belong INLINE in the test code
(pytest parametrize is idiomatic; readable diffs beat indirection). But a **corpus** — any case set that
is run repeatedly across phases/models/configs (golden question sets, SQL goldens, honesty/regression
sets, `/keel-pilot` gold sets) — is DATA with **stable ids**, never buried in test code or chat history.
Default home: `fixtures/`. A dedicated corpus dir (e.g. `benchmarks/`) is fine — **then this README
carries a one-line corpus index pointing to it**, so `tests/` remains the one place to find every case
set. §10.39's failing-case rule feeds these corpora: every point-fixed failure joins one.

**Why-READMEs (per folder).** Each subfolder's `README.md` lists every test/fixture file with ONE
line — what it guards and why it exists (the phase/bug that produced it) — added the moment the file
is added. Months later, "why did we even write this test?" must have an answer.

**Results — every run leaves a dated trace.**
- `make test` auto-logs each run (pass AND fail) to `reports/tests/<YYYY-MM-DD>/<HHMMSS>-pytest.log`,
  stamped with commit + branch + input/env fingerprints, and ends with a trailer the WRAPPER writes
  (`# keel-receipt: GREEN|NOT GREEN · rc · counts · duration`) — counts come from junit, so a `-q`
  config can't blank the summary. Raw logs are git-ignored — a local "what ran when" history. Direct
  `pytest` calls don't log; run through `make test` (`SEL="…"` narrows it).
- **Read a run, don't repeat it.** Each `make test` also leaves a RECEIPT keyed by (1) the content of
  the test inputs, (2) the files the run actually READ — recorded by the `keel_readset` plugin, so
  imported code and data read by path count wherever they live — and (3) a secret-less fingerprint
  of the env, the full pytest command, the interpreter and its installed packages.
  `make test-check SEL="…"` recomputes all three from the tree in front of you and answers REUSE (a
  green run of exactly this exists — read its log) or RUN. `make test` itself never reuses: it is
  the gate and always runs fresh. A run where nothing PASSED is never evidence. Inputs default to
  `src/ tests/ config/ requirements/` + pytest config + `.env.example`; list your own in
  `.claude/keel-test-inputs` (`+path` also takes git-ignored files). Tests whose data arrives some
  other way (a subprocess, a remote store) carry `@pytest.mark.external_input`: `check` names them
  and the command — the reviewer runs those. Run pytest through the environment's own python
  (`PYTEST="<venv>/bin/python -m pytest"`); behind poetry/uv wrappers nothing can be reused. An
  owner "ship without tests" goes on record with
  `.claude/test-receipt.py waive --by owner --quote "…"` and stays open until a green gate run.
- **Kit tests run when the kit changes.** `tests/unit/test_keel_*.py` test the KIT's tooling under
  `.claude/`, not your product (field: the receipt tool's own tests were ~5 min of every gate). The
  default `make test` skips them while that tooling — plus Makefile, `.gitignore`, test config and
  the env — is byte-identical to their last green run, and says so; any change brings them back
  (`/keel-update` always does). `make test KIT=1` forces them: the phase gate runs it.
- **Parallel runs are supported — put `-n` in PYTEST, not in SEL.** With pytest-xdist (in
  `requirements/dev.txt`),
  `make test PYTEST="<venv>/bin/python -m pytest -n auto"`: the read set merges every worker's
  reads, so receipts stay reusable (`make test-check` with the SAME PYTEST). In SEL, `-n` would
  make the selection explicit and switch the kit-test skip off. Field: the receipt tool's own tests
  went 301 s → 23 s at `-n 32`; tests that share state (fixed paths, ports, a DB) need fixing or
  serial marking first.
- **No network in tests.** `make test` loads `keel_netguard`: a non-loopback connect or DNS lookup
  fails the test even if the code swallowed the error and fell back. A test that needs the network
  says so with `@pytest.mark.network`.
- Phase ends get a **committed** summary — `reports/tests/<YYYY-MM-DD>-phase<N>.md`, written at
  `/keel-phase-review`: suites run, pass/fail counts, what was verified. The durable, greppable
  record of which tests backed which phase.
- The handover still carries the one-line summary (rules.md §2.8); critical outcomes (a must-run
  test, a recurring failure) are distilled into `LESSONS.md` `[test]`/`[fail]` — logs are the raw
  archive, LESSONS is the knowledge.

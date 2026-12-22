# docs/security.md — Supply-Chain Security (GENERAL GUIDE)

> Project-agnostic. Context: malicious versions pushed to package registries like PyPI/npm (e.g. a real
> case: a malicious library version harvested and exfiltrated SSH keys/`.env`/cloud credentials).
> **Lesson:** any project using open `>=` ranges is a potential target. Rules: `rules.md §7`.

## Tier 1 — Do immediately
| Measure | How | Effect |
|---|---|---|
| Exact version pinning | All `>=`/`~=`/`^` → `==` | Malicious new versions don't arrive automatically |
| Lock file | `pip-compile --generate-hashes` (or `uv lock`) → `requirements/base.lock`; Node: lockfile + `npm ci` | Reproducible build |
| Non-root container | Dockerfile `USER appuser` | Privilege escalation is harder |
| Secret management | `.env` git-ignored; Vault/secret-store in prod | Credential theft is harder |
| `.dockerignore` | `.env`/`.git`/`secrets` never enter the build context | No secrets leak into the image |

## Tier 2 — First sprint
| Measure | How | Effect |
|---|---|---|
| Hash verification | `pip install --require-hashes -r requirements/base.lock` | Same version, different content → fails |
| Multi-stage build | Separate builder + prod stage; build tools don't ship to prod | Smaller attack surface |
| `.pth` injection scan | Scan installed `.pth` for exfiltration/exec **primitives** (`subprocess\|socket\|os.system\|urllib\|base64\|marshal\|...`), skipping legit shims (`distutils-precedence.pth`) | Flags autorun exfiltration without false-failing on legit packages |
| pip-audit CI step | `pip-audit -r requirements/base.lock` in CI | Catches known CVEs |
| Network policy | Only necessary egress allowed in prod | Harder to exfiltrate |

> **Note — `.pth` scanning is heuristic.** Legitimate `.pth` files execute code too (setuptools'
> `distutils-precedence.pth`, coloredlogs, editable installs all use `import`/`exec`/`__import__`), so
> grepping for *those* tokens false-positives and breaks CI. We instead scan only for **exfiltration/
> execution primitives** (network/subprocess/encoding: `subprocess`, `socket`, `os.system`/`os.popen`,
> `urllib`, `base64`, `marshal`, ...) — what a credential-harvesting `.pth` actually needs — and skip the
> ubiquitous `distutils-precedence.pth`. A hit means "human review," not "certainly malicious."

## Tier 3 — Planned
| Measure | Effect |
|---|---|
| SBOM (Software Bill of Materials) | Fast identification of affected projects |
| Sigstore signature verification | Detects counterfeit packages |
| Runtime monitoring (unexpected outbound logging) | Attack detection |
| Dependency review bot (Renovate/Dependabot + manual approval) | Controlled updates |
| Private package mirror | Reduces external dependency exposure |

## CI security job (summary)
`pip install --require-hashes -r requirements/base.lock` → `.pth` scan → `pip-audit`. On every PR and `main` push.
Shape it to the contribution model (rules §6): fork PRs receive no repo secrets, so the gating suite must pass
without them. If bootstrap pruned `.github/`, a team scale-up brings it back as an ADR addendum, never silently.

## Secret files: what is blocked, and what is not

Three layers protect `.env*`, any `secrets/` folder and `*.key|*.pem|*.p12`. None of them is a wall on its own.

| Way to reach a secret file | Blocked? | By what | Evidence |
|---|---|---|---|
| Claude's Read tool | yes | `Read(...)` deny rules in `.claude/settings.json` | tried 2026-12-22 on a fake `.pem` |
| `cat file`, `sed -n 1p file` in Bash | yes | the same deny rules | tried 2026-12-22, same file |
| `head`, `tail`, `tee`, `< file` in Bash | yes, per docs | the same deny rules | [permissions docs](https://code.claude.com/docs/en/permissions.md), not tried here |
| `grep -r pattern .` (the file is not named) | **no** | — | permissions docs |
| a script that opens the file (`python3 -c "open(...)"`) | **no** | — | permissions docs; when tried in auto mode the auto-mode check refused it, which is not a rule and does not exist in other modes |
| Read of a nested `svc/secrets/x` | yes | `Read(./secrets/**)` matches at any depth | tried 2026-12-22 on a fake file; with no rule the same Read worked |
| `git add` of a nested `svc/secrets/x` | yes, by that path | `.gitignore` (`secrets/`), and with `-f` or a tailored ignore file `block-dangerous.sh`: everything there except known source and project files (`.py`, `.ts`, `package.json` …). A secret written INTO such a source file passes, and so does `cd svc/secrets && git add x` | `tests/unit/test_keel_hooks.py` |
| `git add` of such a file by name | yes | `block-dangerous.sh` rule 3, then the pre-commit hooks (gitleaks, tracked `.env`). Names from another command (`… \| xargs git add`) reach only the pre-commit hooks | `tests/unit/test_keel_hooks.py` |

**Closing the two "no" rows — Bash sandboxing (optional, off by default).** With the sandbox on, Claude
Code applies `Read(path)` deny rules to sandboxed commands *and the programs they start*, at OS level:

```json
{ "sandbox": { "enabled": true, "allowUnsandboxedCommands": false, "failIfUnavailable": true } }
```

- `allowUnsandboxedCommands: false` stops a failed command from being retried outside the sandbox;
  `failIfUnavailable: true` refuses to start instead of silently running without it.
- `sandbox.filesystem.denyRead` adds paths that only Bash must not read.
- Linux and WSL2 need `bubblewrap` and `socat`; macOS needs nothing.
- It also limits where commands may WRITE and which hosts they reach, so try it on the project's real
  commands first (`make test`, docker, package installs). That is why the kit does not switch it on.
- The docs say it plainly: sandboxing "isn't a security boundary". Real secrets belong in a secret store
  (§7.26), and a machine that must not leak them runs Claude Code in a container or VM.

Docs: [setup](https://code.claude.com/docs/en/sandbox-setup.md) ·
[reference](https://code.claude.com/docs/en/sandbox-reference.md). Not yet run on a kit project.

**Destructive commands.** `block-dangerous.sh` stops a short list outright (deleting root/home/cwd, force or
mirror push, running a download in a shell or interpreter). It reads the command like a shell
(`shell_read.py`), so a script handed to `bash -c`, `eval` or `ssh` is judged too, and a command that is only
mentioned in a commit message or a note is not. It is a guard against accidents, not against a determined
caller: a variable holding the command, an alias, or a script file that is written and then run hides it.
Commands that are normal in one project and a disaster in another are NOT in the list; give them an `ask` or
`deny` rule in `.claude/settings.json`. The kit ships `ask` for `git push` and `git reset --hard`; candidates:
`Bash(docker compose down -v:*)`, `Bash(crontab -r:*)`, `Bash(git clean:*)`, your database client.

## New dependency procedure
1. Is it actually necessary? Check for typosquatting/name + repo health/download count.
2. Add to `requirements/base.txt` with `==` → refresh the lock (`pip-compile --generate-hashes`).
3. `pip-audit -r requirements/base.lock` → no CVEs → proceed → rebuild + test.

## 🚨 Emergency checklist (if a similar attack is detected)
- [ ] Pin/downgrade the affected package version.
- [ ] Rebuild all containers from a clean image.
- [ ] Rotate secrets (secret-store/Vault).
- [ ] Rotate SSH keys.
- [ ] Rotate cloud credentials (AWS/GCP).
- [ ] Change all passwords/tokens in `.env`.
- [ ] Review outbound network logs (last 48 hours).
- [ ] Check git history of affected services.

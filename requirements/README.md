# requirements/ — dependency manifests

All Python dependency files live here (kept out of the cluttered project root). Rules: `rules.md §7`,
details: `docs/security.md`.

| File | What | Edited by |
|---|---|---|
| `base.txt` | direct **runtime** deps — exact `==` pins only | you (by hand) |
| `base.lock` | full transitive tree + **hashes** for runtime | `pip-compile` (auto) |
| `dev.txt` | dev/test tooling (pytest, ruff, ...) — never in the prod image | you (by hand) |
| `dev.lock` | full transitive tree + hashes for dev, every Python from 3.8 up | `uv pip compile` (auto; command in `dev.txt`) |
| `tools.txt` | the kit tools' deps (`/keel-board`), not the app's — exact `==` pins only | the kit (by hand) |
| `tools.lock` | full transitive tree + hashes for the kit tools | `pip-compile` (auto) |

```bash
make lock     # regenerate all three locks for THIS Python (dev.lock for several versions: see dev.txt)
make setup    # pip install --require-hashes -r requirements/base.lock
make setup-dev
make tools-install
make audit    # pip-audit all three lock files
```

Never hand-edit the `.lock` files. `>=` / `~=` / `^` are forbidden — exact `==` only (supply-chain safety).

# osw-builder repository

Three Python packages. Read the guide of a package before working in it, and run its commands from its directory.

| Directory | Role | Guide |
|---|---|---|
| `neogit/` | Merkle store on Neo4j, generic persister of extracted resources, `fsck` | [CLAUDE.md](neogit/CLAUDE.md) |
| `oswatcher-plugins/` | Extractors: registry, symbols, syscalls, MIME types, Linux configuration, binary hardening | [AGENTS.md](oswatcher-plugins/AGENTS.md) |
| `osw-builder/` | Capture from a VM, a disk or cloud image, or a root filesystem | [AGENTS.md](osw-builder/AGENTS.md) |

- `osw-builder` depends on the two others, and `oswatcher-plugins` on `neogit`, by path (`../neogit`): an edit is
  effective at once in the packages that use it. Run their tests too.
- Each package has its own `pyproject.toml`, `poetry.lock` and virtual environment. After changing the dependencies of
  `neogit`, run `poetry lock` in the two others.
- The images of `osw-builder` and `oswatcher-plugins` are built from the root of the repository
  (`docker build -f osw-builder/Dockerfile .`), the one of `neogit` from its directory (`docker build neogit`).
- The history of `neogit/` and `oswatcher-plugins/` was imported with rewritten paths. `git log --follow` is needed only
  for the files of `osw-builder/`, which were at the root before.

## Workflows (`.github/workflows/`)

| File | Role |
|---|---|
| `ci.yml` | Checks and tests of the three packages. A tag `neogit-vX.Y.Z` also publishes neogit to PyPI |
| `branch.yml` | The only manual entry point: captures every image of a branch, newest first, then runs the extractors |
| `capture_os.yml` | Reusable: one image, on a self-hosted runner |
| `plugins.yml` | Reusable: `runner extract` on every commit of a branch |
| `deploy.yml` | Pushes `ghcr.io/oswatcher/builder:latest` from `master`. The Compose stack does not use it |
| `docs.yml` | Publishes one site from `master`: osw-builder (Sphinx) at the root, neogit (MkDocs) under `/neogit/` |

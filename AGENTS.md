# osw-builder

Builds a VM image from an OS installer ISO (Packer in Docker, Vagrant, libvirt), then commits its
filesystem to Neo4j with `neogit`. Optionally installs updates and commits after each one. A cloud
image or a root filesystem needs no VM: it is committed directly.

## Commands

Requires Python 3.11+, Poetry, the `neogit` and `oswatcher-plugins` repositories checked out next to this one, and the
[system dependencies](docs/source/how-to/install-system-deps.md): `poetry install` compiles
`libvirt-python` and `guestfs`, and fails without their headers.

| Command | Notes |
|---|---|
| `git submodule update --init` | Packer templates, in `osw_builder/packer-templates`. Builds fail without them |
| `poetry install` | |
| `poetry run poe fmt` / `poetry run poe fmt-check` | black |
| `poetry run poe lint` | flake8, then isort: **isort rewrites files** |
| `poetry run poe typecheck` | mypy |
| `poetry run poe unit_test` | pytest with coverage |
| `poetry run poe ccode` | `fmt`, `lint`, `typecheck`, `unit_test` |
| `poetry run poe docs` | Sphinx. Needs `poetry install --with docs` |

## Capture an OS

```bash
poetry run osw-builder capture_os ubuntu-22.04 --search-updates=false -d
```

Expect one to two hours, mostly unattended. `<os_name>` is a `name:` in
`osw_builder/default_settings.yaml`. `--skip-neogit` builds without touching Neo4j. All flags:
[cli.md](docs/source/reference/cli.md).

- An image with a `kind:` in the catalogue, such as `debian-12`, takes about a minute and needs no Packer, Vagrant or KVM:
  download to `~/.cache/osw-builder`, offline mount, one commit. It never boots, so it has no IDLE or update commits.
- An existing Vagrant box, VM or snapshot is reused. The IDLE snapshot waits 10 minutes; `--idle=false`
  skips it.
- `--updates`, `--search-updates` and `--idle` cannot enable what the catalogue sets to `false`.
- `--connection` is parsed but ignored: the URI is always `qemu:///session`.
- The build commit goes to `--branch`, or to neogit's default branch. IDLE and update commits go to a
  branch named after the OS. `--before` takes a commit **name**, not a hash.
- Logs: `packer-build.log` and `vagrant.log` in the current directory.

Captures contain only files. Registry, symbols and MIME types come from
[`../oswatcher-plugins/AGENTS.md`](../oswatcher-plugins/AGENTS.md) (repo `OSWatcher/oswatcher-plugins`),
installed here as `poetry run runner`. Run them on each commit in this order: `filetype`, `winreg`,
`symbols`, `linux_symbols`.

## Settings

`osw_builder/settings.py` loads `osw_builder/default_settings.yaml` with Dynaconf. `OSW_BUILDER_*`
variables override top-level keys. Schema: [configuration.md](docs/source/reference/configuration.md).

- **New release:** prefer a cloud image, see [add-new-image.md](docs/source/how-to/add-new-image.md).
- **ISO:** set `source:` (path or URL) on the image in `osw_builder/default_settings.yaml`.
- **Skipping capture:** use `--skip-neogit`. The flag overwrites the `skip_neogit` setting on every run.
- An image must be listed in exactly one entry of `branches:`. Order matters: each image inherits the
  build settings of those above it, see
  [image-inheritance.md](docs/source/explanation/image-inheritance.md).

## Neo4j and object storage

These variables belong to `neogit`.

| Variable | Default |
|---|---|
| `NEOGIT_NEO4J__HOST`, `NEOGIT_NEO4J__PORT`, `NEOGIT_NEO4J__PROTO` | `localhost`, `7687`, `bolt` |
| `NEOGIT_NEO4J__USER`, `NEOGIT_NEO4J__PASSWORD` | none |
| `NEOGIT_BRANCH` | `master` |
| `NEOGIT_OBJECT__PROVIDER` | `local` |
| `NEOGIT_OBJECT__KEY` | user data directory for `local`; access key for `minio` |
| `NEOGIT_OBJECT__SECRET_KEY`, `NEOGIT_OBJECT__HOST`, `NEOGIT_OBJECT__PORT`, `NEOGIT_OBJECT__SECURE` | none |
| `NEOGIT_OBJECT__CONTAINER_NAME` | `objects` |

**By default, file contents go to local disk and never reach MinIO**, so the API cannot serve them. To
capture into the local Compose stack ([`../oswatcher/AGENTS.md`](../oswatcher/AGENTS.md), repo
`OSWatcher/oswatcher`), set:

```bash
export NEOGIT_OBJECT__PROVIDER=minio NEOGIT_OBJECT__HOST=127.0.0.1 NEOGIT_OBJECT__PORT=9000
export NEOGIT_OBJECT__SECURE=false NEOGIT_OBJECT__KEY=<user> NEOGIT_OBJECT__SECRET_KEY=<password>
```

Use `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` from the stack's `.env`. Its `MINIO_ACCESS_KEY` user is
read-only. The capture creates the `objects` bucket.

## Code map

| Path | Contents |
|---|---|
| `osw_builder/__main__.py` | CLI and the whole `capture_os` pipeline |
| `osw_builder/settings.py` | Settings and image inheritance |
| `osw_builder/image_builder/` | Packer in Docker, answer files |
| `osw_builder/vagrant/` | VM lifecycle and snapshots |
| `osw_builder/capture/` | Capture sources (disk, root filesystem), offline mount with libguestfs, neogit commit |
| `osw_builder/updates/` | Update search and install, Windows and Ubuntu |

Tests are in `tests/` and next to the code (`test_*.py`).

## Workflows (`.github/workflows/`)

| File | Role |
|---|---|
| `branch.yml` | The only manual entry point: captures every image of a branch, newest first, then runs the plugins |
| `capture_os.yml` | Reusable: one image, on a self-hosted runner |
| `plugins.yml` | Reusable: the plugins on every commit of a branch |
| `ci.yml` | `fmt-check`, `lint`, `typecheck`, and unit tests in Docker |
| `deploy.yml` | Pushes `ghcr.io/oswatcher/builder:latest` from `master`. The Compose stack does not use it |
| `docs.yml` | Publishes the Sphinx site |

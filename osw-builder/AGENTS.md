# osw-builder

Builds a VM image from an OS installer ISO (Packer in Docker, Vagrant, libvirt), then commits its
filesystem to Neo4j with `neogit`. Optionally installs updates and commits after each one. A cloud
image or a root filesystem needs no VM: it is committed directly.

## Commands

Requires Python 3.11+, Poetry, and the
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

- An image with a `kind:` in the catalogue, such as `debian-12` or `fedora-45`, takes about a minute and needs no Packer, Vagrant or KVM:
  download to `~/.cache/osw-builder`, offline mount, one commit. It never boots, so it has no IDLE or update commits.
- An existing Vagrant box, VM or snapshot is reused. The IDLE snapshot waits 10 minutes; `--idle=false`
  skips it.
- `--updates`, `--search-updates` and `--idle` cannot enable what the catalogue sets to `false`.
- `--connection` is parsed but ignored: the URI is always `qemu:///session`.
- The build commit goes to `--branch`, or to neogit's default branch. IDLE and update commits go to a
  branch named after the OS. `--before` takes a commit **name**, not a hash.
- Logs: `packer-build.log` and `vagrant.log` in the current directory.

`poetry run osw-builder capture_series [<image>]` commits the first build of each quarter of the cloud images of `osw_builder/image_series.yaml`,
on one branch per image, `cloud-builds/<image>`. It keeps no image, and stops when less than 150 GB are free (`--min-free`). Run it again to resume.

`poetry run osw-builder capture_history <package> [--arch=arm64] [--since=YYYY-MM-DD]` commits every version of a Debian binary package,
from snapshot.debian.org, on the branch `debian-pkg/<package>` (`:<arch>` is added if it is not amd64). With `--ubuntu`: from Launchpad, on
`ubuntu-pkg/<package>`. Run it again to resume or to follow the package.

`poetry run osw-builder capture_media [<branch>]` commits the EFI files of each installation medium of `osw_builder/boot_media.yaml`, and
`capture_revocations` the history of what Secure Boot refuses. Both only capture what is missing.

`poetry run osw-builder capture_updates [<line>]` commits the files of `osw_builder/windows_updates.yaml` as each cumulative update of Windows
leaves them, one branch per line, `windows-updates/<build>`. It needs `cabextract`, `wimlib-imagex` and `msdelta`. `--dry-run` prints the plan.

Captures contain only files, and the list of the privileged ones (setuid, setgid, file capabilities) on the root `Tree`. Registry, symbols, syscalls and MIME types come from
[`../oswatcher-plugins/AGENTS.md`](../oswatcher-plugins/AGENTS.md), installed here: run `poetry run runner extract <commit_hash>` on each commit.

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
capture into the local Compose stack ([`AGENTS.md`](https://github.com/OSWatcher/oswatcher/blob/master/AGENTS.md) of the
repo `OSWatcher/oswatcher`), set:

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
| `osw_builder/capture/` | Capture sources (disk, root filesystem, Debian package), offline mount with libguestfs, privileged files, neogit commit |
| `osw_builder/capture/series.py` | Dated builds of the cloud images, found in the directory listings |
| `osw_builder/capture/boot_media.py`, `remote.py` | EFI files of the media: directory listings, and range requests into an ISO |
| `osw_builder/capture/windows_updates.py`, `msu.py` | Windows updates: the index of Winbindex, the symbol server, and the packages (WIM or cabinets, patches) |
| `osw_builder/capture/revocations.py` | dbx updates, their description by Microsoft, SBAT levels: from three git repositories |
| `osw_builder/updates/` | Update search and install, Windows and Ubuntu |

Tests are in `tests/` and next to the code (`test_*.py`). CI runs them in Docker. The workflows are listed in
[`../AGENTS.md`](../AGENTS.md).

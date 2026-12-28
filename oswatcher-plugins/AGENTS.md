# oswatcher-plugins

Extractors that run on the files of a captured commit (MIME types, registry, symbols, syscalls, ELF and PE facts, Secure Boot). neogit stores what
they yield as graph nodes. Installed by path in `../osw-builder`, not published on PyPI.

## Commands

Requires Python 3.11+ and Poetry.

| Command | Notes |
|---|---|
| `poetry install` | |
| `poetry run poe fmt` | black |
| `poetry run poe lint` | flake8, then isort: **isort rewrites files** |
| `poetry run poe typing` | mypy |
| `poetry run poe ccode` | `fmt` and `lint`, without `typing` or tests |
| `poetry run poe test-unit` | Everything not marked `integration`. This is what CI runs |
| `poetry run poe test-integration` | Needs Docker: fixtures from `neogit.testing` start their own databases |
| `poetry run poe test` / `poetry run poe test-cov` | All tests |

## Run the extractors

```bash
poetry run runner extract [-d] [-f] [--retry-unavailable] <commit_hash> [<extractor>...]
poetry run runner migrate    # once, on a graph written by version 0.14 or older
```

Without a name, all of them run except `strings`. `-f` extracts again what is already recorded. The exit status is 1 if a file failed.

| Extractor | File in `plugins/plugins/` | Notes |
|---|---|---|
| `filetype` | `filetype.py` | MIME type of every file |
| `winreg` | `registry.py` | SAM, SECURITY, SOFTWARE, SYSTEM, DEFAULT and BCD hives |
| `symbols` | `symbols.py` | Selects by MIME type, so needs `filetype` once. Downloads the PDBs of six binaries |
| `symbols` | `linux_symbols.py` | Ubuntu kernels only. Downloads debug packages (1 GB per kernel); needs `dwarf2json`, `ar` and `zstd` on `PATH` |
| `syscalls` | `syscalls.py` | x86-64 Linux kernels. Downloads the table of the upstream version from GitHub |
| `kmod` | `kmod.py` | Linux: `modules.alias` and `modprobe.d` |
| `polkit` | `polkit.py` | Linux: actions of polkit, and of PolicyKit, its name before 0.92 |
| `dbus` | `dbus.py` | Linux: activation files and policies of the system bus |
| `systemd` | `systemd.py` | Linux: units of the system manager, without the drop-ins |
| `autoload` | `autoload.py` | Linux, whole system: modules that the kernel can load by itself, or that are built in |
| `services` | `services.py` | Linux, whole system: systemd services with their drop-ins, one column per sandboxing directive, and what the socket units listen on |
| `bus` | `bus.py` | Linux, whole system: names of the D-Bus system bus, and whether any user can call them |
| `sudo` | `sudo.py` | Linux, whole system: rules and defaults of `sudoers` and what it includes |
| `elf` | `elf.py` | Selects by MIME type. Executables and shared objects, not kernel modules |
| `pe` | `pe.py` | Selects by MIME type. Not the files without code (`.mui`) |
| `bootimage` | `bootimage.py` | PE files with an EFI subsystem, or the one of the Windows boot applications. Two instances: by MIME type, and by path for what libmagic does not recognise |
| `revocation` | `revocation.py` | dbx updates, `dbx_info_msft*.json` and SBAT levels: captured by `osw-builder capture_revocations`, or in `SecureBootUpdates` of Windows |
| `cipolicy` | `cipolicy.py` | Code integrity policies of Windows, such as the driver block list. A format or a section that is not known is an error |
| `component` | `component.py` | Manifests of WinSxS. The ones of Windows 10 and later need `msdelta` on `PATH` and `GPLUGINS_MANIFEST_DICTIONARY` |
| `strings` | `strings.py` | On demand: thousands of nodes per binary. Selects like `elf` and `pe` |

## Environment

Database and storage settings come from `neogit`, through `NEOGIT_*` variables. The full list with
defaults is in [`../osw-builder/AGENTS.md`](../osw-builder/AGENTS.md).

The storage settings must be the ones used for the capture. By default neogit reads blobs from local
disk, so a commit whose blobs are in MinIO needs:

```bash
export NEOGIT_OBJECT__PROVIDER=minio NEOGIT_OBJECT__HOST=127.0.0.1 NEOGIT_OBJECT__PORT=9000
export NEOGIT_OBJECT__SECURE=false NEOGIT_OBJECT__KEY=<user> NEOGIT_OBJECT__SECRET_KEY=<password>
```

`GPLUGINS_MANIFEST_DICTIONARY` is the path of the dictionary of the compressed manifests, for `component`:
[how to get it](docs/reference/cli.md#dictionary-of-the-manifests). To run Neo4j and MinIO, see
[`AGENTS.md`](https://github.com/OSWatcher/oswatcher/blob/master/AGENTS.md) in the repo `OSWatcher/oswatcher`.

## Code map

| Path | Contents |
|---|---|
| `plugins/__main__.py` | `runner` CLI |
| `plugins/plugins/__init__.py` | `EXTRACTORS`: register new extractors here. `ON_DEMAND`: the ones that only run when named |
| `plugins/plugins/symbols_service.py` | The `symbols` manifest and its items, shared by Windows and Linux |
| `plugins/linux_config.py` | Readers of units and XML files, shared by the extractors of Linux configuration. `component` parses its XML with it too |
| `plugins/linux_kernel.py` | Version and architecture of a kernel image, shared by `linux_symbols` and `syscalls` |
| `plugins/lzms.py` | Decompression of the `DCS` files of WinSxS, for `cipolicy` |
| `plugins/secure_boot.py` | Readers of certificates, PKCS #7, signature lists and SBAT, shared by `bootimage`, `revocation` and `cipolicy` |
| `plugins/migrate.py` | Migration of the graphs written before the manifests |
| `tests/golden.py`, `tests/data/golden*` | Rows stored by version 0.14.2, that the extractors must still give |

An extractor yields `Item` trees and never accesses the database: neogit (`../neogit/neogit/resource/`) selects the files, hashes,
stores and records. See [create-extractor.md](docs/how-to/create-extractor.md) and
[data-model.md](docs/reference/data-model.md).

## Gotchas

- **Never change a stored hash.** `winreg` and `symbols` have their own SHA-1 functions, older than the manifests. A
  different hash makes every node look changed between two commits. The golden tests check it.
- The `winreg` and `symbols` manifests are read by the other repositories, and must stay equal to
  `docs/adr/manifests/` in `OSWatcher/oswatcher`.
- `elf` and `pe` work around lief 0.14.0: read their comments before replacing code with a lief property.
- **Never commit the hash of a boot image that is not revoked, nor a signed binary, nor a policy, a manifest or the
  dictionary of the manifests of Microsoft:** the repository is public. The tests build their files.
- `Struct` hashes depend on the order of the fields.
- An extractor only gets the bytes and one path of a file: a blob shared by several commits is extracted once. The ones for
  a whole system have `extract_tree` instead, and get all the files that they select.
- A symlink is a file that has its target as content: a masked unit is `/dev/null`.
- An unhandled exception opens an interactive `ipdb` prompt. An unattended run that never returns is probably waiting
  there. An exception inside an extractor does not: it is logged, and the file is reported as failed.
- `runner extract` on a graph that was not migrated fails on the constraint of `MimeType.mime`.

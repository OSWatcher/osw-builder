# OSWatcher Plugins

Extractors for [OSWatcher](https://github.com/OSWatcher): they read the files of captured operating systems (registry, PDB symbols, syscalls, MIME types), and [neogit](../neogit) stores the result as a queryable graph in Neo4j.

## Installation

```bash
git clone https://github.com/OSWatcher/osw-builder.git
cd osw-builder/oswatcher-plugins
poetry install
```

[osw-builder](../osw-builder) installs them too: `poetry run runner` also works from its directory.

## Extractors

| Extractor | Files | Result |
|--------|-------------|---|
| `filetype` | All | MIME type |
| `winreg` | System registry hives of Windows | Keys and values |
| `symbols` | Windows kernel and main system DLLs, Ubuntu kernels | Symbols and type layouts, from the published debug symbols |
| `syscalls` | Linux x86-64 kernels | Syscall table |
| `kmod` | `modules.alias` and `modprobe.d` of Linux | What makes the kernel load a module, and the rules of modprobe |
| `polkit` | Policy files of polkit | Actions, and who can do them |
| `dbus` | System bus configuration | Services, and who can talk to them |
| `systemd` | Units of the system manager | Sections and directives |
| `elf` | ELF executables and shared objects | Hardening flags, toolchain, needed libraries, imports, exports, sections |
| `pe` | PE files with code | Hardening flags, toolchain, signature, Authenticode hash, version, imports, exports, sections |
| `bootimage` | PE files that EFI or the Windows boot manager runs: shim, GRUB, Linux kernels, `bootmgfw.efi`, `winload.efi` | Authenticode hash, who signed it, SBAT generations, security version, and what a shim accepts and refuses |
| `revocation` | Updates of the UEFI dbx, and SBAT levels | The images, certificates, generations and security versions that Secure Boot refuses |
| `cipolicy` | Code integrity policies of Windows: driver block list, `*SiPolicy.p7b`, `*.cip` | The files and the signers that they deny or allow, with versions |
| `component` | Component manifests of Windows, `WinSxS/Manifests` | The files that each component installs, with their hash, its registry keys and values, and their security descriptors |
| `strings` | The same as `elf` and `pe` | Strings of the read-only data. Only runs when named |

## Usage

```bash
runner extract <commit_hash>                   # all the extractors except strings
runner extract <commit_hash> winreg symbols    # some of them
```

What is already extracted is skipped. Options and exit status: [CLI reference](docs/reference/cli.md).

A graph written by version 0.14 or older must be migrated once, with `runner migrate`.

## Requirements

- Python 3.11+
- A running Neo4j instance (configured via `neogit` settings), and the object storage used for the capture
- `libmagic`
- For the symbols of Ubuntu kernels: [`dwarf2json`](https://github.com/volatilityfoundation/dwarf2json), `ar` and `zstd` on `PATH`
- For the components of Windows 10 and later: [`msdelta`](https://github.com/jlevere/msdelta) on `PATH`, and [a dictionary](docs/reference/cli.md#dictionary-of-the-manifests)

## Documentation

- [Create an extractor](docs/how-to/create-extractor.md)
- [Data model](docs/reference/data-model.md)
- [Query data](docs/how-to/query-data.md)

## License

Apache 2.0 — see [LICENSE](LICENSE).

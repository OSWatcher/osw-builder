# CLI reference

osw-builder exposes six commands through the `osw-builder` entry point: `capture_os`, `capture_series`, `capture_history`, `capture_media`,
`capture_revocations` and `capture_updates`.

## `capture_os`

Build (if needed), register, capture, and optionally update an OS image.

```
osw-builder capture_os <os_name> [options] [--var <packer_args>...] [--before=<commit>]
```

### Argument

`<os_name>`
: Name of the OS to capture. Must match a `name:` field in the image catalogue (`default_settings.yaml`).

### Options

```{list-table}
:header-rows: 1
:widths: 30 70

* - Option
  - Description
* - `-h`, `--help`
  - Display the usage message.
* - `-d`, `--debug`
  - Enable debug-level logging, including the resolved configuration block.
* - `-c`, `--connection=<URI>`
  - libvirt connection URI. Default: `qemu:///session`.
* - `--destroy`
  - Destroy the VM after the build completes.
* - `--updates=<ANSWER>`
  - Apply branch updates (`true`/`false`). Overrides the catalogue's `apply_updates`, unless the catalogue explicitly disables it.
* - `--search-updates=<ANSWER>`
  - Search for available updates (`true`/`false`). Overrides the catalogue's `search_updates`, unless explicitly disabled.
* - `--idle=<ANSWER>`
  - Capture the IDLE state (`true`/`false`). Overrides the catalogue's `idle`, unless explicitly disabled.
* - `--network`
  - Enable network access during the build.
* - `--skip-neogit`
  - Skip all neogit capture operations (no Neo4j/MinIO needed).
* - `--branch=<BRANCH_NAME>`
  - neogit branch to commit to.
* - `--before=<commit>`
  - Link the new build commit to an existing commit (used to chain captures).
* - `--var <packer_args>...`
  - Extra Packer variables, repeatable. Example: `--var cpus=4 --var memory=4096`.
```

### Override precedence

The `--updates`, `--search-updates`, and `--idle` flags follow one rule: **the CLI cannot re-enable something the catalogue explicitly disabled.** If an image sets `search_updates: false` in its `runtime_config`, passing `--search-updates=true` has no effect. This protects images that are known not to support a given phase.

### Images captured without a VM

An image with a `kind` in the catalogue (see {doc}`configuration`) is downloaded, mounted offline and committed. It never boots, so
only `--branch`, `--before`, `--skip-neogit` and `--debug` have an effect. With `--skip-neogit`, the image is only downloaded and
verified.

The commit goes to `--branch` only: the branch named after the OS holds the IDLE and update commits of a VM.

### Examples

```bash
# Cloud image: one commit, no VM
osw-builder capture_os debian-12 --branch=debian

# Full pipeline
osw-builder capture_os win10-22h2-19045.2006

# Build and capture, no update search
osw-builder capture_os win10-22h2-19045.2006 --search-updates=false

# Build only, no capture
osw-builder capture_os ubuntu-22.04 --skip-neogit

# Extra Packer resources, debug logging
osw-builder capture_os ubuntu-22.04 --var cpus=4 -d
```

## `capture_series`

Capture a cloud image over time: the first build of each quarter that the distribution keeps, or of each month since 2026 for Ubuntu.

```
osw-builder capture_series [<image>] [--min-free=<GB>] [-d]
```

`<image>`
: One of the images of `osw_builder/image_series.yaml`, such as `debian-12` or `ubuntu-cloud-22.04`. Default: all of them, about 200 builds.

`--min-free=<GB>`
: Stop before a build when the disk of `~/.cache` has less free space. Default: 150.

Each image has its own branch, `cloud-builds/<image>`, next to the branch of its distribution, which has one commit per release. A
commit is named after the image and the build (`debian-12-20230612-1409`), and dated by the build.

The builds are captured one after the other, and an image is deleted once it is committed. A run only captures the builds that the branches do
not have: run it again to resume, to try again the ones that failed, or to add the last quarter.

The Debian images are the `generic` ones, with the kernel of a normal installation. `capture_os` takes `genericcloud`, whose kernel has a
quarter of the modules: do not compare the modules of both.

## `capture_history`

Capture every version of a Debian binary package, from [snapshot.debian.org](https://snapshot.debian.org), or of an Ubuntu one, from [Launchpad](https://launchpad.net).

```
osw-builder capture_history <package> [--ubuntu] [--arch=<ARCH>] [--since=<DATE>] [--branch=<BRANCH_NAME>] [-d]
```

`<package>`
: Name of the binary package, such as `liblzma5` (not the source package, `xz-utils`).

`--ubuntu`
: The package is one of Ubuntu. A version is dated by its first publication outside of the `-proposed` pocket, or in it if it never left it.

`--arch=<ARCH>`
: Debian architecture, such as `arm64`. Default: `amd64`.

`--since=<DATE>`
: Only the versions first published since that day (`YYYY-MM-DD`).

`--branch=<BRANCH_NAME>`
: Default: `debian-pkg/<package>` or `ubuntu-pkg/<package>`, with `:<arch>` for another architecture than `amd64`.

The branch gets one commit per version of the package, named after the version, dated by its first publication, and in
version order: the dates are not in order when a stable release got an update. A version that was never built for the architecture is skipped.

A run only captures the versions that the branch does not have, each one at its place: run it again to follow the package, or after
an interruption. Requests are sequential, with a pause of one second after each, and the answers and packages are kept in
`~/.cache/osw-builder`.

```bash
osw-builder capture_history anacron
osw-builder capture_history liblzma5 --arch=arm64
osw-builder capture_history openssh-server --since=2015-01-01
osw-builder capture_history shim-signed --ubuntu
```

Ubuntu packages since 21.10 need `zstd` on `PATH`.

## `capture_media`

Capture the EFI files of installation media: shim, GRUB and their configuration, not the rest of the medium.

```
osw-builder capture_media [<branch>] [-d]
```

`<branch>`
: One of the branches of `osw_builder/boot_media.yaml`, such as `boot-media/centos-7`. Default: all of them.

Each medium is a commit, dated by the release. The files come from an installation tree that the server lists, or from an ISO, of which
only the needed parts are downloaded. A run only captures the media that the branches do not have.
To add one, add its version and its release date to `boot_media.yaml`.

## `capture_revocations`

Capture the history of what Secure Boot refuses, one branch per list. It needs `git`.

```
osw-builder capture_revocations [-d]
```

| Branch | Content | Date of a commit |
|---|---|---|
| `revocations/uefi-dbx` | Updates of the UEFI variable dbx, from [fwupd/dbx-firmware](https://github.com/fwupd/dbx-firmware) | In the name of the file. Since the end of 2024, when fwupd added it: the name has the day of the build |
| `revocations/microsoft-dbx` | Description of the same list, from [microsoft/secureboot_objects](https://github.com/microsoft/secureboot_objects) | Of the author of the git commit |
| `revocations/shim-sbat` | SBAT levels that [shim](https://github.com/rhboot/shim) delivered | In the level |

Run it again to follow the lists, then `runner extract <commit> revocation` on the new commits.

## `capture_updates`

Capture a short list of Windows files (boot managers, kernel, driver blocklist, main drivers and libraries) as each cumulative update leaves them.

```
osw-builder capture_updates [<line>] [--files=<SUBSET>] [--step=<STEP>] [--since=<DATE>] [--source=<SOURCE>] [--bases=<DIR>]
                            [--min-free=<GB>] [--dry-run] [-d]
```

`<line>`
: Build of one of the lines of `osw_builder/windows_updates.yaml`, such as `17763` (Windows 10 1809 and Server 2019). Default: all of them.

`--files=<SUBSET>`
: `boot` (9 files), `core` (13) or `all` (41). Default: `all`. The other ones have their own branches. `secureboot` is not in `all`: the 18 files of
`System32\SecureBootUpdates` that Windows can write to the variables of the firmware (revocation lists, policy, SBAT level, certificates).

`--step=<STEP>`
: The first update of each `quarter`, or of each `month`. Default: `quarter`. Always added: the updates that change the driver blocklist or, for `secureboot`,
a revocation list, and the ones of `extra` in the catalogue.

`--since=<DATE>`
: Only the updates released since that day (`YYYY-MM-DD`). Default: 2018.

`--source=<SOURCE>`
: `any`: the symbol server of Microsoft, then the packages of the Update Catalog for what it does not have. `packages`: the packages only. Default: `any`.

`--bases=<DIR>`
: First versions of the files, in any directories below this one, with their Windows names. The packages have patches from the first version
of a line; without `--bases`, only the ones that the symbol server has can be used, and it never has the boot managers and the blocklist.
**Give them on the first run**: an update that was captured without a file is not captured again.

`--min-free=<GB>`
: Stop before a download when the disk of `~/.cache` has less free space. Default: 150.

`--dry-run`
: Print the commits, the files, their source and what there is to download. It needs no database, and asks the servers about each file, twice per
second.

Each line has its own branch, `windows-updates/<build>` (`windows-updates/<build>:boot` for a subset). A commit is named after the update
(`KB5082123`) and dated by its release. **It is not a whole system**: it has every file of the list, in its last version if the update does not
have it, at the path where Windows installs it. Do not count shares on these branches.

[Winbindex](https://github.com/m417z/winbindex) tells which file each update has. Every download is checked with its SHA-256. A file whose bytes
cannot be had is committed by its SHA-1, and the extractors record it as unavailable; the description of the commit lists these files. If the
SHA-1 is not known either, the file is left out, and the description says so: it was not removed from Windows.

The updates are captured from the newest to the oldest, and a package is deleted once it is read. A run only captures what the branches do not
have: run it again to resume.

It needs three programs on `PATH`: `cabextract`, `wimlib-imagex` (package `wimtools`) and [`msdelta`](https://github.com/jlevere/msdelta)
(`cargo install --locked --git https://github.com/jlevere/msdelta msdelta`).

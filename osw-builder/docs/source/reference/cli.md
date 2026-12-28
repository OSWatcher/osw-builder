# CLI reference

osw-builder exposes five commands through the `osw-builder` entry point: `capture_os`, `capture_series`, `capture_history`, `capture_media` and
`capture_revocations`.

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

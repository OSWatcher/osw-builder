# CLI reference

osw-builder exposes two commands through the `osw-builder` entry point: `capture_os` and `capture_history`.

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

## `capture_history`

Capture every version of a Debian binary package, from [snapshot.debian.org](https://snapshot.debian.org).

```
osw-builder capture_history <package> [--arch=<ARCH>] [--since=<DATE>] [--branch=<BRANCH_NAME>] [-d]
```

`<package>`
: Name of the binary package, such as `liblzma5` (not the source package, `xz-utils`).

`--arch=<ARCH>`
: Debian architecture, such as `arm64`. Default: `amd64`.

`--since=<DATE>`
: Only the versions first published since that day (`YYYY-MM-DD`).

`--branch=<BRANCH_NAME>`
: Default: `debian-pkg/<package>`, or `debian-pkg/<package>:<arch>` for another architecture than `amd64`.

The branch gets one commit per version of the package, named after the version, dated by its first publication, and in
version order: the dates are not in order when a stable release got an update. A version that was never built for the architecture is skipped.

A run only captures the versions that the branch does not have, each one at its place: run it again to follow the package, or after
an interruption. Requests are sequential, with a pause of one second after each, and the answers and packages are kept in
`~/.cache/osw-builder`.

```bash
osw-builder capture_history anacron
osw-builder capture_history liblzma5 --arch=arm64
osw-builder capture_history openssh-server --since=2015-01-01
```

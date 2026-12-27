# Configuration reference

osw-builder is configured through YAML settings, loaded by [Dynaconf](https://www.dynaconf.com/). Neo4j and MinIO credentials are set separately, through neogit's environment variables.

## Files

`osw_builder/default_settings.yaml`
: The shipped image catalogue and global defaults. Tracked in git. Windows images have `source: null` by design; set it here before building.

## Environment variables

Variables prefixed with `OSW_BUILDER_` override the settings above (Dynaconf convention).

Variables prefixed with `NEOGIT_` configure neogit, which writes to Neo4j and object storage:

```{list-table}
:header-rows: 1
:widths: 60 40

* - Variable
  - Default
* - `NEOGIT_NEO4J__PROTO`, `NEOGIT_NEO4J__HOST`, `NEOGIT_NEO4J__PORT`
  - `bolt`, `localhost`, `7687`
* - `NEOGIT_NEO4J__USER`, `NEOGIT_NEO4J__PASSWORD`
  - none
* - `NEOGIT_OBJECT__PROVIDER`
  - `local` (set `minio` for MinIO)
* - `NEOGIT_OBJECT__KEY`
  - user data directory for `local`; access key for `minio`
* - `NEOGIT_OBJECT__SECRET_KEY`, `NEOGIT_OBJECT__HOST`, `NEOGIT_OBJECT__PORT`, `NEOGIT_OBJECT__SECURE`
  - none
```

## Top-level keys

```{list-table}
:header-rows: 1
:widths: 25 75

* - Key
  - Meaning
* - `keys`
  - Reusable Windows product keys, referenced by YAML anchors.
* - `image_names`
  - Reusable Windows edition names (e.g. "Windows 10 Pro").
* - `template` / `varfile`
  - Anchors for Packer template and varfile filenames.
* - `extra_firstlogin_cmds`
  - Anchored list of Windows first-login registry commands.
* - `remove_domain`
  - Whether to remove the libvirt domain after running tools. Default `false`.
* - `storage_pool`
  - libvirt storage pool name. Default `"default"`.
* - `skip_neogit`
  - Global default for skipping capture. Default `false`.
* - `logging`
  - Logging configuration (the `format` string).
* - `images`
  - The image catalogue — a flat list of every OS definition.
* - `branches`
  - Groups images into inheritance chains (`debian`, `fedora`, `windows`, `ubuntu-server`, ...).
```

## Image entry

Each item under `images:` describes one OS:

```yaml
- name: &win10_22h2 "win10-22h2-19045.2006"
  description: "Windows 10 22H2 (March 2022 Update, 19045)"
  source: null            # ISO path/URL — set it before building
  checksum: "sha1:..."    # verification reference, kept even when source is null
  release_date: "2022-10" # YYYY-MM, used to date the build commit in Neo4j
```

An optional `kind` declares an image that is captured as it is. Without it, `source` is an installer ISO (or a `.box`), and the
image is built and run as a VM.

```{list-table}
:header-rows: 1
:widths: 15 85

* - `kind`
  - `source`
* - `disk`
  - Path or URL of a disk image (qcow2, raw). Every filesystem listed in the `/etc/fstab` of the system is captured.
* - `rootfs`
  - Path or URL of a root filesystem tarball, or path of a directory.
* - `deb`
  - Path or URL of a Debian binary package. Its control file and maintainer scripts are in `/DEBIAN`. Its members cannot be compressed
    with zstd.
```

With a `kind`, `source` is required, a URL needs a `checksum`, and a local file is verified if it has one. `build_config` and
`runtime_config` do not apply: nothing is built, and the image never boots.

## `build_config`

Controls how the image is built with Packer. Resolved through inheritance (see {doc}`../explanation/image-inheritance`).

```{list-table}
:header-rows: 1
:widths: 30 70

* - Field
  - Meaning
* - `template`
  - Packer template filename (e.g. `windows.pkr.hcl`, `ubuntu.pkr.hcl`).
* - `varfiles`
  - List of HCL varfiles. **Replaces** (does not extend) inherited value.
* - `vars`
  - Dict of Packer variables. **Merged** key-by-key with inherited values.
* - `network`
  - Whether the build needs network access. Default `false`.
* - `extra_firstlogin_cmds`
  - Windows-only list of first-login commands.
* - `key`
  - Windows product key.
* - `image_name`
  - Windows edition name selected from the ISO.
```

## `runtime_config`

Controls what happens after the build.

```{list-table}
:header-rows: 1
:widths: 25 15 60

* - Field
  - Default
  - Meaning
* - `search_updates`
  - `true`
  - Search for OS updates after capture.
* - `idle`
  - `true`
  - Capture an IDLE snapshot (VM left running 10 minutes).
* - `apply_updates`
  - `true`
  - Install the updates that were found.
```

```{note}
A `runtime_config` value of `false` is "sticky": once an image in a branch disables a phase, neither later inheritance nor a CLI flag can re-enable it. See {doc}`cli` → override precedence.
```

## `branches`

A branch is an ordered list that defines an inheritance chain. Entries are processed top to bottom; each one inherits the accumulated configuration of everything above it. An image must appear in exactly one branch. The shipped branches are `debian`, `ubuntu-cloud`, `centos-almalinux`, `fedora` and `opensuse-leap` (cloud images), `windows` and `ubuntu-server`.

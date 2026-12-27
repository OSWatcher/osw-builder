# Add a new image to the catalogue

When a new OS version is released, you add it to `default_settings.yaml`. There are two ways:

```{list-table}
:header-rows: 1

* -
  - Cloud image (cheap path)
  - Installer ISO
* - Needs
  - A disk image or a root filesystem published by the vendor
  - Packer, Vagrant, KVM, an answer file, sometimes a product key
* - Time per release
  - About a minute, download included
  - One to two hours
* - Commits
  - One: the system as published
  - The build, then optionally IDLE and one per update
```

Take the cloud image when the vendor publishes one, unless you need the update history.

## Add a cloud-image release

Add an entry with a `kind` under `images:`, and put it in a branch, in release order:

```yaml
images:
  - name: &debian_12 "debian-12"
    description: "Debian 12 (Bookworm)"
    kind: disk
    source: "https://cloud.debian.org/images/cloud/bookworm/20230612-1409/debian-12-genericcloud-amd64-20230612-1409.qcow2"
    checksum: "sha512:ef30b557..."
    release_date: "2023-06"

branches:
  debian:
    - *debian_11
    - *debian_12
```

- `kind` is `disk` for a disk image (qcow2, raw), `rootfs` for the tarball or the directory of a root filesystem, or `deb` for a Debian
  binary package.
- `source` is a URL or a local path. Use a dated build: the content of a `latest` URL changes, and its checksum with it.
- `checksum` is `sha1:`, `sha256:` or `sha512:` followed by the digest the vendor publishes. A URL must have one.

Check the URL and the checksum, then capture:

```bash
osw-builder capture_os debian-12 --skip-neogit       # download and verify only
osw-builder capture_os debian-12 --branch=debian
```

To add a release that is older than one already captured, name the next one: `--before=debian-12`.

The image is mounted offline and committed once. It never boots, so there are **no IDLE and no update commits**: `--idle`,
`--updates`, `--search-updates` and the inherited `build_config` and `runtime_config` have no effect on it.

Downloads are kept in `~/.cache/osw-builder`. Delete them at will.

## Add an installer ISO release

Because the catalogue uses chronological inheritance, a new entry usually needs only a name and the fields that *differ* from the previous one.

If you have not met the inheritance model yet, read {doc}`../explanation/image-inheritance` first — it explains why the steps below work.

### Step 1 — Add the image definition

Under the top-level `images:` list, add an entry with a YAML anchor so it can be referenced in a branch:

```yaml
  - name: &ubuntu_25_10 "ubuntu-25.10"
    description: "Ubuntu 25.10 (Questing Quokka)"
    source: null  # set to an ISO path or URL
    checksum: "sha256:..."
    release_date: "2025-10"
```

The `release_date` (format `YYYY-MM`) is used to date the build commit in Neo4j, so the graph reflects when the OS actually shipped.

### Step 2 — Place it in a branch

Add a reference to the anchor in the appropriate branch under `branches:`. If the new version behaves identically to the previous one, a bare alias is enough — it inherits everything before it:

```yaml
branches:
  ubuntu-server:
    # ... earlier versions ...
    - *ubuntu_25_04
    - *ubuntu_25_10        # inherits all build/runtime config from above
```

### Step 3 — Override only what changed

If the new version needs a different setting — say update searching should be off, or a mirror flag changed — use the expanded form with just the delta:

```yaml
    - name: *ubuntu_25_10
      build_config:
        vars:
          old_release_mirrors: false
      runtime_config:
        search_updates: true
```

Everything you do *not* specify is inherited from earlier entries in the same branch.

### Step 4 — Test the resolution

Before running a full build, confirm the configuration resolves the way you expect. The cheapest check is a build without capture:

```bash
osw-builder capture_os ubuntu-25.10 --skip-neogit -d
```

Watch the debug output for the resolved config block — it prints the final `build_config` and `runtime_config` after inheritance.

```{important}
An image must appear in exactly one branch. If you accidentally reference the same anchor in two branches, config resolution raises an error.
```

# Module reference

osw-builder is organised into focused packages under `osw_builder/`.

## `image_builder`

Packer + Docker orchestration. Builds a `.qcow2` image from an ISO by running Packer inside the `ghcr.io/oswatcher/packer-templates` container.

Designed around pure functions plus context managers for testability:

- `build_packer_cmdline(template, packer_args)` — assemble Packer CLI arguments
- `build_docker_volumes(...)` — compute the container volume mounts
- `build_docker_config(volumes, cmdline, network)` — assemble the container config
- `docker_packer_runner(docker_config, network)` — context manager owning the container lifecycle with guaranteed cleanup
- `build_image_with_inheritance(os_name, entry, config, packer_args)` — high-level entry used by the CLI

## `capture`

Capture into Neo4j via neogit, as content-addressed Merkle trees. A *source* is a context manager yielding a read-only directory and its privileged files; the commit does not know where they come from.

- `disk(path)` — source: the filesystems of a VM disk or of a disk image, mounted offline with libguestfs
- `rootfs(path)` — source: a root filesystem, tarball or directory
- `deb(path)` — source: a Debian binary package, with its control files in `/DEBIAN`
- `open_image(image)` — download and verify an image declared in the catalogue, and return its source
- `capture_neogit(source, name, ...)` — commit a source, and attach its privileged files
- `capture_history(package, ...)` — commit each version of a Debian package
- `PRIVILEGED` (`privileged.py`) — manifest of the setuid, setgid and file capability facts
- `create_branch(name, commit)` — create the neogit branch for an OS

## `updates`

OS-agnostic update search and installation. Dispatches on OS type detected from the Packer template.

- `detect_os_type(template)` → `OSType.WINDOWS` | `OSType.UBUNTU`
- `search_updates(vagrant_dir, os_type)` — enumerate available updates (Windows Update API / `apt`)
- `install_update(vagrant_dir, os_type, update)` — install one update inside the booted VM

## `vagrant`

VM lifecycle over libvirt: define, boot, snapshot, restore, destroy. Wraps Vagrant and `virsh`.

Key helpers: `box_exists`, `box_add`, `prepare_vagrantfile`, `define_vm`, `snapshot_save`/`snapshot_restore`/`snapshot_list`, `up_down_ctxt`, `ensure_destroyed`, `pool_refresh`.

## `settings`

Dynaconf-backed configuration loading and the inheritance resolver:

- `settings` — the loaded configuration object
- `resolve_image_config(os_name)` → `ResolvedConfig` — apply chronological inheritance
- `get_image_source(entry)` → `ImageSource`, or `None` for an image built and run as a VM
- `BuildConfig`, `RuntimeConfig`, `ResolvedConfig` — the strongly-typed resolved structures

## Entry point

`osw_builder/__main__.py` parses the CLI with docopt and dispatches to `capture_os` or `capture_history`. The console script is registered in `pyproject.toml` as `osw-builder`.

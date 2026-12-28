#!/usr/bin/env python3

"""
Usage:
    builder.py capture_os <os_name> [options] [--var <packer_args>...] [--before=<commit>]
    builder.py capture_history <package> [options]
    builder.py capture_media [<branch>] [options]
    builder.py capture_revocations [options]
    builder.py capture_series [<image>] [options]
    builder.py capture_updates [<line>] [options]
    builder.py (-h | --help)

Arguments:
    <os_name>                           Name of the OS to capture (optional)
    <package>                           Debian binary package: commits each of its versions
    <branch>                            Installation media to capture the EFI files of (all of them if not given)
    <image>                             Cloud image to capture the dated builds of (all of them if not given)
    <line>                              Windows line to capture the updates of, such as 17763 (all of them if not given)

Options:
    -h --help                           Display this message
    -d --debug                          Enable debug output
    -c --connection=<URI>               Specify a libvirt URI [Default: qemu:///session]
    --destroy                           Destroy the VM after build
    --updates=<UP_ANSWER>               Apply branch updates
    --search-updates=<SEARCH_ANSWER>    Search for updates
    --idle=<IDLE_ANSWER>                Capture IDLE state
    --network                           Enable network access during build
    --skip-neogit                       Skip neogit capture operations
    --branch=<BRANCH_NAME>              Neogit branch to commit to
    --arch=<ARCH>                       History: Debian architecture of the package (amd64 if not given)
    --ubuntu                            History: the package is one of Ubuntu
    --since=<DATE>                      History, updates: only the versions published since that day (YYYY-MM-DD)
    --min-free=<GB>                     Series, updates: stop when the disk has less free space [Default: 150]
    --files=<SUBSET>                    Updates: boot, core or all [Default: all]
    --step=<STEP>                       Updates: the first one of each quarter, or of each month [Default: quarter]
    --source=<SOURCE>                   Updates: any (the symbol server, then the packages) or packages [Default: any]
    --bases=<DIR>                       Updates: first versions of the files that the symbol server does not have
    --dry-run                           Updates: only print the plan
    --var <packer_args>...              Extra packer arguments
"""


import logging
import shutil
import signal
import sys
import time
from contextlib import ExitStack, suppress
from datetime import datetime, timezone
from pathlib import Path
from pprint import pformat

import attrs
from docopt import docopt

from osw_builder import vagrant
from osw_builder.capture import (
    capture_history,
    capture_media,
    capture_neogit,
    capture_revocations,
    capture_series,
    capture_updates,
    create_branch,
    disk,
    open_image,
)
from osw_builder.image_builder.build import build_image_with_inheritance
from osw_builder.settings import get_image_source, resolve_image_config, settings
from osw_builder.updates.core import OSType, detect_os_type
from osw_builder.updates.orchestrator import install_update, search_updates

from .snapshot import Snapshot

BUILD_SNAPSHOT = Snapshot("BUILD", "Build state")
IDLE_SNAPSHOT = Snapshot("IDLE", "Idle state (10 min)")
LIBVIRT_URI = "qemu:///session"
BLACKLISTED_UPDATES = ["4462939", "2267602", "5042099", "5012170"]
# win10-rs2-1703.15063.0: 4462939
# win11-22h2: "An update loop was detected, this could be caused by an update being rolled back during
# a reboot or the Windows Update API incorrectly reporting a failed update as being successful.
# Check the Windows Updates logs on the host to gather more information"
# 2267602 causes issues but still returns as installed, so can be installed twice or more


def str2bool(v):
    return v.lower() in ("yes", "true", "t", "1")


def init_logger(debug=False):
    formatter = settings.logging.format
    logging_level = logging.INFO
    if debug:
        logging_level = logging.DEBUG
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("docker").setLevel(logging.WARNING)
    logging.basicConfig(level=logging_level, format=formatter)


def capture_os(os_name, args):
    logging.info("Capturing OS %s", os_name)
    box_name = os_name

    packer_args = args["--var"]
    destroy = args["--destroy"]
    network_flag = args["--network"]
    skip_neogit = args["--skip-neogit"]
    neogit_branch = args.get("--branch")
    before = args.get("--before")
    # Treat empty string as None
    before = before if before else None

    # Set global skip_neogit flag in settings
    settings.skip_neogit = skip_neogit
    try:
        entry = next((entry for entry in settings["images"] if entry["name"] == os_name))
    except StopIteration:
        raise RuntimeError("Could not find OS name")

    description = entry["description"]

    # Extract and parse release_date (year-month format)
    release_date = None
    if "release_date" in entry:
        try:
            # Parse "YYYY-MM" format, default to first day of month, use UTC timezone
            release_date = datetime.strptime(entry["release_date"], "%Y-%m").replace(tzinfo=timezone.utc)
            logging.debug("Using release date: %s", release_date)
        except ValueError as e:
            logging.warning(
                "Invalid release_date format for %s: %s. Expected 'YYYY-MM'. Using current date.", os_name, e
            )

    # Get runtime configuration
    config = resolve_image_config(os_name)
    logging.debug("Resolved config for %s:\n%s", os_name, pformat(attrs.asdict(config), width=80, depth=2))

    def capture_build(source):
        """Commit the system as installed"""
        return capture_neogit(
            source,
            os_name,
            branch_name=neogit_branch,
            unique=True,
            desc=description,
            before=before,
            date=release_date,
        )

    image_source = get_image_source(entry)
    if image_source:
        # IDLE and updates are states of a VM that has booted: this image has none
        logging.info("%s is a %s image, never booted: no IDLE and no update commits", os_name, image_source.kind)
        capture_build(open_image(image_source))
        return

    # Apply CLI overrides to config with conditional logic
    # Rule: CLI cannot override if config explicitly disables (False)

    if args["--updates"] is not None:
        cli_value = str2bool(args["--updates"])
        if config.runtime_config.apply_updates is not False:
            config.runtime_config.apply_updates = cli_value

    if args["--search-updates"] is not None:
        cli_value = str2bool(args["--search-updates"])
        if config.runtime_config.search_updates is not False:
            config.runtime_config.search_updates = cli_value

    if args["--idle"] is not None:
        cli_value = str2bool(args["--idle"])
        if config.runtime_config.idle is not False:
            config.runtime_config.idle = cli_value

    # Set BuildConfig in global settings for automatic vagrant environment variables
    vagrant.set_build_config(config.build_config)

    # Apply command line network override if provided
    if network_flag:
        config.build_config.network = True

    with ExitStack() as ex:
        if not vagrant.box_exists(box_name):
            # TODO: win11 hack
            # Network is now handled by build_config
            if entry["source"] is not None and entry["source"].endswith(".box"):
                image = entry["source"]
            else:
                image = ex.enter_context(build_image_with_inheritance(os_name, entry, config, packer_args))
            vagrant.box_add(image, name=box_name)

        # prepare vagrant env
        vagrant_dir = ex.enter_context(vagrant.prepare_vagrantfile(box_name))
        logging.info("Vagrant dir: %s", vagrant_dir)
        if destroy:
            ex.enter_context(vagrant.ensure_destroyed(vagrant_dir))
        # ensure we refresh the libvirt pool, just in case it has been manually modified
        # and isn't up to date
        vagrant.pool_refresh(uri=LIBVIRT_URI)
        vm, state = vagrant.status(vagrant_dir)
        logging.info("VM state: %s", state)
        if state == vagrant.MachineStateEnum.NOT_CREATED:
            # define the VM
            # ensure atomicity
            with vagrant.ensure_destroyed(vagrant_dir, only_on_error=True):
                logging.info("Defining VM")
                vagrant.define_vm(vagrant_dir)
                # get the qcow path
                qcow_path = vagrant.get_qcow_path(box_name, uri=LIBVIRT_URI)
                # WORKAROUND: if source is box, we must copy the box qcow origninal source
                # and redefine all the internal snapshots in libvirt metadata
                if entry["source"] is not None and entry["source"].endswith(".box"):
                    logging.info("Copying box qcow to %s", qcow_path)
                    source_qcow = Path.home() / ".vagrant.d" / "boxes" / box_name / "0" / "libvirt" / "box_0.img"
                    shutil.copy(source_qcow, qcow_path)
                    # redefine all the internal snapshots in libvirt metadata
                    previous = None
                    for snap in vagrant.snapshot_list(vagrant_dir, qcow_path):
                        logging.info("Redefining snapshot %s in libvirt", snap.Tag)
                        vagrant.snapshot_libvirt_define(box_name, snap.Tag, parent=previous)
                        previous = snap.Tag
                # ensure build snapshot existence
                if not any(
                    [
                        snap
                        for snap in vagrant.snapshot_list(vagrant_dir, qcow_path)
                        if snap.Tag == BUILD_SNAPSHOT.to_raw_tag()
                    ]
                ):
                    vagrant.snapshot_save(vagrant_dir, BUILD_SNAPSHOT.to_raw_tag())
        # get the qcow path
        qcow_path = vagrant.get_qcow_path(box_name, uri=LIBVIRT_URI)
        logging.debug("Qcow path: %s", qcow_path)

        snap_list = vagrant.snapshot_list(vagrant_dir, qcow_path)
        assert snap_list[0].Tag == BUILD_SNAPSHOT.to_raw_tag()
        # process build snapshot
        vagrant.snapshot_restore(vagrant_dir, BUILD_SNAPSHOT.to_raw_tag())
        # use description from default_settings.yaml just for build snapshot
        commit = capture_build(disk(qcow_path))
        # the IDLE state and the updates go to a branch named after the OS
        with suppress(ValueError):
            create_branch(os_name, commit)
        snap_list.pop(0)  # remove build snapshot from the list
        branch_name = box_name

        # should we capture IDLE state ?
        idle = config.runtime_config.idle
        if idle and snap_list and not any(snap.Tag == IDLE_SNAPSHOT.to_raw_tag() for snap in snap_list):
            # the IDLE state comes before the updates: too late to create it
            logging.warning("No IDLE snapshot, but later ones exist: skipping IDLE")
            idle = False
        if idle:
            if not snap_list:
                logging.info("No IDLE snapshot found. Creating one...")
                with vagrant.up_down_ctxt(vagrant_dir, no_destroy=True):
                    # 10 min
                    logging.info("Waiting for 10 minutes")
                    time.sleep(10 * 60)
                vagrant.snapshot_save(vagrant_dir, IDLE_SNAPSHOT.to_raw_tag())

            vagrant.snapshot_restore(vagrant_dir, IDLE_SNAPSHOT.to_raw_tag())
            capture_neogit(
                disk(qcow_path),
                IDLE_SNAPSHOT.name,
                branch_name=branch_name,
                unique=True,
                desc=IDLE_SNAPSHOT.description,
                date=None,
            )

        for raw_snap in snap_list:
            vagrant.snapshot_restore(vagrant_dir, raw_snap.Tag)
            snap = Snapshot.from_raw_tag(raw_snap.Tag)
            capture_neogit(
                disk(qcow_path), snap.name, branch_name=branch_name, unique=True, desc=snap.description, date=None
            )

        if not config.runtime_config.search_updates:
            return

        # OS-agnostic update management
        # Resolve template from build configuration
        template = config.build_config.template
        os_type = detect_os_type(template)
        logging.info("Starting OS-agnostic update search and installation")

        # Take the most recent snapshot before updates
        if snap_list:
            previous_raw_snap = snap_list[-1].Tag
        elif config.runtime_config.idle:
            previous_raw_snap = IDLE_SNAPSHOT.to_raw_tag()
        else:
            previous_raw_snap = BUILD_SNAPSHOT.to_raw_tag()

        # First, search for available updates
        with vagrant.up_down_ctxt(vagrant_dir, no_destroy=True):
            available_updates = search_updates(vagrant_dir, os_type)
            logging.info("Found %d available updates:", len(available_updates))
            for i, update in enumerate(available_updates):
                logging.info("  [%d] %s: %s", i + 1, update.name, update.description)

            if not available_updates:
                logging.info("No updates available")
                return

        apply_updates = entry.get("apply_updates", config.runtime_config.apply_updates)
        if not apply_updates:
            return

        # Install each update with full vagrant cycle
        failed_updates = []
        for index, update in enumerate(available_updates):
            # Check blacklist for Windows updates
            if os_type == OSType.WINDOWS:
                kb_match = None
                if update.name.startswith("KB-"):
                    kb_match = update.name[3:]  # Remove "KB-" prefix
                if kb_match and kb_match in BLACKLISTED_UPDATES:
                    logging.warning("Blacklisted update found, skipping: %s", update.name)
                    continue

            # For Ubuntu, use date-based naming; for Windows, use update name
            if os_type == OSType.UBUNTU:
                date_str = datetime.now().strftime("%Y-%m-%d")
                snapshot_name = f"ubuntu-updates-{date_str}"
            else:
                snapshot_name = update.name

            logging.info("[%d/%d] Installing update: %s", index + 1, len(available_updates), update.name)

            try:
                # Full vagrant cycle: up -> install -> halt -> snapshot
                with vagrant.up_down_ctxt(vagrant_dir, no_destroy=True):
                    installed = install_update(vagrant_dir, os_type, update)
            except Exception as e:
                logging.error("❌ Failed to install update %s: %s", update.name, e, exc_info=True)
                failed_updates.append(update.name)
                installed = False

            if not installed:
                # the next update must not be built on top of this attempt
                vagrant.snapshot_restore(vagrant_dir, previous_raw_snap)
                continue
            logging.info("✅ Update %s installed successfully", update.name)

            # An error from here on must stop the run: once a later update is committed, this one can
            # only be appended after it. A rerun captures the existing snapshots in order.
            snap = Snapshot(snapshot_name, update.description)
            vagrant.snapshot_save(vagrant_dir, snap.to_raw_tag())
            logging.info("📸 Snapshot created: %s", snapshot_name)

            # Capture git commit
            capture_neogit(
                disk(qcow_path),
                snapshot_name,
                branch_name=branch_name,
                unique=True,
                desc=update.description,
                date=None,
            )

            # Update previous snapshot reference for next iteration
            previous_raw_snap = snap.to_raw_tag()

        if failed_updates:
            raise RuntimeError(f"Updates failed to install: {', '.join(failed_updates)}")
        logging.info("All updates installation complete")
        return


def main(args):
    debug = args["--debug"]

    init_logger(debug)
    logging.debug(args)

    if args["capture_os"]:
        capture_os(args["<os_name>"], args)
        return

    since = args["--since"]
    if since:
        since = datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=timezone.utc)

    if args["capture_history"]:
        capture_history(args["<package>"], args["--arch"], args["--branch"], since, args["--ubuntu"])
        return

    if args["capture_media"]:
        capture_media(args["<branch>"])
        return

    if args["capture_revocations"]:
        capture_revocations()
        return

    if args["capture_series"]:
        capture_series(args["<image>"], int(args["--min-free"]))
        return

    if args["capture_updates"]:
        capture_updates(
            args["<line>"],
            subset=args["--files"],
            step=args["--step"],
            since=since,
            source=args["--source"],
            bases=args["--bases"],
            min_free=int(args["--min-free"]),
            dry_run=args["--dry-run"],
        )
        return


def entrypoint():
    # leave the capture: killed with its image mounted, the process never ends, and its transaction locks the graph
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda number, _: sys.exit(128 + number))
    args = docopt(__doc__)
    main(args)

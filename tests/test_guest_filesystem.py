"""Cleanup of the local libguestfs mount."""

import os
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest

from osw_builder.capture import guest_filesystem


@pytest.mark.parametrize("unmount_codes, options", [([0], ["-u"]), ([1, 0], ["-u", "-uz"])])
def test_dead_appliance_is_unmounted_and_reported(unmount_codes, options):
    unmounted = Event()
    calls = []
    real_scandir = os.scandir

    def scandir(path):
        if not unmounted.is_set():
            raise OSError(5, "Input/output error")
        return real_scandir(path)

    def fusermount(cmdline):
        calls.append(cmdline[1])
        code = unmount_codes[len(calls) - 1]
        if code == 0:
            unmounted.set()
        return code

    with (
        patch.object(guest_filesystem.guestfs, "GuestFS") as gfs,
        patch.object(guest_filesystem.os, "scandir", scandir),
        patch.object(guest_filesystem.subprocess, "call", fusermount),
        patch.object(guest_filesystem.subprocess, "check_call", fusermount),
    ):
        gfs.return_value.inspect_os.return_value = ["/dev/sda1"]
        gfs.return_value.inspect_get_mountpoints.return_value = {"/": "/dev/sda1"}
        # like the real call, only returns once the mount is gone
        gfs.return_value.mount_local_run.side_effect = unmounted.wait
        mnt = guest_filesystem.LibguestFSMnt(Path("/unused.qcow2"), local=True)
        try:
            with pytest.raises(RuntimeError, match="appliance died"), mnt:
                pass
            assert calls == options
            assert not mnt._thread_mnt_local.is_alive()
        finally:
            unmounted.set()


@pytest.fixture
def gfs():
    with patch.object(guest_filesystem.guestfs, "GuestFS") as gfs:
        gfs.return_value.inspect_os.return_value = ["/dev/sda1"]
        gfs.return_value.inspect_get_mountpoints.return_value = {
            "/boot/efi": "/dev/sda3",
            "/srv": "/dev/sdb1",
            "/": "/dev/sda1",
            "/boot": "/dev/sda2",
        }
        gfs.return_value.list_filesystems.return_value = dict.fromkeys(["/dev/sda1", "/dev/sda2", "/dev/sda3"], "ext4")
        yield gfs.return_value


def fail_on(device):
    def mount(mountable, _mount_point):
        if mountable == device:
            raise RuntimeError("mount failed")

    return mount


def test_every_filesystem_is_mounted_parents_first(gfs):
    gfs.mount.side_effect = fail_on("/dev/sdb1")  # in fstab, but not attached
    with guest_filesystem.LibguestFSMnt(Path("/unused.qcow2")):
        mounted = [c.args for c in gfs.mount.call_args_list if c.args[0] != "/dev/sdb1"]
        assert mounted == [("/dev/sda1", "/"), ("/dev/sda2", "/boot"), ("/dev/sda3", "/boot/efi")]


def test_a_filesystem_of_the_image_that_does_not_mount_stops_the_capture(gfs):
    gfs.mount.side_effect = fail_on("/dev/sda2")
    with pytest.raises(RuntimeError, match="mount failed"):
        guest_filesystem.LibguestFSMnt(Path("/unused.qcow2")).__enter__()


def test_uninspectable_disk_falls_back_to_its_first_mountable_filesystem(gfs):
    gfs.inspect_os.return_value = []
    gfs.mount.side_effect = fail_on("/dev/sda1")
    with guest_filesystem.LibguestFSMnt(Path("/unused.qcow2")):
        assert gfs.mount.call_args.args == ("/dev/sda2", "/")

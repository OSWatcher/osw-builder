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

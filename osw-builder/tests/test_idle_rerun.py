"""A VM first captured with --idle=false must stay usable once it holds update snapshots."""

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from osw_builder import __main__ as cli
from osw_builder.snapshot import Snapshot
from osw_builder.vagrant.vagrant import MachineStateEnum, QEMUSnapshot


@contextmanager
def _vagrant_dir(_box_name):
    yield Path("/unused")


def test_rerun_without_idle_snapshot_captures_the_updates():
    tags = [cli.BUILD_SNAPSHOT.to_raw_tag(), Snapshot("KB-1", "update").to_raw_tag()]
    commits = []

    def restore(_dir, tag):
        assert tag in tags, f"snapshot not found: {tag}"

    args = {
        "--var": [],
        "--destroy": False,
        "--network": False,
        "--skip-neogit": False,
        "--updates": None,
        "--search-updates": "false",
        "--idle": None,
    }
    with (
        patch.multiple(
            cli.vagrant,
            box_exists=lambda _name: True,
            prepare_vagrantfile=_vagrant_dir,
            pool_refresh=lambda **_kwargs: None,
            status=lambda _dir: ("vm", MachineStateEnum.SHUTOFF),
            get_qcow_path=lambda *_args, **_kwargs: Path("/vm.qcow2"),
            snapshot_list=lambda *_args: [QEMUSnapshot(i, tag) for i, tag in enumerate(tags)],
            snapshot_restore=restore,
        ),
        patch.multiple(
            cli,
            capture_neogit=lambda source, name, **_kwargs: commits.append((source, name)),
            disk=lambda path: path,
            create_branch=lambda *_args: None,
        ),
    ):
        cli.capture_os("win10-ts1-1507", args)

    assert commits == [(Path("/vm.qcow2"), "win10-ts1-1507"), (Path("/vm.qcow2"), "KB-1")]

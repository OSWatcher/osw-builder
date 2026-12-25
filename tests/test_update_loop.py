"""Failures in the update phase must stop the run, and must not disturb the commit order."""

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from osw_builder import __main__ as cli
from osw_builder.updates import orchestrator
from osw_builder.updates.core import OSType, Update
from osw_builder.vagrant.vagrant import MachineStateEnum, QEMUSnapshot

UPDATES = [Update(kb, f"KB-{kb}", f"update {kb}", OSType.WINDOWS) for kb in ("1", "2")]
ARGS = {
    "--var": [],
    "--destroy": False,
    "--network": False,
    "--skip-neogit": False,
    "--updates": None,
    "--search-updates": None,
    "--idle": None,
}


class FakeVM:
    """A disk holding a set of installed updates, with snapshots, and the commits made from it."""

    def __init__(self):
        self.disk = []
        self.snapshots = {cli.BUILD_SNAPSHOT.to_raw_tag(): [], cli.IDLE_SNAPSHOT.to_raw_tag(): []}
        self.commits = {}
        self.capture_errors = set()

    def save(self, _dir, tag):
        self.snapshots[tag] = list(self.disk)

    def restore(self, _dir, tag):
        self.disk = list(self.snapshots[tag])

    def list(self, *_args):
        return [QEMUSnapshot(i, tag) for i, tag in enumerate(self.snapshots)]

    def capture(self, _qcow, name, **_kwargs):
        if name in self.capture_errors:
            raise ConnectionError("neo4j down")
        self.commits.setdefault(name, list(self.disk))
        return "hash"


@contextmanager
def _ctxt(*_args, **_kwargs):
    yield Path("/unused")


@pytest.fixture
def vm():
    vm = FakeVM()
    with (
        patch.multiple(
            cli.vagrant,
            box_exists=lambda _name: True,
            prepare_vagrantfile=_ctxt,
            pool_refresh=lambda **_kwargs: None,
            status=lambda _dir: ("vm", MachineStateEnum.SHUTOFF),
            get_qcow_path=lambda *_args, **_kwargs: Path("/unused"),
            up_down_ctxt=_ctxt,
            snapshot_list=vm.list,
            snapshot_save=vm.save,
            snapshot_restore=vm.restore,
        ),
        patch.multiple(
            cli,
            capture_neogit=vm.capture,
            create_branch=lambda *_args: None,
            search_updates=lambda *_args: UPDATES,
            install_update=lambda _dir, _os, update: vm.disk.append(update.name) or True,
        ),
    ):
        yield vm


def capture():
    cli.capture_os("win10-ts1-1507", ARGS)


def test_failed_capture_stops_the_run_and_rerun_keeps_the_order(vm):
    vm.capture_errors = {"KB-1"}
    with pytest.raises(ConnectionError):
        capture()
    assert "KB-2" not in vm.commits

    vm.capture_errors = set()
    with patch.object(cli, "search_updates", lambda *_args: UPDATES[1:]):
        capture()
    assert list(vm.commits)[-2:] == ["KB-1", "KB-2"]
    assert vm.commits["KB-2"] == ["KB-1", "KB-2"]


def test_failed_search_is_reported(vm):
    def search(*_args):
        raise RuntimeError("winrm down")

    with patch.object(cli, "search_updates", search), pytest.raises(RuntimeError, match="winrm down"):
        capture()


@pytest.mark.parametrize("raises", [True, False])
def test_uninstalled_update_leaves_no_trace_in_the_next_one(vm, raises):
    def install(_dir, _os, update):
        if update.name == "KB-1":
            vm.disk.append("half KB-1")
            if raises:
                raise RuntimeError("install failed")
            return False
        vm.disk.append(update.name)
        return True

    with patch.object(cli, "install_update", install):
        if raises:
            with pytest.raises(RuntimeError, match="KB-1"):
                capture()
        else:  # no longer offered by Windows Update: not a failure
            capture()
    assert vm.commits["KB-2"] == ["KB-2"]


@pytest.mark.parametrize("found, expected", [(0, False), (1, None)])
def test_install_update_tells_superseded_from_failed(found, expected):
    facts = {"found_update_count": found, "installed_update_count": 0, "failed_update_count": 0}
    with (
        patch.object(orchestrator, "get_vagrant_connection_info"),
        patch.object(orchestrator, "build_ansible_inventory"),
        patch.object(orchestrator, "run_ansible_playbook", return_value={"status": "successful", "facts": facts}),
    ):
        if expected is None:
            with pytest.raises(RuntimeError, match="KB-1"):
                orchestrator.install_update(Path("/unused"), OSType.WINDOWS, UPDATES[0])
        else:
            assert orchestrator.install_update(Path("/unused"), OSType.WINDOWS, UPDATES[0]) is expected

"""Package histories: the answers of snapshot.debian.org, the order of the versions, and what a run captures."""

import json
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from docopt import docopt

from osw_builder import __main__ as cli
from osw_builder.capture import capture as capture_module
from osw_builder.capture import debian

RECORDED = Path(__file__).parent / "data" / "snapshot.debian.org"
SHA1 = "a2cd24854e4e1865e78cc20f9d88f9658e200d96"


def recorded(name):
    return json.loads((RECORDED / f"{name}.json").read_text())


def test_recorded_listing_is_put_in_version_order():
    versions = debian.list_versions(recorded("anacron"))
    assert len(versions) == 60
    assert versions[0] == "1.0.2-1"
    assert versions[versions.index("2.3-45") :] == [
        *(f"2.3-{revision}" for revision in range(45, 54)),
        "2.3-53.1",
    ]
    assert versions.index("2.3-26") < versions.index("2.3-27~exp1") < versions.index("2.3-27")


def test_recorded_file_is_the_one_of_the_architecture():
    first_seen = datetime(2025, 12, 18, 20, 41, 44, tzinfo=timezone.utc)
    assert debian.first_file(recorded("anacron_2.3-46"), "amd64") == (first_seen, SHA1)
    arm64 = "636da4ff6c41f45ae246434a779faf31770ea50e"
    assert debian.first_file(recorded("anacron_2.3-46"), "arm64") == (first_seen, arm64)


def test_first_publication_wins():
    binfiles = {
        "result": [{"architecture": "amd64", "hash": "a"}, {"architecture": "amd64", "hash": "b"}],
        "fileinfo": {
            "a": [{"first_seen": "20200103T000000Z"}, {"first_seen": "20200102T000000Z"}],
            "b": [{"first_seen": "20200104T000000Z"}],
        },
    }
    assert debian.first_file(binfiles, "amd64") == (datetime(2020, 1, 2, tzinfo=timezone.utc), "a")
    assert debian.first_file({"result": [{"architecture": "i386", "hash": "a"}], "fileinfo": {}}, "amd64") is None


def test_versions_are_ordered_like_dpkg():
    ordered = [
        "1.0~~",
        "1.0~rc1-1",
        "1.0",
        "1.0-1",
        "1.0-1+b1",
        "1.0-1.1",
        "1.0a-1",
        "1.0+dfsg-1",
        "1.0.1-1",
        "1.9-1",
        "1.10-1",
        "5.6.1+really5.4.5-1",
        "1:0.1-1",
    ]
    for older, newer in combinations(ordered, 2):
        assert debian.version_key(older) < debian.version_key(newer), (older, newer)


def test_ubuntu_versions_count_from_the_day_everyone_has_them():
    def entry(version, published, pocket="Release", arch="amd64"):
        return {
            "binary_package_version": version,
            "date_published": published and f"{published}T10:00:00+00:00",
            "pocket": pocket,
            "distro_arch_series_link": f"https://example.com/ubuntu/toys/{arch}",
            "self_link": f"{version} {published}",
        }

    entries = [
        entry("1.0", "2020-01-05", "Updates"),
        entry("1.0", "2020-01-02", "Proposed"),
        entry("1.0", "2020-01-04", "Security"),
        entry("1.0", None, "Updates"),
        entry("1.0", "2019-01-01", arch="arm64"),
        entry("1.1", "2020-02-02", "Proposed"),
        entry("1.2", "2020-02-02", arch="arm64"),
    ]
    assert debian.first_publications(entries, "amd64") == {
        "1.0": (datetime(2020, 1, 4, 10, tzinfo=timezone.utc), "1.0 2020-01-04"),
        "1.1": (datetime(2020, 2, 2, 10, tzinfo=timezone.utc), "1.1 2020-02-02"),
    }


@pytest.fixture
def run():
    """Capture a history of versions 1 to 4, published in the order 1, 2, 4, 3. Returns the captures"""
    dates = {str(version): datetime(2020, 1, day, tzinfo=timezone.utc) for version, day in enumerate((1, 2, 4, 3), 1)}

    def run(captured=(), since=None, missing=(), arch=None, branch="debian-pkg/pkg"):
        neo = MagicMock()
        neo.log.return_value = [SimpleNamespace(name=version, hash=version) for version in captured]
        if not captured:
            neo.log.side_effect = ValueError("no branch")
        listing = {"result": [{"binary_version": version} for version in reversed(dates)]}
        with (
            patch.object(capture_module, "get_neogit", return_value=neo),
            patch.object(debian, "_get", return_value=listing),
            patch.object(debian, "_find_file", lambda _package, v, _arch: None if v in missing else (dates[v], SHA1)),
            patch.object(debian, "open_image", side_effect=lambda image: image),
            patch.object(debian, "capture_neogit") as capture,
            patch.object(debian, "PAUSE", 0),
        ):
            debian.capture_history("pkg", arch, since=since)
        assert {c.kwargs["branch_name"] for c in capture.call_args_list} <= {branch}
        return [(c.args[1], c.kwargs["before"]) for c in capture.call_args_list]

    return run


def test_history_is_captured_in_version_order(run):
    assert run() == [("1", None), ("2", None), ("3", None), ("4", None)]


def test_another_architecture_has_its_own_branch(run):
    assert len(run(arch="arm64", branch="debian-pkg/pkg:arm64")) == 4
    assert len(run(arch="amd64")) == 4


def test_missing_versions_are_inserted_at_their_place(run):
    assert run(captured=["2", "4"]) == [("1", "2"), ("3", "4")]


def test_versions_without_a_file_or_too_old_are_skipped(run):
    assert run(since=datetime(2020, 1, 2, tzinfo=timezone.utc), missing=["2"]) == [("3", None), ("4", None)]


def test_command_line():
    with patch.object(cli, "capture_history") as history:
        cli.main(
            docopt(
                cli.__doc__, ["capture_history", "anacron", "--arch=arm64", "--since=2015-01-01", "--branch=b", "-d"]
            )
        )
    history.assert_called_once_with("anacron", "arm64", "b", datetime(2015, 1, 1, tzinfo=timezone.utc), False)
    # docopt drops an option of "[options]" that another usage line spells out
    assert docopt(cli.__doc__, ["capture_os", "debian-12", "--branch=b", "-d", "--before=c"])["--branch"] == "b"

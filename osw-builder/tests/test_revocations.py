"""The states of the revocation lists, from what their repositories contain"""

import subprocess
from datetime import datetime, timezone

from osw_builder.capture import revocations


def test_dbx_keeps_the_architectures_that_did_not_change():
    states = revocations.dbx_states(
        {
            "DBXUpdate-20210429.x64.bin": b"x64 of 2021",
            "DBXUpdate-20200729.x64.bin": b"x64 of 2020",
            "DBXUpdate-20200729.aa64.bin": b"aa64 of 2020",
            "DBXUpdateSVN-20261020-kek2011.x64.bin": b"svn",
            "DBXUpdate-20210429.x64.metainfo.xml": b"",
            "DBUpdate2024.bin": b"",
        },
        {
            "DBXUpdate-20210429.x64.bin": datetime(2022, 8, 23, tzinfo=timezone.utc),
            "DBXUpdateSVN-20261020-kek2011.x64.bin": datetime(2026, 12, 10, tzinfo=timezone.utc),
        },
    )
    assert [(state.name, state.date) for state in states] == [
        ("dbx-20200729", datetime(2020, 7, 29, tzinfo=timezone.utc)),
        ("dbx-20210429", datetime(2021, 4, 29, tzinfo=timezone.utc)),
        ("dbx-20261020", datetime(2026, 12, 10, tzinfo=timezone.utc)),
    ]
    assert states[0].files == {"dbxupdate_x64.bin": b"x64 of 2020", "dbxupdate_aa64.bin": b"aa64 of 2020"}
    assert states[2].files == {
        "dbxupdate_x64.bin": b"x64 of 2021",
        "dbxupdate_aa64.bin": b"aa64 of 2020",
        "dbxupdate_svn_kek2011.bin": b"svn",
    }


LEVELS = """\
Name: SbatLevel

Initialized, no revocations:

sbat,1,2021030218

To Revoke toys impacted by

* CVE-2022-1

sbat,1,2022052400
toy,2

and shim binaries impacted by

* CVE-2022-2

sbat,1,2022052400
shim,2
toy,2

An additional bug can be revoked by setting:

sbat,1,2023012950
shim,3
toy.debian,4

shim did not
deliver this payload at the time

Revocations for:
 - January 2024 CVEs

sbat,1,2024010900
shim,4
toy.debian,4
"""


def test_sbat_levels_that_shim_delivered():
    states = revocations.sbat_states(LEVELS)
    assert [state.name for state in states] == ["sbat-2021030218", "sbat-2022052400", "sbat-2024010900"]
    assert states[1].files == {"SbatLevel.csv": b"sbat,1,2022052400\nshim,2\ntoy,2\n"}
    assert states[2].files == {"SbatLevel.csv": b"sbat,1,2024010900\nshim,4\ntoy.debian,4\n"}
    assert states[2].date == datetime(2024, 1, 9, tzinfo=timezone.utc)
    assert states[2].description.endswith("Revocations for: - January 2024 CVEs")


def test_newest_information():
    names = ["a/dbx_info_msft_1_14_25.json", "a/dbx_info_msft_10_14_25.json", "a/dbx_info_msft_06_10_25.json"]
    assert revocations.newest_information(names) == "a/dbx_info_msft_10_14_25.json"
    assert revocations.newest_information([*names, "a/dbx_info_msft_latest.json"]) == "a/dbx_info_msft_latest.json"


def test_information_is_followed_when_it_is_renamed(tmp_path):
    directory = tmp_path / revocations.INFORMATION_DIRECTORY
    directory.mkdir(parents=True)

    def git(*args):
        identity = ["-c", "user.name=toys", "-c", "user.email=toys@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", tmp_path, *identity, *args], check=True, stdout=subprocess.DEVNULL)

    def commit(name, content, message):
        (directory / name).write_text(content)
        git("add", "--all")
        git("commit", "-q", "-m", message)

    git("init", "-q")
    commit("dbx_info_msft_1_6_25.csv", "a table", "before JSON")
    commit("dbx_info_msft_1_14_25.json", "first", "Convert to JSON")
    (directory / "dbx_info_msft_1_14_25.json").unlink()
    commit("dbx_info_msft_latest.json", "first", "Rename it")
    commit("dbx_info_msft_latest.json", "second", "Add hashes")
    states = revocations.information_states(tmp_path)
    assert [(state.description, state.files) for state in states] == [
        ("Convert to JSON", {"dbx_info_msft.json": b"first"}),
        ("Add hashes", {"dbx_info_msft.json": b"second"}),
    ]
    assert states[0].name.startswith(f"{states[0].date:%Y-%m-%d}-")
    assert revocations._added(tmp_path).keys() == {
        f"{revocations.INFORMATION_DIRECTORY}/dbx_info_msft_{name}"
        for name in ("1_6_25.csv", "1_14_25.json", "latest.json")
    }

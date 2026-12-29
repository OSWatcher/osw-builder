"""Windows updates: what the index says, which updates are chosen, where the bytes come from, and what a run commits"""

import gzip
import hashlib
import json
from contextlib import nullcontext
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
import yaml
from docopt import docopt
from neo4j.exceptions import ServiceUnavailable

from osw_builder import __main__ as cli
from osw_builder.capture import capture as capture_module
from osw_builder.capture import msu, windows_updates

KERNEL = "Windows/System32/ntoskrnl.exe"
LOADER = "Windows/Boot/EFI/bootmgfw.efi"
LIST = "Windows/System32/CodeIntegrity/driversipolicy.p7b"
PATHS = [KERNEL, LOADER, LIST]
DIRECTORIES = {
    KERNEL: "$(runtime.system32)\\",
    LOADER: "$(runtime.windows)\\Boot\\EFI\\",
    LIST: "$(runtime.system32)\\CodeIntegrity\\",
}


def sha256(content):
    return hashlib.sha256(content.encode()).hexdigest()


def sha1(content):
    return hashlib.sha1(content.encode()).hexdigest()


def entry(path, content, where, machine=0x8664, with_sha1=True):
    """A file in the index. where: the updates that have it, by version, with their date and their build"""
    info = {"size": len(content)}
    if path != LIST:
        info |= {"machineType": machine, "virtualSize": 0x1000, "timestamp": int(sha1(content)[:7], 16)}
    if with_sha1:
        info["sha1"] = sha1(content)
    versions = {}
    for version, update, day, build in where:
        if update == "BASE":
            details = {"sourcePaths": [path.replace("/", "\\")], "windowsVersionInfo": {"releaseDate": day}}
        else:
            name = path.rpartition("/")[2]
            details = {
                "assemblies": {
                    "amd64_a": {
                        "assemblyIdentity": {"processorArchitecture": "amd64"},
                        "attributes": [
                            {"destinationPath": DIRECTORIES[path], "name": name},
                            {"destinationPath": "$(runtime.system32)\\other\\", "name": name},
                        ],
                    }
                },
                "updateInfo": {"releaseDate": day, "releaseVersion": f"10.{build}", "heading": f"Title of {update}"},
            }
        versions.setdefault(version, {})[update] = details
    return {sha256(content): {"fileInfo": info, "windowsVersions": versions}}


# two versions of one line: 1 and 2. KB4 does not have the loader, and KB3 has the second list
FIRST = ("1", "BASE", "2020-01-15", 0)
KB1 = ("1", "KB1", "2020-02-01", 2)
KB2 = ("1", "KB2", "2020-03-01", 3)
KB3 = ("1", "KB3", "2020-03-10", 4)
KB4 = ("2", "KB4", "2020-04-10", 5)
INDEX = {
    "ntoskrnl.exe": entry(KERNEL, "kernel 0", [FIRST, ("2", "BASE", "2020-04-01", 0)])
    | entry(KERNEL, "kernel 1", [KB1])
    | entry(KERNEL, "kernel 2", [KB2, KB3])
    | entry(KERNEL, "kernel 4", [KB4])
    | entry(KERNEL, "kernel x86", [KB4], machine=0x14C),
    "bootmgfw.efi": entry(LOADER, "loader 0", [FIRST]) | entry(LOADER, "loader 1", [KB1, KB2, KB3]),
    # only the second list has no SHA-1
    "driversipolicy.p7b": entry(LIST, "list 0", [FIRST]) | entry(LIST, "list 3", [KB3, KB4], with_sha1=False),
}


@pytest.fixture
def line():
    return windows_updates.read_line(INDEX, ["1", "2"], PATHS)


def shas(files):
    return {path: file.sha256 for path, file in files.items()}


def test_updates_of_a_line(line):
    assert shas(line.first) == {KERNEL: sha256("kernel 0"), LOADER: sha256("loader 0"), LIST: sha256("list 0")}
    assert [update.name for update in line.updates] == ["KB1", "KB2", "KB3", "KB4"]
    # neither the file of another architecture, nor the copy in another directory
    assert shas(line.updates[-1].files) == {KERNEL: sha256("kernel 4"), LIST: sha256("list 3")}
    kernel = line.updates[0].files[KERNEL]
    assert kernel.symbol == f"ntoskrnl.exe/{int(sha1('kernel 1')[:7], 16):08X}1000/ntoskrnl.exe"
    assert line.first[LIST].symbol is None


def test_a_file_that_an_update_does_not_have_is_in_its_last_version(line):
    update, state = list(windows_updates.states(line))[-1]
    assert update.name == "KB4"
    assert shas(state) == {KERNEL: sha256("kernel 4"), LOADER: sha256("loader 1"), LIST: sha256("list 3")}


def test_first_version_comes_before_the_updates_that_are_older_than_its_release():
    """Windows 11 24H2: new computers had it, and its updates, three months before the date of its first version

    The update of the release day only has what changed since the update before it.
    """
    first = ("1", "BASE", "2020-09-30", 0)
    early = [("1", "KB1", "2020-07-30", 1), ("1", "KB2", "2020-09-10", 2)]
    last = ("1", "KB3", "2020-09-30", 3)
    index = {
        "ntoskrnl.exe": entry(KERNEL, "kernel 0", [first])
        | entry(KERNEL, "kernel 1", early)
        | entry(KERNEL, "kernel 3", [last]),
        "driversipolicy.p7b": entry(LIST, "list 0", [first]) | entry(LIST, "list 1", early),
    }
    line = windows_updates.read_line(index, ["1"], PATHS)
    old, new = sha256("list 0"), sha256("list 1")
    assert line.first[LIST].sha256 == old
    assert [(update.name, state[LIST].sha256) for update, state in windows_updates.states(line)] == [
        ("KB1", new),
        ("KB2", new),
        ("KB3", new),
    ]


SECURE_BOOT = "Windows/System32/SecureBootUpdates/"


def test_file_that_an_update_removes_from_a_whole_directory():
    # KB2 does not have the component. KB3 has it without the policy, and KB4 brings another one
    paths = [KERNEL, SECURE_BOOT + "dbx.bin", SECURE_BOOT + "policy.p7b"]
    with patch.dict(DIRECTORIES, {path: "$(runtime.system32)\\SecureBootUpdates\\" for path in paths[1:]}):
        index = {
            "ntoskrnl.exe": entry(KERNEL, "kernel 0", [FIRST]) | entry(KERNEL, "kernel 2", [KB2]),
            "dbx.bin": entry(paths[1], "dbx", [KB1, KB3, KB4]),
            "policy.p7b": entry(paths[2], "policy 1", [KB1]) | entry(paths[2], "policy 4", [KB4]),
        }
    line = windows_updates.read_line(index, ["1", "2"], paths)
    has_policy = [paths[2] in state for _, state in windows_updates.states(line, SECURE_BOOT)]
    assert has_policy == [True, True, False, True]
    assert all(KERNEL in state for _, state in windows_updates.states(line, SECURE_BOOT))
    # the removal has its commit too
    chosen = windows_updates.select(line, date(2020, 1, 1), "quarter", [paths[2]], whole=SECURE_BOOT)
    assert names(chosen) == ["KB1", "KB3", "KB4"]


def names(chosen):
    return [update.name for update, _ in chosen]


def test_first_update_of_each_period_and_first_one_of_each_list(line):
    assert names(windows_updates.select(line, date(2020, 1, 1), "quarter", [LIST])) == ["KB1", "KB3", "KB4"]
    assert names(windows_updates.select(line, date(2020, 1, 1), "month", [LIST])) == ["KB1", "KB2", "KB3", "KB4"]
    # a list that came before is not new
    assert names(windows_updates.select(line, date(2020, 4, 1), "quarter", [LIST])) == ["KB4"]
    assert names(windows_updates.select(line, date(2020, 1, 1), "quarter", [], ["KB2"])) == ["KB1", "KB2", "KB4"]


def test_shipped_catalogue():
    catalogue = yaml.safe_load(windows_updates.CATALOGUE.read_text())
    subsets = {name: set(windows_updates.read_paths(catalogue, name)) for name in windows_updates.SUBSETS}
    assert {name: len(paths) for name, paths in subsets.items()} == {"boot": 9, "core": 13, "all": 41, "secureboot": 18}
    paths = subsets["all"] | subsets["secureboot"]
    # the index has them by name
    assert len({path.rpartition("/")[2].lower() for path in paths}) == 41 + 18
    assert paths.issuperset(catalogue["always"])
    assert {path for path in paths if path.startswith(catalogue["whole"])} == subsets["secureboot"]
    assert all(name.startswith("KB") for name in catalogue["extra"])
    assert isinstance(catalogue["since"], date) and isinstance(catalogue["packages_since"], date)
    assert all(isinstance(build, str) for build in catalogue["lines"])


@pytest.fixture
def run(tmp_path):
    """Capture a line from servers with the given contents. Returns the captures, the requests, and what was raised"""

    def run(symbols=(), packages=(), captured=(), stored=(), error=None, broken=None, free=200, **options):
        requested = []
        captures = []

        def get(url, stream=False):
            requested.append(("ASK" if stream else "GET", url))
            if url.startswith("https://index/"):
                return SimpleNamespace(content=gzip.compress(json.dumps(INDEX[url.rpartition("/")[2]]).encode()))
            address = url.removeprefix("https://symbols/")
            for name, document in INDEX.items():
                for digest, item in document.items():
                    info = item["fileInfo"]
                    if "timestamp" in info and address == f"{name}/{info['timestamp']:08X}1000/{name}":
                        for content in symbols:
                            if sha256(content) == digest or content == f"another copy {digest}":
                                headers = {"Content-Length": str(len(content))}
                                if stream:
                                    return SimpleNamespace(headers=headers, close=lambda: None)
                                return SimpleNamespace(headers=headers, content=content.encode())
            raise requests.HTTPError(response=SimpleNamespace(status_code=404))

        def read_package(package, wanted, bases, _tmp):
            requested.append(("PACKAGE", package.url))
            contents = {sha256(content): content.encode() for content in packages[package.url]}
            return {digest: contents[digest] for digest in wanted if digest in contents}

        def capture_neogit(source, name, **kwargs):
            if error:
                raise error
            if name == broken:
                raise OSError("disk error")
            with source as system:
                files = {
                    path.relative_to(system.root).as_posix(): path.read_text()
                    for path in system.root.rglob("*")
                    if path.is_file()
                }
                captures.append(SimpleNamespace(name=name, files=files, hashes=dict(system.hashes), **kwargs))

        def log(_branch):
            if not captured:
                raise ValueError("no such branch")
            return [SimpleNamespace(name=name, hash=name) for name in captured]

        neo = SimpleNamespace(log=log, is_attached=lambda *_: True, has_object=lambda known: known in map(sha1, stored))
        catalogue = {
            "index": "https://index/{}",
            "symbols": "https://symbols/",
            "catalogue": "https://catalogue/",
            "since": date(2020, 1, 1),
            "packages_since": date(2020, 1, 1),
            "always": [LIST],
            "extra": [],
            "whole": SECURE_BOOT,
            "lines": {"100": {"name": "Toys 1", "versions": [1, 2]}},
            "files": {"boot": [LOADER, LIST], "core": [KERNEL], "all": [], "secureboot": []},
        }
        (tmp_path / "updates.yaml").write_text(yaml.safe_dump(catalogue))
        fails = bool(options.pop("fails", False))
        with (
            patch.object(windows_updates, "CATALOGUE", tmp_path / "updates.yaml"),
            patch.object(windows_updates, "CACHE_DIR", tmp_path / "cache"),
            patch.object(windows_updates, "check_tools"),
            patch.object(windows_updates, "get", get),
            patch.object(
                windows_updates,
                "find_package",
                lambda _, name: msu.Package(name, "", 1) if name in packages else None,
            ),
            patch.object(windows_updates, "download_size", lambda package: 10**9),
            patch.object(windows_updates, "read_package", read_package),
            patch.object(windows_updates, "capture_neogit", capture_neogit),
            patch.object(windows_updates, "get_neogit", return_value=neo),
            patch.object(capture_module, "get_neogit", return_value=neo),
            patch.object(windows_updates.shutil, "disk_usage", lambda _: SimpleNamespace(free=free * 10**9)),
            pytest.raises(BaseException) if fails else nullcontext() as raised,
        ):
            windows_updates.capture_updates("100", **options)
        # neither a package nor a file is left behind
        assert list((tmp_path / "cache").iterdir()) == []
        return captures, [request for request in requested if "index" not in request[1]], raised and raised.value

    return run


ALL = ["kernel 1", "kernel 2", "kernel 4", "loader 1", "list 0", "list 3"]


def test_captures_the_newest_first_with_every_file(run):
    captures, _, _ = run(symbols=ALL[:3], packages={"KB1": ["loader 1"], "KB4": ["list 3"]}, stored=["list 0"])
    assert [(c.name, c.before, c.branch_name) for c in captures] == [
        ("KB4", None, "windows-updates/100"),
        ("KB3", "KB4", "windows-updates/100"),
        ("KB1", "KB3", "windows-updates/100"),
    ]
    assert captures[0].files == {KERNEL: "kernel 4", LOADER: "loader 1", LIST: "list 3"}
    assert captures[0].date == datetime(2020, 4, 10, tzinfo=timezone.utc)
    assert captures[0].desc == "3 files of Toys 1 with Title of KB4. Not the whole system."
    # the bytes are in the object storage already: no need to have them again
    assert captures[2].files == {KERNEL: "kernel 1", LOADER: "loader 1", LIST: ""}
    assert captures[2].hashes == {LIST: sha1("list 0")}
    assert "Known by" not in captures[2].desc


def test_each_file_is_had_once(run):
    _, requested, _ = run(symbols=ALL[:3], packages={"KB3": ["list 3", "loader 1"], "KB4": ["list 3"]})
    # the loader is not on the symbol server, and one package has both files that are missing
    assert [url for method, url in requested if method == "PACKAGE"] == ["KB3"]
    assert len(requested) == len(set(requested))


def test_package_with_a_patch_that_starts_from_an_unknown_file_is_read_once(run):
    captures, requested, _ = run(symbols=ALL[:3], packages={"KB3": ["list 3"]})
    assert [url for method, url in requested if method == "PACKAGE"] == ["KB3"]
    assert all(c.hashes[LOADER] == sha1("loader 1") for c in captures)


def test_file_that_another_line_can_rebuild(tmp_path):
    """The same list came to two lines, and the first version of the first line is not known"""
    entries = entry(LIST, "list", [KB1, ("9", "KB9", "2020-02-02", 1)])
    lines = [windows_updates.read_line({"driversipolicy.p7b": entries}, [version], [LIST]) for version in ("1", "9")]
    requested = []

    def read_package(package, wanted, _versions, _tmp):
        requested.append(package.url)
        return {sha256("list"): b"list"} if package.url == "KB9" else {}

    catalogue = {"catalogue": "", "packages_since": date(2020, 1, 1)}
    got = windows_updates.Bytes(catalogue, lines, tmp_path, "packages", None, lambda _: None, False)
    with (
        patch.object(windows_updates, "find_package", lambda _, name: msu.Package(name, "", 1)),
        patch.object(windows_updates, "read_package", read_package),
    ):
        for update, state in windows_updates.states(lines[0]):
            got.get(update, list(state.values()))
    assert requested == ["KB1", "KB9"]
    assert got.path(lines[0].updates[0].files[LIST]).read_text() == "list"


def test_file_without_bytes_is_committed_by_its_hash(run):
    captures, _, _ = run(symbols=["kernel 1", "another copy " + sha256("kernel 2")], packages={"KB3": ["list 3"]})
    first = captures[-1]
    assert first.files == {KERNEL: "kernel 1", LOADER: "", LIST: ""}
    assert first.hashes == {LOADER: sha1("loader 1"), LIST: sha1("list 0")}
    assert first.desc.endswith(f"Known by their hash only: {LOADER}, {LIST}.")
    # another file at the same address is not taken for it
    assert captures[1].hashes[KERNEL] == sha1("kernel 2")


def test_file_without_bytes_nor_sha1_is_left_out(run):
    captures, _, _ = run(symbols=ALL[:3])
    assert [c.name for c in captures] == ["KB4", "KB3", "KB1"]
    assert captures[0].files == {KERNEL: "kernel 4", LOADER: ""}
    assert captures[0].desc.startswith("2 files of Toys 1")
    assert f"Left out, their SHA-1 is not known: {LIST} (SHA-256 {sha256('list 3')})." in captures[0].desc


def test_update_that_fails_does_not_stop_the_others(run):
    captures, _, error = run(symbols=ALL[:3], packages={"KB3": ["list 3"]}, broken="KB3", fails=True)
    assert [(c.name, c.before) for c in captures] == [("KB4", None), ("KB1", "KB4")]
    assert str(error) == "Not captured: windows-updates/100 KB3"


def test_run_is_resumed(run):
    captures, requested, _ = run(symbols=ALL[:3], packages={"KB3": ALL}, captured=["KB4", "KB1"])
    assert [(c.name, c.before) for c in captures] == [("KB3", "KB4")]
    assert not any("KB4" in url or "KB1" in url for _, url in requested)


def test_captured_update_that_is_not_chosen_keeps_its_place(run):
    captures, _, _ = run(symbols=ALL[:3], packages={"KB3": ALL}, captured=["KB4", "KB2"])
    assert [(c.name, c.before) for c in captures] == [("KB3", "KB4"), ("KB1", "KB2")]


def test_packages_only(run):
    captures, requested, _ = run(symbols=ALL, packages={"KB1": ALL, "KB3": ALL, "KB4": ALL}, source="packages")
    assert {method for method, _ in requested} == {"PACKAGE"}
    assert captures[0].files == {KERNEL: "kernel 4", LOADER: "loader 1", LIST: "list 3"}


def test_given_files(run, tmp_path):
    """The given first versions are also what the first updates have"""
    (tmp_path / "bases" / "1").mkdir(parents=True)
    (tmp_path / "bases" / "1" / "driversipolicy.p7b").write_text("list 0")
    captures, _, _ = run(symbols=ALL[:3], packages={"KB3": ALL}, bases=str(tmp_path / "bases"))
    assert captures[-1].files == {KERNEL: "kernel 1", LOADER: "loader 1", LIST: "list 0"}
    assert captures[-1].hashes == {}


def test_a_subset_has_its_own_branch(run):
    captures, _, _ = run(packages={"KB3": ALL}, subset="boot")
    assert captures[0].branch_name == "windows-updates/100:boot"
    assert captures[0].files == {LOADER: "loader 1", LIST: "list 3"}


def test_stops_when_the_disk_is_full(run):
    captures, requested, error = run(symbols=ALL, free=149, min_free=150, fails=True)
    assert isinstance(error, SystemExit) and "149 GB free" in str(error)
    assert (captures, requested) == ([], [])


def test_database_error_stops_the_run(run):
    _, _, error = run(symbols=ALL, packages={"KB3": ALL}, error=ServiceUnavailable(), fails=True)
    assert isinstance(error, ServiceUnavailable)


def test_dry_run_only_asks(run, capsys):
    captures, requested, _ = run(symbols=ALL[:3], packages={"KB3": ALL}, dry_run=True)
    assert captures == []
    assert {method for method, _ in requested} == {"ASK"}
    output = capsys.readouterr().out
    assert "windows-updates/100: 3 commits, 6 files: symbols 3 (0.00 GB), bases 0 (0.00 GB)" in output
    assert "packages 2 (0.00 GB), hash only 1 (0.00 GB), left out 0" in output
    assert "windows-updates/100: 1 packages to read, 1.0 GB" in output


@pytest.mark.parametrize("option", [{"subset": "most"}, {"step": "day"}, {"source": "mirror"}, {"bases": "/nowhere"}])
def test_invalid_options(option):
    with pytest.raises(ValueError, match="is not"):
        windows_updates.capture_updates(**option)


def test_package_of_the_catalogue():
    url = f"https://download/windows10.0-kb7-{{}}_{'a' * 40}.msu"
    pages = {
        "https://c/Search.aspx?q=KB7": f"<a id='{'0' * 8}-0000-0000-0000-{'0' * 12}_link'>",
        "https://c/DownloadDialog.aspx": f"'{url.format('arm64')}' '{url.format('x64').replace('kb7', 'kb6')}' "
        f"'{url.format('x64')}'",
        "https://c/Search.aspx?q=KB8": "<span id='ctl00_noResultText'>",
        "https://c/Search.aspx?q=KB9": "<p>Come back later",
    }

    def get(url, headers=None, method="GET", data=None):
        return SimpleNamespace(text=pages.get(url), headers={"Content-Length": "5"})

    windows_updates.find_package.cache_clear()
    with patch.object(windows_updates, "get", get), patch.object(windows_updates.time, "sleep") as sleep:
        assert windows_updates.find_package("https://c/", "KB7") == (url.format("x64"), "a" * 40, 5)
        assert windows_updates.find_package("https://c/", "KB8") is None
        # an outage is not an update that the catalogue dropped
        assert not sleep.called
        with pytest.raises(ValueError, match="did not answer about KB9"):
            windows_updates.find_package("https://c/", "KB9")
        assert sleep.call_count == 3


def test_command_line():
    arguments = ["capture_updates", "17763", "--files=boot", "--since=2023-01-01", "--source=packages", "--dry-run"]
    with patch.object(cli, "capture_updates") as capture:
        cli.main(docopt(cli.__doc__, arguments))
    capture.assert_called_once_with(
        "17763",
        subset="boot",
        step="quarter",
        since=datetime(2023, 1, 1, tzinfo=timezone.utc),
        source="packages",
        bases=None,
        min_free=150,
        dry_run=True,
    )

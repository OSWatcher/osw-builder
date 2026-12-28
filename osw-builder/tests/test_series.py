"""Dated builds of the cloud images: which ones are chosen, and what a run captures"""

import hashlib
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml
from docopt import docopt
from neo4j.exceptions import ServiceUnavailable

from osw_builder import __main__ as cli
from osw_builder.capture import remote, series, source
from osw_builder.settings import settings

LISTING = "https://example.com/toys/"
BUILDS = ["20250102", "20250228.1", "20250401-7", "20251231", "20260105", "20260131", "20260201"]
CHOSEN = ["20250102", "20250401-7", "20251231", "20260105", "20260201"]


def test_first_build_of_each_quarter_or_month():
    assert series.choose(reversed(BUILDS)) == ["20250102", "20250401-7", "20251231", "20260105"]
    assert series.choose(BUILDS, monthly=2026) == CHOSEN
    assert series.choose(BUILDS, first="20250228.1") == ["20250228.1", "20250401-7", "20251231", "20260105"]
    # numbers, not text
    assert series.choose(["20250102-1000", "20250102-999"]) == ["20250102-999"]


def test_every_series_is_about_an_image_of_the_catalogue():
    images = {entry["name"] for entry in settings["images"]}
    for image, entry in yaml.safe_load(series.CATALOGUE.read_text()).items():
        assert image in images
        assert entry["listing"].endswith("/")
        assert entry["checksums"] in ("SHA256SUMS", "SHA512SUMS")
        # an unquoted number would not be compared as a build
        assert isinstance(entry.get("first", ""), str)


@pytest.fixture
def run(tmp_path):
    """Capture the series of debian-12 from a server with the BUILDS. Returns the captures, and the images they read"""

    def run(captured=(), incomplete=(), broken=(), error=None, free=200, min_free=150):
        directories = "".join(f'<a href="release-{build}/">{build}</a>' for build in BUILDS)
        pages = {LISTING: f'<a href="../">up</a><a href="release/">last</a><a href="daily/">x</a>{directories}'}
        for build in BUILDS:
            digest = hashlib.sha256(build.encode()).hexdigest()
            pages[f"{LISTING}release-{build}/SHA256SUMS"] = f"{'0' * 64} *toy.img.zip\n{digest} *toy-{build}.img\n"

        def urlopen(url, timeout):
            build = url.rpartition("/")[2].removeprefix("toy-").removesuffix(".img")
            return (tmp_path / "server" / (build if build not in broken else "broken")).open("rb")

        (tmp_path / "server").mkdir()
        for name in [*BUILDS, "broken"]:
            (tmp_path / "server" / name).write_text(name)

        def capture_neogit(system, name, **kwargs):
            if error:
                raise error
            captures.append((name.removeprefix("debian-12-"), system.read_text(), kwargs))

        captures = []
        entry = {"listing": LISTING, "file": "toy-{0}.img", "checksums": "SHA256SUMS", "monthly": 2026}
        (tmp_path / "series.yaml").write_text(yaml.safe_dump({"debian-12": entry}))
        names = [f"debian-12-{build}" for build in captured]
        neo = SimpleNamespace(
            log=lambda _branch: [SimpleNamespace(name=name, hash=name) for name in names],
            is_attached=lambda commit, _manifest: commit.removeprefix("debian-12-") not in incomplete,
        )
        with (
            patch.object(series, "CATALOGUE", tmp_path / "series.yaml"),
            patch.object(series, "CACHE_DIR", tmp_path / "cache"),
            patch.object(remote, "get", lambda url: SimpleNamespace(url=url, text=pages[url])),
            patch.object(series, "get", lambda url: SimpleNamespace(url=url, text=pages[url])),
            patch.object(source, "urlopen", urlopen),
            patch.object(series, "disk", lambda path: path),
            patch.object(series.shutil, "disk_usage", lambda _: SimpleNamespace(free=free * 10**9)),
            patch("osw_builder.capture.capture.get_neogit", return_value=neo),
            patch.object(series, "capture_neogit", capture_neogit),
            nullcontext() if not (broken or error or free < min_free) else pytest.raises(BaseException) as raised,
        ):
            series.capture_series("debian-12", min_free)
        # no image is left behind
        assert list((tmp_path / "cache").iterdir()) == []
        return captures, raised and raised.value

    return run


def test_builds_are_dated_and_put_in_order(run):
    captures, _ = run()
    # what is read is the image of this build
    assert [(build, content) for build, content, _ in captures] == [(build, build) for build in CHOSEN]
    assert captures[1][2] == {
        "branch_name": "cloud-builds/debian-12",
        "unique": True,
        "desc": f"Debian 12 (Bookworm), {LISTING}release-20250401-7/toy-20250401-7.img",
        "before": None,
        "date": datetime(2025, 4, 1, tzinfo=timezone.utc),
    }


def test_run_again_only_captures_what_is_missing(run):
    captures, _ = run(captured=["20250102", "20260105"])
    assert [(build, kwargs["before"]) for build, _, kwargs in captures] == [
        ("20250401-7", "debian-12-20260105"),
        ("20251231", "debian-12-20260105"),
        ("20260201", None),
    ]


def test_run_again_completes_a_build_without_its_privileged_files(run):
    captures, _ = run(captured=CHOSEN, incomplete=["20251231"])
    assert [(build, content) for build, content, _ in captures] == [("20251231", "20251231")]


def test_a_build_that_fails_does_not_stop_the_others(run):
    captures, error = run(broken=["20250401-7"])
    assert [build for build, *_ in captures] == [build for build in CHOSEN if build != "20250401-7"]
    assert isinstance(error, RuntimeError) and str(error) == "Not captured: debian-12-20250401-7"


def test_a_database_error_stops_the_run(run):
    captures, error = run(error=ServiceUnavailable("down"))
    assert captures == [] and isinstance(error, ServiceUnavailable)


def test_a_signal_stops_the_run_even_if_the_cleanup_fails(run):
    error = RuntimeError("the appliance died")
    error.__context__ = OSError("dead mount")
    error.__context__.__context__ = SystemExit(143)
    captures, raised = run(error=error)
    assert captures == [] and isinstance(raised, SystemExit)


def test_a_full_disk_stops_the_run(run):
    captures, error = run(free=149)
    assert captures == []
    assert isinstance(error, SystemExit) and "149 GB free" in str(error)


def test_command_line():
    with patch.object(cli, "capture_series") as capture:
        cli.main(docopt(cli.__doc__, ["capture_series"]))
        cli.main(docopt(cli.__doc__, ["capture_series", "debian-12", "--min-free=20", "-d"]))
    assert [call.args for call in capture.call_args_list] == [(None, 150), ("debian-12", 20)]

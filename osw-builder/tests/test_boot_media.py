"""The EFI files of installation media: the shipped catalogue, and what is read from a server"""

import struct
from datetime import date, datetime, timezone
from pathlib import PurePosixPath
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml

from osw_builder.capture import boot_media, capture, remote

CATALOGUE = dict(boot_media.read_catalogue(yaml.safe_load(boot_media.CATALOGUE.read_text())))


def test_catalogue_is_in_the_order_of_the_releases():
    assert len(CATALOGUE) > 20
    for branch, media in CATALOGUE.items():
        dates = [medium.released for medium in media]
        assert dates == sorted(dates), branch
        assert all("{" not in medium.url and medium.url.endswith((".iso", "/EFI/")) for medium in media), branch
    media = [medium for media in CATALOGUE.values() for medium in media]
    assert len({medium.name for medium in media}) == len({medium.url for medium in media}) == len(media)


def test_version_in_the_url():
    source = {"url": "https://example.com/{0}/toys-{0}.iso", "releases": {"1.0": date(2020, 1, 2)}}
    ((branch, (medium,)),) = boot_media.read_catalogue({"boot-media/toys": {"name": "toys", "sources": [source]}})
    assert branch == "boot-media/toys"
    assert medium == ("toys-1.0", datetime(2020, 1, 2, tzinfo=timezone.utc), "https://example.com/1.0/toys-1.0.iso")
    source["releases"] = {"1.0": "2020-01"}
    with pytest.raises(ValueError, match="not a date"):
        list(boot_media.read_catalogue({"boot-media/toys": {"name": "toys", "sources": [source]}}))


def test_missing_commits_are_inserted_at_their_place():
    neo = MagicMock()
    neo.log.return_value = [SimpleNamespace(name=name, hash=name) for name in ("d", "b")]
    with patch.object(capture, "get_neogit", return_value=neo):
        assert list(capture.missing("branch", ["a", "b", "c", "d", "e"])) == [("a", "b"), ("c", "d"), ("e", None)]
        # the capture of d stopped before its privileged files
        neo.is_attached.side_effect = lambda commit, manifest: (commit, manifest) == ("b", capture.PRIVILEGED)
        assert list(capture.missing("branch", ["a", "b", "d", "e"])) == [("a", "b"), ("d", None), ("e", None)]
        neo.log.side_effect = ValueError("no branch")
        assert list(capture.missing("branch", ["a", "b"])) == [("a", None), ("b", None)]


def test_a_medium_that_cannot_be_had_does_not_stop_the_others():
    def capture_neogit(source, name, **_):
        if name == "centos-7.1.1503":
            raise RuntimeError("no EFI files")
        captured.append(name)

    captured = []
    with (
        patch.object(boot_media, "missing", lambda _, names: ((name, None) for name in names)),
        patch.object(boot_media, "capture_neogit", capture_neogit),
        pytest.raises(RuntimeError, match="Not captured: centos-7.1.1503$"),
    ):
        boot_media.capture_media("boot-media/centos-7")
    assert captured[:2] == ["centos-7.0.1406", "centos-7.2.1511"]


@pytest.fixture
def server():
    """Pages by URL. A value that starts with -> is a redirection"""
    pages = {}

    def get(url, headers=None):
        while pages[url].startswith("->"):
            url = pages[url][2:]
        return SimpleNamespace(url=url, text=pages[url], content=pages[url].encode())

    with patch.object(remote, "get", get):
        yield pages


def test_directory_listing(server, tmp_path):
    server["https://old.example.com/EFI/"] = "->https://example.com/EFI/"
    server[
        "https://example.com/EFI/"
    ] = """
        <a href="../">Parent</a> <a href="?C=M;O=A">Date</a> <a href="/EFI/BOOT/">BOOT/</a>
        <A class="x" HREF='https://example.org/ad.efi'>ad</A>"""
    server[
        "https://example.com/EFI/BOOT/"
    ] = """
        <a href="./BOOTX64.EFI">BOOTX64.EFI</a> <a href="BOOTX64.EFI.mirrorlist">mirrors</a>
        <a href="a%20b.efi">a b.efi</a> <a href="a%20b.efi">icon</a> <a href="..%2F..%2Fout">out</a>"""
    server["https://example.com/EFI/BOOT/BOOTX64.EFI"] = "shim"
    server["https://example.com/EFI/BOOT/a%20b.efi"] = "other"
    server["https://example.com/EFI/BOOT/..%2F..%2Fout"] = "outside"
    remote.download_directory("https://old.example.com/EFI/", tmp_path / "root" / "EFI")
    files = {str(p.relative_to(tmp_path)): p.read_text() for p in tmp_path.rglob("*") if p.is_file()}
    assert files == {"root/EFI/BOOT/BOOTX64.EFI": "shim", "root/EFI/BOOT/a b.efi": "other"}


def iso_entry(name, first, size, directory=False, rock_ridge=b""):
    fields = b"NM" + bytes([5 + len(rock_ridge), 1, 0]) + rock_ridge if rock_ridge else b""
    padding = b"\0" * ((len(name) + 1) % 2)
    entry = struct.pack("<I4xI4x7xB2x4xB", first, size, 2 if directory else 0, len(name)) + name + padding + fields
    return bytes([len(entry) + 2, 0]) + entry


def iso(files):
    """A directory EFI with files, given by their ISO name and their Rock Ridge one"""
    image = bytearray(24 * 2048)
    # sector 16: the volume. 18: the root. 19 and 20: EFI, whose entries take more than one sector
    image[16 * 2048 : 16 * 2048 + 6] = b"\1CD001"
    root = iso_entry(b"\0", 18, 2048, True)
    image[16 * 2048 + 156 : 16 * 2048 + 156 + len(root)] = root
    entries = root + iso_entry(b"\1", 18, 2048, True) + iso_entry(b"EFI", 19, 4096, True) + iso_entry(b"POOL", 99, 1)
    image[18 * 2048 : 18 * 2048 + len(entries)] = entries
    for index, (name, rock_ridge, content) in enumerate(files):
        offset = (19 + index) * 2048
        entry = iso_entry(name, 21 + index, len(content), rock_ridge=rock_ridge)
        image[offset : offset + len(entry)] = entry
        image[(21 + index) * 2048 : (21 + index) * 2048 + len(content)] = content
    return bytes(image)


def test_iso(tmp_path):
    image = iso([(b"BOOTX64.EFI;1", b"", b"shim"), (b"GRUBX64.EFI;1", b"grubx64.efi", b"grub")])
    remote.extract_iso(lambda offset, size: image[offset : offset + size], tmp_path, boot_media._is_efi)
    files = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert files == {"EFI/BOOTX64.EFI": b"shim", "EFI/grubx64.efi": b"grub"}


@pytest.mark.parametrize("name", [b"..", b"../../out", b"/out"])
def test_iso_cannot_write_outside(tmp_path, name):
    image = iso([(b"OUT;1", name, b"outside")])
    with patch.object(remote.Path, "write_bytes") as write:
        remote.extract_iso(
            lambda offset, size: image[offset : offset + size], tmp_path, lambda path: "POOL" != path.name
        )
    write.assert_not_called()


def test_not_an_iso(tmp_path):
    with pytest.raises(ValueError, match="ISO"):
        remote.extract_iso(lambda offset, size: bytes(size), tmp_path, lambda path: True)


def test_ranges_are_read_by_blocks():
    content = bytes(range(256)) * 2048
    requests = []

    def get(url, headers):
        first, last = (int(number) for number in headers["Range"].removeprefix("bytes=").split("-"))
        requests.append((first, last))
        return SimpleNamespace(status_code=206, content=content[first : last + 1])

    with patch.object(remote, "get", get):
        file = remote.RemoteFile("https://example.com/a.iso")
        around = remote.BLOCK - 10
        assert file.read(around, 20) == content[around : around + 20]
        assert file.read(5, 10) == content[5:15]
        assert file.read(7, remote.BLOCK + 1) == content[7 : remote.BLOCK + 8]
    assert requests == [
        (0, remote.BLOCK - 1),
        (remote.BLOCK, 2 * remote.BLOCK - 1),
        (7, remote.BLOCK + 7),
    ]


def test_efi_is_found_whatever_its_case():
    assert boot_media._is_efi(PurePosixPath("efi/boot/bootx64.efi"))
    assert not boot_media._is_efi(PurePosixPath("boot/efi/x"))

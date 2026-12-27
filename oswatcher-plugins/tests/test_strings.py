import struct
from hashlib import sha256
from pathlib import PurePosixPath

import pytest

from plugins.plugins.strings import StringsExtractor
from tests.golden import DATA, FileSource, extract_lines

BINARIES = DATA / "binaries"


def extract(file):
    return list(StringsExtractor().extract(FileSource(file, PurePosixPath("/file"))))


@pytest.mark.parametrize(
    "name, expected",
    [("golden.elf", {"golden string"}), ("golden.dll", {"golden string", "golden wide string"})],
)
def test_strings_of_the_read_only_data(name, expected):
    items = extract(BINARIES / name)
    found = {item.name for item in items}
    assert expected <= found
    # section names and symbols are elsewhere
    assert not found & {".rodata", ".rdata", "visible"}
    assert all(item.props == {"text": item.name} for item in items)
    lines = extract_lines(StringsExtractor(), BINARIES / name, "/file")
    assert lines == extract_lines(StringsExtractor(), BINARIES / name, "/other")


def test_repeated_and_long_strings(tmp_path):
    image = bytearray((BINARIES / "golden.dll").read_bytes())
    long = "x" * 300
    added = b"\0repeated\0repeated\0" + long.encode()
    # in the padding of .rdata, which becomes a part of it with this virtual size
    struct.pack_into("<I", image, image.index(b".rdata\0\0") + 8, 512)
    start = image.index(bytes(len(added) + 1), image.index(b"golden string"))
    image[start : start + len(added)] = added
    (tmp_path / "file").write_bytes(image)
    names = [item.name for item in extract(tmp_path / "file")]
    assert names.count("repeated") == 1
    assert [name for name in names if "xxx" in name] == [f"{'x' * 200}~{sha256(long.encode()).hexdigest()[:8]}"]


def test_other_files_give_nothing(tmp_path):
    (tmp_path / "file").write_bytes(b"#!/bin/sh\necho some string\n")
    assert extract(tmp_path / "file") == []

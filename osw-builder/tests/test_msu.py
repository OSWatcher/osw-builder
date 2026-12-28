"""Update packages: synthetic cabinets, WIM files and patches, read with the programs that read the real ones"""

import hashlib
import shutil
import struct
import subprocess
import zlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from osw_builder.capture import msu

FIRST = b"MZ first version of a toy. " * 200
SECOND = FIRST.replace(b"first", b"later")
THIRD = SECOND + b"and more"
COMPONENT = "amd64_toys_31bf3856ad364e35_10.0.1.2_none_0123456789abcdef"


def needs(*tools):
    absent = [tool for tool in tools if not shutil.which(tool)]
    return pytest.mark.skipif(bool(absent), reason=f"not installed: {', '.join(absent)}")


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def cabinet(files):
    """A cabinet without compression, whose files are in one folder"""
    content = b"".join(files.values())
    entries, offset = b"", 0
    for name, data in files.items():
        entries += struct.pack("<IIHHHH", len(data), offset, 0, 0x21, 0, 0x20) + name.encode() + b"\0"
        offset += len(data)
    blocks = [content[start : start + 32768] for start in range(0, len(content), 32768)]
    stored = b"".join(struct.pack("<IHH", 0, len(block), len(block)) + block for block in blocks)
    data_offset = 36 + 8 + len(entries)
    header = struct.pack(
        "<4sIIIIIBBHHHHH", b"MSCF", 0, data_offset + len(stored), 0, 44, 0, 3, 1, 1, len(files), 0, 0, 0
    )
    return header + struct.pack("<IHH", data_offset, len(blocks), 0) + entries + stored


def patch_of(base, target, tmp_path):
    """A patch as an update stores it, after its CRC-32"""
    for name, content in (("a", base), ("b", target)):
        (tmp_path / name).write_bytes(content)
    subprocess.run(
        ["msdelta", "create", tmp_path / "a", tmp_path / "b", "-o", tmp_path / "patch"], check=True, capture_output=True
    )
    data = (tmp_path / "patch").read_bytes()
    return struct.pack("<I", zlib.crc32(data)) + data


@pytest.fixture
def read(tmp_path):
    """The files that are read from a package, by name. Nothing is left behind"""

    def read(package, wanted, bases=()):
        class File:
            def __init__(self, _url):
                pass

            def read(self, offset, size):
                requested.append(size)
                return package[offset : offset + size]

        requested = []
        (tmp_path / "work").mkdir()
        with (
            patch.object(msu, "RemoteFile", File),
            patch.object(msu, "download", lambda _url, _checksum, path: path.write_bytes(package)),
        ):
            found = msu.read_package(
                msu.Package("https://example.com/kb1.msu", "", 0),
                {sha256(content): name for name, content in wanted.items()},
                SimpleNamespace(
                    exact=lambda files: {sha256(base): base for base in bases if sha256(base) in files},
                    possible=lambda name: bases,
                ),
                tmp_path / "work",
            )
        assert list((tmp_path / "work").iterdir()) == []
        assert all(sha256(content) == digest for digest, content in found.items())
        return {name for name, content in wanted.items() if sha256(content) in found}, requested

    return read


@needs("cabextract", "msdelta")
def test_nested_cabinets_with_patches(read, tmp_path):
    files = {
        f"{COMPONENT}\\f\\Toy.exe": patch_of(FIRST, SECOND, tmp_path),
        f"{COMPONENT}\\r\\toy.exe": patch_of(SECOND, FIRST, tmp_path),
        f"{COMPONENT}\\n\\new.exe": patch_of(b"", THIRD, tmp_path),
        f"{COMPONENT}\\whole.exe": THIRD + b"!",
        f"{COMPONENT}\\n\\data.cab": b"a patch, not a cabinet",
        # another architecture, with another content
        f"wow64_{COMPONENT[6:]}\\n\\new.exe": patch_of(b"", FIRST, tmp_path),
    }
    inner = cabinet({"update.mum": b"<xml/>", "Cab_1_for_KB1.cab": cabinet(files)})
    package = cabinet({"Windows10.0-KB1-x64.cab": inner, "SSU-1-x64.cab": b"not read", "WSUSSCAN.cab": b"not read"})
    wanted = {"toy.exe": SECOND, "new.exe": THIRD, "whole.exe": THIRD + b"!"}
    # only one of the first versions is the right one
    assert read(package, wanted, [THIRD, FIRST])[0] == {"toy.exe", "new.exe", "whole.exe"}
    (tmp_path / "work").rmdir()
    # what cannot be rebuilt is not there
    assert read(package, wanted, [THIRD])[0] == {"new.exe", "whole.exe"}
    (tmp_path / "work").rmdir()
    assert read(package, {"new.exe": FIRST})[0] == set()
    (tmp_path / "work").rmdir()
    # and not a package that was not understood
    with pytest.raises(ValueError, match="none of the files"):
        read(package, {"other.exe": FIRST})


def differential(files):
    """The list of a cabinet: name, member, type of patch, other file that it starts from, content"""
    entries = "".join(
        f'<File id="{number}" name="{COMPONENT}\\{name}"><Hash alg="SHA256" value="{sha256(content)}"/><Delta>'
        f'<Source type="{kind}" name="{member}"/>{f"<Basis file={chr(34)}{basis}{chr(34)}/>" if basis else ""}'
        "</Delta></File>"
        for number, (name, member, kind, basis, content) in files.items()
    )
    return f'<Container xmlns="urn:ContainerIndex"><Files>{entries}</Files></Container>'.encode()


def store_index(offset, size):
    return (
        f'<Container xmlns="urn:ContainerIndex"><Files><File name="{COMPONENT}\\f\\toy.exe"><Delta>'
        f'<Source type="RAW" offset="{offset}" length="{size}"/></Delta></File></Files></Container>'
    ).encode()


@needs("cabextract", "msdelta")
def test_cabinet_with_its_patches_next_to_it(read, tmp_path):
    stored = patch_of(FIRST, SECOND, tmp_path)
    package = cabinet(
        {
            "Windows11.0-KB1-x64.cab": cabinet({"express.psf.cix.xml": store_index(7, len(stored))}),
            "Windows11.0-KB1-x64.psf": b"PSTREAM" + stored,
        }
    )
    assert read(package, {"toy.exe": SECOND}, [FIRST])[0] == {"toy.exe"}


@needs("cabextract", "msdelta")
def test_cabinet_whose_files_are_made_from_each_other(read, tmp_path):
    index = {
        "7": ("toy.exe", "1", "PA30", "9", THIRD),
        "8": ("unrelated.exe", "2", "RAW", None, b"x"),
        "9": ("other.exe", "3", "PA30", "5", SECOND),
        "5": ("first.exe", "4", "RAW", None, FIRST),
    }
    members = {
        "_manifest_.cix.xml": differential(index),
        "1": patch_of(SECOND, THIRD, tmp_path),
        "2": b"x",
        "3": patch_of(FIRST, SECOND, tmp_path),
        "4": FIRST,
    }
    assert read(cabinet({"Windows10.0-KB1-x64.cab": cabinet(members)}), {"toy.exe": THIRD})[0] == {"toy.exe"}
    (tmp_path / "work").rmdir()

    members["4"] = THIRD
    with pytest.raises(ValueError, match="first.exe was not rebuilt"):
        read(cabinet({"Windows10.0-KB1-x64.cab": cabinet(members)}), {"toy.exe": THIRD})


@needs("cabextract")
def test_cabinet_list_that_never_ends(tmp_path, read):
    index = {"1": ("toy.exe", "1", "PA30", "2", THIRD), "2": ("other.exe", "2", "PA30", "1", SECOND)}
    package = cabinet({"_manifest_.cix.xml": differential(index)})
    with pytest.raises(ValueError, match="made from itself"):
        read(package, {"toy.exe": THIRD})


def wim(directory, dest):
    subprocess.run(
        ["wimlib-imagex", "capture", directory, dest, "--compress=none", "--no-acls"], check=True, capture_output=True
    )
    return dest.read_bytes()


@needs("wimlib-imagex", "msdelta")
def test_only_parts_of_a_wim_are_read(read, tmp_path):
    stored = patch_of(FIRST, SECOND, tmp_path)
    store = b"PSTREAM" + bytes(5_000_000) + stored
    for name in ("inner", "outer"):
        (tmp_path / name).mkdir()
    (tmp_path / "inner" / "express.psf.cix.xml").write_bytes(store_index(len(store) - len(stored), len(stored)))
    wim(tmp_path / "inner", tmp_path / "outer" / "Windows11.0-KB1-x64.wim")
    (tmp_path / "outer" / "Windows11.0-KB1-x64.psf").write_bytes(store)
    (tmp_path / "outer" / "SSU-1-x64.cab").write_bytes(b"not read")
    found, requested = read(wim(tmp_path / "outer", tmp_path / "update.msu"), {"toy.exe": SECOND}, [FIRST])
    assert found == {"toy.exe"}
    assert sum(requested) < 100_000


def test_missing_program(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda tool: None if tool == "msdelta" else tool)
    with pytest.raises(RuntimeError, match="msdelta is not installed: see https://github.com"):
        msu.check_tools()
    with pytest.raises(RuntimeError, match="msdelta is not installed"):
        msu.apply(b"PA30", b"")


def test_not_a_cumulative_update():
    with pytest.raises(ValueError, match="Not the package"):
        msu._pair(["Windows11.0-KB1-x64.wim", "SSU-1-x64.cab"])

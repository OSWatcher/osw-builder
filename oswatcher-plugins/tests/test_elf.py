import struct
from pathlib import PurePosixPath

import pytest

from plugins.plugins.elf import ElfExtractor
from tests.golden import DATA, FileSource, extract_lines, golden_lines

GOLDEN = DATA / "binaries" / "golden.elf"


def extract(file):
    return list(ElfExtractor().extract(FileSource(file, PurePosixPath("/usr/lib/golden.elf"))))


def names(item, kind):
    return [child.name for child in item.children if child.kind == kind]


def test_golden_tree():
    lines = extract_lines(ElfExtractor(), GOLDEN, "/usr/lib/golden.elf")
    assert lines == golden_lines("golden.elf.rows")
    assert lines == extract_lines(ElfExtractor(), GOLDEN, "/other/path")


def patch_segment(image, segment_type, new_type, flags):
    (offset,), (count,) = struct.unpack_from("<Q", image, 0x20), struct.unpack_from("<H", image, 0x38)
    for header in range(offset, offset + count * 56, 56):
        if struct.unpack_from("<I", image, header) == (segment_type,):
            struct.pack_into("<II", image, header, new_type, flags)


def patch_tag(image, old, new):
    """Replace a (tag, value) of the dynamic section"""
    old, new = struct.pack("<QQ", *old), struct.pack("<QQ", *new)
    assert image.count(old) == 1
    image[:] = image.replace(old, new)


GNU_STACK, GNU_RELRO = 0x6474E551, 0x6474E552
FLAGS, BIND_NOW, FLAGS_1, NOW = 0x1E, 8, 0x6FFFFFFB, 1


@pytest.mark.parametrize(
    "patch, changes",
    [
        (lambda image: None, {}),
        (lambda image: patch_segment(image, GNU_STACK, GNU_STACK, 7), {"stack": "executable"}),
        (lambda image: patch_segment(image, GNU_STACK, 0, 6), {"stack": "no header"}),
        (lambda image: patch_segment(image, GNU_RELRO, 0, 4), {"relro": "none"}),
        # one of the two flags is enough
        (lambda image: patch_tag(image, (FLAGS, BIND_NOW), (FLAGS, 0)), {}),
        (lambda image: patch_tag(image, (FLAGS_1, NOW), (FLAGS_1, 0)), {}),
        (
            lambda image: (
                patch_tag(image, (FLAGS, BIND_NOW), (FLAGS, 0)),
                patch_tag(image, (FLAGS_1, NOW), (FLAGS_1, 0)),
            ),
            {"relro": "partial"},
        ),
        # DT_DEBUG: only the executables have it
        (lambda image: patch_tag(image, (FLAGS_1, NOW), (21, 0)), {"pie": 1}),
        (lambda image: struct.pack_into("<H", image, 16, 2), {"type": "exec", "pie": 0}),
    ],
    ids=["none", "executable stack", "no stack header", "no relro", "FLAGS_1", "FLAGS", "partial relro", "pie", "exec"],
)
def test_hardening_flags(tmp_path, patch, changes):
    image = bytearray(GOLDEN.read_bytes())
    patch(image)
    (tmp_path / "file").write_bytes(image)
    (expected,), (elf,) = extract(GOLDEN), extract(tmp_path / "file")
    assert elf.props == {**expected.props, **changes}


# mov %fs:0x28,%rax
CANARY_READ = b"\x64\x48\x8b\x04\x25\x28\0\0\0"


def test_canary_and_fortified(tmp_path):
    """Without the symbol, the code tells that there is a canary"""
    image = (
        GOLDEN.read_bytes().replace(b"__stack_chk_fail", b"__stack_chk_none").replace(b"_sprintf_chk", b"_sprintf_abc")
    )
    (tmp_path / "file").write_bytes(image)
    (elf,) = extract(tmp_path / "file")
    assert (elf.props["canary"], elf.props["fortified"]) == (1, 0)
    # the code reads something else, and what is after it does not count
    first = image.index(CANARY_READ)
    image = image.replace(b"\x25\x28\0\0\0", b"\x25\x30\0\0\0") + CANARY_READ
    (tmp_path / "file").write_bytes(image)
    (elf,) = extract(tmp_path / "file")
    assert elf.props["canary"] == 0
    offset = CANARY_READ[4:]
    for code, canary in (
        # mov %rax,0x28(%rbx) and mov %rax,0x28(%rsp): it goes to another thread, and to the stack
        (CANARY_READ + b"\x48\x89\x43\x28", 0),
        (CANARY_READ + b"\x48\x89\x44\x24\x28", 1),
        # mov %rax,%fs:0x28 and movq $0,%fs:0x28 set it
        (b"\x64\x48\x89\x04" + offset, 0),
        (b"\x64\x48\xc7\x04" + offset + bytes(4), 0),
        # sub %fs:0x28,%rdx checks it, also when something else set it before
        (b"\x64\x48\x2b\x14" + offset, 1),
        (b"\x64\x48\x89\x04" + offset + b"\x64\x48\x2b\x14" + offset, 1),
    ):
        (tmp_path / "file").write_bytes(image[:first] + code + image[first + len(code) :])
        (elf,) = extract(tmp_path / "file")
        assert elf.props["canary"] == canary, code.hex()


@pytest.mark.parametrize(
    "path, rust",
    [
        (b"/usr/src/rustc-1.85.0/library/std/src/panicking.rs", 1),
        (b"/rustc/90b35a6239c3d8bdabc530a6a0816f7ff89a0aaf/library/core/src/str/mod.rs", 1),
        (b"/builddir/build/BUILD/rustc-1.35.0-src/src/libcore/result.rs", 1),
        # a program that knows about Rust
        (b"RUST_BACKTRACE rust_eh_personality /usr/bin/rustc", 0),
    ],
)
def test_rust_binary(tmp_path, path, rust):
    (tmp_path / "file").write_bytes(GOLDEN.read_bytes() + path)
    (elf,) = extract(tmp_path / "file")
    assert elf.props["rust"] == rust


def test_fortifiable_imports(tmp_path):
    """The ones that have a checked variant, with it or not: puts has none"""
    (golden,) = extract(GOLDEN)
    assert (golden.props["fortified"], golden.props["fortifiable"]) == (1, 0)
    image = GOLDEN.read_bytes().replace(b"\0optional\0", b"\0snprintf\0").replace(b"\0puts\0", b"\0gets\0")
    (tmp_path / "file").write_bytes(image)
    (elf,) = extract(tmp_path / "file")
    assert (elf.props["fortified"], elf.props["fortifiable"]) == (1, 2)


@pytest.mark.parametrize("note_type, name, go", [(3, b"GNU", 0), (4, b"Go", 1), (4, b"GNU", 0), (0x100, b"GA\xfe", 0)])
def test_go_binary(tmp_path, note_type, name, go):
    """Its build ID is in a note of its own, that a binary without section headers still has"""
    image = bytearray(GOLDEN.read_bytes())
    build_id = struct.pack("<3I4s", 4, 20, 3, b"GNU")
    assert image.count(build_id) == 1
    image = image.replace(build_id, struct.pack("<3I4s", 4, 20, note_type, name))
    struct.pack_into("<Q", image, 0x28, 0)
    struct.pack_into("<HH", image, 0x3C, 0, 0)
    (tmp_path / "file").write_bytes(image)
    (elf,) = extract(tmp_path / "file")
    assert elf.props["go"] == go


def test_relocatable_objects_give_nothing(tmp_path):
    image = bytearray(GOLDEN.read_bytes())
    struct.pack_into("<H", image, 16, 1)
    (tmp_path / "file").write_bytes(image)
    assert extract(tmp_path / "file") == []


def test_binary_without_section_headers(tmp_path):
    """The symbols are found with the dynamic entries"""
    image = bytearray(GOLDEN.read_bytes())
    # e_shoff, then e_shnum and e_shstrndx
    struct.pack_into("<Q", image, 0x28, 0)
    struct.pack_into("<HH", image, 0x3C, 0, 0)
    (tmp_path / "file").write_bytes(image)
    (expected,), (elf,) = extract(GOLDEN), extract(tmp_path / "file")
    for kind in ("ElfNeeded", "ElfImport", "ElfExport"):
        assert names(elf, kind) == names(expected, kind) != []
    assert names(elf, "ElfSection") == []
    assert "text_size" not in elf.props and "bss_size" not in elf.props
    assert elf.props["init_array"] == expected.props["init_array"] == 1


def test_text_that_is_not_utf8_and_unknown_machine(tmp_path):
    image = GOLDEN.read_bytes().replace(b"/opt/golden", b"/opt/g\xffld\xffn").replace(b"\0puts\0", b"\0p\xffts\0")
    image = bytearray(image)
    struct.pack_into("<H", image, 18, 0xFEFE)
    (tmp_path / "file").write_bytes(image)
    (elf,) = extract(tmp_path / "file")
    assert elf.props["runpath"] == "/opt/g\ufffdld\ufffdn"
    assert elf.props["machine"] == "0xfefe"
    assert "p\ufffdts@GLIBC_2.2.5" in names(elf, "ElfImport")


@pytest.mark.parametrize(
    "content",
    [b"", b"#!/bin/sh\n", b"\x7fELF", b"\x7fELF\x02\x01\x01" + b"\xff" * 200, b"MZ" + bytes(100)],
    ids=["empty", "script", "magic", "damaged", "PE"],
)
def test_other_files_give_nothing(tmp_path, content):
    (tmp_path / "file").write_bytes(content)
    assert extract(tmp_path / "file") == []

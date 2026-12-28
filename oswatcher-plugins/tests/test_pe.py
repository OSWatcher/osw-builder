import hashlib
import struct
from pathlib import PurePosixPath

import pytest

from plugins.plugins.pe import PeExtractor
from tests.golden import DATA, FileSource, extract_lines, golden_lines
from tests.test_secure_boot import authenticode, certificate, sign, signature, tbs_certificate

GOLDEN = DATA / "binaries" / "golden.dll"
# offsets in golden.dll, a PE32+
PE_HEADER = 0x80
DLL_CHARACTERISTICS = PE_HEADER + 24 + 70
DATA_DIRECTORIES = PE_HEADER + 24 + 112


def extract(file):
    return list(PeExtractor().extract(FileSource(file, PurePosixPath("/Windows/golden.dll"))))


def test_golden_tree():
    lines = extract_lines(PeExtractor(), GOLDEN, "/Windows/golden.dll")
    assert lines == golden_lines("golden.dll.rows")
    assert lines == extract_lines(PeExtractor(), GOLDEN, "/other/path")


@pytest.mark.parametrize(
    "flags, names",
    [
        (0x0020, {"high_entropy_va"}),
        (0x0040, {"dynamic_base"}),
        (0x0080, {"force_integrity"}),
        (0x0100, {"nx_compat"}),
        (0x0400, {"no_seh"}),
        (0x1000, {"appcontainer"}),
        # Control Flow Guard needs ASLR
        (0x4000, set()),
        (0x4040, {"dynamic_base", "guard_cf"}),
    ],
)
def test_flags_of_the_header(tmp_path, flags, names):
    image = bytearray(GOLDEN.read_bytes())
    struct.pack_into("<H", image, DLL_CHARACTERISTICS, flags)
    (tmp_path / "file").write_bytes(image)
    (pe,) = extract(tmp_path / "file")
    all_names = (
        "high_entropy_va",
        "dynamic_base",
        "force_integrity",
        "nx_compat",
        "no_seh",
        "appcontainer",
        "guard_cf",
    )
    assert {name for name in all_names if pe.props[name]} == names


def test_what_only_microsoft_tools_write(tmp_path):
    """Load configuration, CET and rich header"""
    image = bytearray(GOLDEN.read_bytes())
    # the load configuration, in the padding of .rdata
    section = image.index(b".rdata\0\0")
    struct.pack_into("<I", image, section + 8, 512)
    (rva, _, offset) = struct.unpack_from("<III", image, section + 12)
    config = bytearray(148)
    struct.pack_into("<I", config, 0, len(config))
    struct.pack_into("<Q", config, 88, 0x1C22F2000)
    struct.pack_into("<I", config, 144, 0x10500)
    image[offset + 256 : offset + 256 + len(config)] = config
    struct.pack_into("<II", image, DATA_DIRECTORIES + 10 * 8, rva + 256, len(config))
    # the debug entry of the PDB becomes one of extended characteristics
    codeview = image.index(b"RSDS")
    entry = image.index(struct.pack("<I", codeview)) - 24
    struct.pack_into("<I", image, entry + 12, 20)
    struct.pack_into("<I", image, codeview, 1)
    # the rich header, in the place of the DOS program
    key = 0x12345678
    values = [int.from_bytes(b"DanS", "little"), 0, 0, 0, 260 << 16 | 27412, 3, 261 << 16 | 27412, 5]
    struct.pack_into("<8I4sI", image, 0x40, *(value ^ key for value in values), b"Rich", key)
    (tmp_path / "file").write_bytes(image)
    (pe,) = extract(tmp_path / "file")
    assert (pe.props["gs"], pe.props["guard_flags"], pe.props["cet_compat"]) == (1, "0x10500", 1)
    assert (pe.props["xfg"], pe.props["ehcont"], pe.props["reproducible"]) == (0, 0, 0)
    assert "pdb_name" not in pe.props
    assert {child.name: child.props for child in pe.children if child.kind == "PeRichEntry"} == {
        "260.27412": {"product": 260, "build": 27412, "count": 3},
        "261.27412": {"product": 261, "build": 27412, "count": 5},
    }

    # the guard flags, one by one, and the debug entry of a reproducible build
    struct.pack_into("<I", image, entry + 12, 16)
    for flags, names in ((0x800000, (1, 0)), (0x400000, (0, 1))):
        struct.pack_into("<I", image, offset + 256 + 144, flags)
        (tmp_path / "file").write_bytes(image)
        (pe,) = extract(tmp_path / "file")
        assert (pe.props["xfg"], pe.props["ehcont"]) == names
        assert (pe.props["reproducible"], pe.props["cet_compat"]) == (1, 0)


def test_managed(tmp_path):
    image = bytearray(GOLDEN.read_bytes())
    assert extract(GOLDEN)[0].props["managed"] == 0
    struct.pack_into("<II", image, DATA_DIRECTORIES + 14 * 8, 0x1000, 72)
    (tmp_path / "file").write_bytes(image)
    assert extract(tmp_path / "file")[0].props["managed"] == 1


@pytest.mark.parametrize(
    "path, rust",
    [
        (rb"library\core\src\fmt\mod.rs", 1),
        (rb"D:\os\rust.tools\lib\rustlib\src\rust\library\alloc\src\vec\mod.rs", 1),
        (rb"/rustc/" + b"0a" * 20 + rb"\vendor\demangle\src\lib.rs", 1),
        (rb"/rustc/" + b"0a" * 20 + rb"/src/libcore/slice/mod.rs", 1),
        (rb"D:\toys\library\core\src\toy.cpp", 0),
        (rb"looks for /rustc/ in a path", 0),
    ],
)
def test_rust(tmp_path, path, rust):
    (tmp_path / "file").write_bytes(GOLDEN.read_bytes() + path + b"\0")
    assert extract(tmp_path / "file")[0].props["rust"] == rust


def test_authenticode_hash_does_not_depend_on_the_signature(tmp_path):
    image = GOLDEN.read_bytes()
    image += bytes(-len(image) % 8)
    expected = {f"authenticode_{name}": authenticode(image, name).hex() for name in ("sha1", "sha256")}
    signed = bytearray(image + struct.pack("<IHH", 16, 0x200, 2) + bytes(8))
    struct.pack_into("<II", signed, DATA_DIRECTORIES + 4 * 8, len(image), 16)
    for content in (image, signed):
        (tmp_path / "file").write_bytes(content)
        (pe,) = extract(tmp_path / "file")
        assert {name: pe.props[name] for name in expected} == expected


def test_exports_keep_their_name_when_forwarded():
    (pe,) = extract(GOLDEN)
    assert {child.name: child.props for child in pe.children if child.kind == "PeExport"} == {
        "visible": {"function": "visible", "ordinal": 5},
        "alias": {"function": "alias", "ordinal": 6},
        "#7": {"function": "#7", "ordinal": 7},
        "heap": {"function": "heap", "ordinal": 9, "forwarder": "NTDLL.RtlAllocateHeap"},
    }


def test_damaged_export_table(tmp_path):
    image = bytearray(GOLDEN.read_bytes())
    # the name of the module, in the string table of the exports, follows the arrays
    table = image.index(struct.pack("<II", 5, 5))
    struct.pack_into("<I", image, table + 4, 0xFFFFFFFF)
    (tmp_path / "file").write_bytes(image)
    (pe,) = extract(tmp_path / "file")
    assert [child for child in pe.children if child.kind == "PeExport"] == []
    assert pe.props["dll"] == 1


def test_pdb_name_that_is_not_utf8_and_unknown_machine(tmp_path):
    image = bytearray(GOLDEN.read_bytes().replace(b"golden.pdb", b"g\xfflden.pdb"))
    struct.pack_into("<H", image, PE_HEADER + 4, 0x5064)
    (tmp_path / "file").write_bytes(image)
    (pe,) = extract(tmp_path / "file")
    assert pe.props["pdb_name"] == "g\ufffdlden.pdb"
    assert pe.props["machine"] == "0x5064"


def test_signature_that_lief_cannot_read(tmp_path):
    image = bytearray(GOLDEN.read_bytes())
    signature = struct.pack("<IHH", 16, 0x200, 2) + bytes(8)
    struct.pack_into("<II", image, DATA_DIRECTORIES + 4 * 8, len(image), len(signature))
    (tmp_path / "file").write_bytes(image + signature)
    (pe,) = extract(tmp_path / "file")
    assert pe.props["signed"] == 1
    assert "signer" not in pe.props
    assert [child for child in pe.children if child.kind == "PeSigner"] == []


def test_signers(tmp_path):
    """Everything that a rule of a code integrity policy tests is in one node"""
    image = GOLDEN.read_bytes()
    image += bytes(-len(image) % 8)
    sha384 = "2a864886f70d01010c"
    code_signing, driver = "2b06010505070303", "2b0601040182370a0306"
    nested = signature(
        authenticode(image), "Microsoft", "CA 2023", serial=2, ekus=(code_signing, driver), oem="Toys Ltd"
    )
    others = (
        certificate("Root", "Root", 9, sha384),
        certificate("Clock", "Clock CA", 3),
        certificate("Clock CA", "Root", 4),
    )
    outer = signature(
        authenticode(image, "sha1"), "Toys", "CA 2011", "2b0e03021a", ekus=(code_signing,), others=others, nested=nested
    )
    (tmp_path / "file").write_bytes(sign(image, outer))
    (pe,) = extract(tmp_path / "file")
    assert (pe.props["signer"], pe.props["issuer"]) == ("O=Toys, CN=Toys", "O=Toys, CN=CA 2011")
    toys = {"publisher": "Toys", "ekus": "1.3.6.1.5.5.7.3.3"}
    microsoft = {
        "publisher": "Microsoft",
        "oem": "Toys Ltd",
        "ekus": "1.3.6.1.5.5.7.3.3, 1.3.6.1.4.1.311.10.3.6",
    }

    def tbs(*args, digest="sha256", **kwargs):
        return hashlib.new(digest, tbs_certificate(*args, **kwargs)).hexdigest()

    # without the certificates of the timestamp
    assert {child.name: child.props for child in pe.children if child.kind == "PeSigner"} == {
        "Toys": {
            "subject": "Toys",
            "issuer": "CA 2011",
            "role": "signer",
            "tbs_hash": tbs("Toys", "CA 2011", ekus=(code_signing,)),
            **toys,
        },
        "CA 2011": {
            "subject": "CA 2011",
            "issuer": "Root",
            "role": "chain",
            "tbs_hash": tbs("CA 2011", "Root", 7),
            **toys,
        },
        "Root": {
            "subject": "Root",
            "issuer": "Root",
            "role": "chain",
            "tbs_hash": tbs("Root", "Root", 9, sha384, digest="sha384"),
            **toys,
        },
        "Microsoft": {
            "subject": "Microsoft",
            "issuer": "CA 2023",
            "role": "signer",
            "tbs_hash": tbs("Microsoft", "CA 2023", 2, ekus=(code_signing, driver)),
            **microsoft,
        },
        "CA 2023": {
            "subject": "CA 2023",
            "issuer": "Root",
            "role": "chain",
            "tbs_hash": tbs("CA 2023", "Root", 7),
            **microsoft,
        },
    }


def test_pdb_2(tmp_path):
    image = bytearray(GOLDEN.read_bytes())
    start = image.index(b"RSDS")
    image[start : start + 24 + 11] = b"NB10" + bytes(12) + b"old.pdb".ljust(19, b"\0")
    (tmp_path / "file").write_bytes(image)
    (pe,) = extract(tmp_path / "file")
    assert pe.props["pdb_name"] == "old.pdb"


def test_without_code(tmp_path):
    """Like a .mui: no section is executable"""
    image = GOLDEN.read_bytes().replace(struct.pack("<I", 0x60000020), struct.pack("<I", 0x40000040))
    (tmp_path / "file").write_bytes(image)
    assert extract(tmp_path / "file") == []


@pytest.mark.parametrize(
    "content",
    [b"", b"MZ" + bytes(100), GOLDEN.read_bytes()[:0x90], b"\x7fELF" + bytes(100)],
    ids=["empty", "DOS", "truncated", "ELF"],
)
def test_other_files_give_nothing(tmp_path, content):
    (tmp_path / "file").write_bytes(content)
    assert extract(tmp_path / "file") == []

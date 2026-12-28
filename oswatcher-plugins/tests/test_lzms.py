"""Decompression of the files of the component store

data/lzms.dcs is `CONTENT`, made here, that wimlib 1.14.4 compressed: one block for each half.
"""

import struct
from hashlib import sha256

import pytest

from plugins.lzms import DCS, decompress, read_dcs
from tests.golden import DATA
from tests.test_cipolicy import DENY, KERNEL, children, extract, group, numbers, policy, rule, scenario, text

__all__ = ["extract"]
COMPRESSED = (DATA / "lzms.dcs").read_bytes()


def noise(count):
    return b"".join(sha256(bytes([index])).digest() for index in range(count))


def a_policy():
    rules = [rule(DENY, digest=sha256(bytes([index])).digest()) for index in range(60)]
    settings = numbers(1) + text("PolicyInfo") + text("Information") + text("Name") + numbers(3) + text("Toys")
    return policy(rules, scenarios=(scenario(KERNEL, group(rules=range(60))),), settings=settings)


def binary():
    # few enough different bytes to be compressed, one by one
    letters = bytes(byte & 0x3F for byte in noise(80))
    tables = b"".join(struct.pack("<I", 1000 + 7 * index) + struct.pack("<H", 3 * index) for index in range(300))
    code = bytearray()
    calls = (b"\xe8", b"\x48\x8b\x05", b"\x4c\x8d\x0d", b"\xff\x15", b"\xf0\x83\x05", b"\xe9", b"\x48\x01\x02")
    for index in range(210):
        call = calls[index % 7]
        # to the same addresses
        code += call + struct.pack("<i", 0x9000 + index % 3 * 64 - len(code)) + bytes([index])
    return letters + tables + code + letters[:700] + b"\0" * 3000 + noise(4) + tables[4:]


CONTENT = a_policy(), binary()


def test_content():
    assert read_dcs(COMPRESSED) == b"".join(CONTENT)


def test_policy_in_a_compressed_file(extract):  # noqa: F811
    (size,) = struct.unpack_from("<I", COMPRESSED, 12)
    data = DCS + struct.pack("<II", 1, len(CONTENT[0])) + COMPRESSED[12 : 16 + size]
    (item,) = extract(data, "/Windows/WinSxS/amd64_hvsi-manager/SIPolicy.p7b")
    assert (item.props["name"], len(children(item, "CiFileRule"))) == ("Toys", 60)


@pytest.mark.parametrize(
    "data",
    [
        COMPRESSED[:-2],
        COMPRESSED + b"\0\0",
        COMPRESSED[:8] + b"\0\0" + COMPRESSED[10:],
        # the size of the first block
        COMPRESSED[:16] + b"\xff\xff\xff\xff" + COMPRESSED[20:],
        DCS + struct.pack("<IIII", 1, 64, 12, 64) + bytes(8),
    ],
    ids=["truncated", "longer", "total size", "block size", "zeros"],
)
def test_damaged_file(data):
    with pytest.raises(ValueError):
        read_dcs(data)


def test_not_enough_data():
    with pytest.raises(ValueError):
        decompress(b"\1", 10)

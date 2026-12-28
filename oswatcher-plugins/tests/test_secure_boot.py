"""Boot images and revocation lists, made here: no file of a distribution or of Microsoft"""

import hashlib
import json
import struct
from pathlib import PurePosixPath
from uuid import UUID, uuid4

import pytest
from neogit.resource import Select

from plugins.plugins.bootimage import BootImageExtractor
from plugins.plugins.cipolicy import CiPolicyExtractor
from plugins.plugins.pe import PeExtractor
from plugins.plugins.revocation import RevocationExtractor
from plugins.secure_boot import CERT_SHA256, CERT_X509
from tests.golden import FileSource, extract_lines

OWNER = uuid4()
# as Microsoft writes it, not as the extractor does
SVN_OWNER = UUID("9d132b6c-59d5-4388-ab1c-185cfcb2eb92")
BOOT_IMAGES = BootImageExtractor(Select())


def der(tag, *parts):
    content = b"".join(parts)
    size = len(content)
    header = bytes([size]) if size < 0x80 else b"\x82" + size.to_bytes(2, "big")
    return bytes([tag]) + header + content


def seq(*parts):
    return der(0x30, *parts)


def oid(text):
    return der(6, bytes.fromhex(text))


def name(common_name):
    """An organisation, then a common name"""
    return seq(
        der(0x31, seq(oid("55040a"), der(0x0C, b"Toys"))),
        der(0x31, seq(oid("550403"), der(0x0C, common_name.encode()))),
    )


SHA256_WITH_RSA = "2a864886f70d01010b"


def tbs_certificate(subject, issuer, serial=1, algorithm=SHA256_WITH_RSA, ekus=()):
    """The signed part, with a key that is only a number"""
    validity = seq(der(0x17, b"200131000000Z"), der(0x18, b"20510102000000Z"))
    key = seq(der(2, b"\0\xc1" + b"\x55" * 126 + b"\x01"), der(2, b"\1\0\1"))
    public_key = seq(seq(oid("2a864886f70d010101"), der(5)), der(3, b"\0" + key))
    fields = [der(2, bytes([serial])), seq(oid(algorithm), der(5)), name(issuer), validity, name(subject), public_key]
    if ekus:
        # a critical extension, and the one of the usages
        others = seq(oid("551d0f"), der(1, b"\xff"), der(4, der(3, b"\7\x80")))
        fields.append(der(0xA3, seq(others, seq(oid("551d25"), der(4, seq(*(oid(usage) for usage in ekus)))))))
    return seq(der(0xA0, der(2, b"\2")), *fields)


def certificate(subject, issuer, serial=1, algorithm=SHA256_WITH_RSA, ekus=()):
    signed = tbs_certificate(subject, issuer, serial, algorithm, ekus)
    return seq(signed, seq(oid(algorithm), der(5)), der(3, bytes(129)))


def signature(
    digest, subject, issuer, algorithm="608648016503040201", serial=1, ekus=(), others=(), oem="", nested=b""
):
    """PKCS #7, whose encrypted digest is false: nobody checks it here"""
    data_type = seq(oid("2b06010401823702010f"), seq(der(3, b"\0"), der(0xA0, der(0xA2, der(0x80, b"")))))
    digest_algorithm = seq(oid(algorithm), der(5))
    indirect_data = seq(data_type, seq(digest_algorithm, der(4, digest)))
    content = seq(oid("2b060104018237020104"), der(0xA0, indirect_data))
    certificates = der(0xA0, certificate(issuer, "Root", 7), certificate(subject, issuer, serial, ekus=ekus), *others)
    signed_attributes = [
        seq(oid("2a864886f70d010903"), der(0x31, oid("2b060104018237020104"))),
        seq(oid("2a864886f70d010904"), der(0x31, der(4, bytes(len(digest))))),
    ]
    if oem:
        opus = seq(der(0xA0, der(0x80, oem.encode("utf-16-be"))))
        signed_attributes.append(seq(oid("2b06010401823702010c"), der(0x31, opus)))
    information = [der(2, b"\1"), seq(name(issuer), der(2, bytes([serial]))), digest_algorithm]
    information += [der(0xA0, *signed_attributes), seq(oid("2a864886f70d010101"), der(5)), der(4, bytes(128))]
    if nested:
        information.append(der(0xA1, seq(oid("2b060104018237020401"), der(0x31, nested))))
    signers = der(0x31, seq(*information))
    signed_data = seq(der(2, b"\1"), der(0x31, digest_algorithm), content, certificates, signers)
    return seq(oid("2a864886f70d010702"), der(0xA0, signed_data))


def pe(sections, subsystem=10, long_names=True, gap=b""):
    """A PE32+ file without a signature. The long names of the sections are in a table, or cut. The gap follows each"""
    names = bytearray(4)
    headers, contents = b"", b""
    start = 0x400
    for section, content in sections.items():
        field = section
        if len(section) > 8 and long_names:
            field = f"/{len(names)}".encode()
            names += section + b"\0"
        raw = content.ljust(-(-len(content) // 512) * 512, b"\0")
        headers += struct.pack("<8s4I16x", field[:8], len(content), 0x1000, len(raw), start + len(contents))
        contents += raw + gap
    symbols = start + len(contents)
    optional = bytearray(240)
    struct.pack_into("<H", optional, 0, 0x20B)
    struct.pack_into("<I", optional, 60, 0x400)
    struct.pack_into("<I", optional, 64, 0xDEAD)
    struct.pack_into("<H", optional, 68, subsystem)
    struct.pack_into("<I", optional, 108, 16)
    coff = struct.pack("<HHIIIHH", 0x8664, len(sections), 0, symbols if long_names else 0, 0, len(optional), 0)
    image = b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x80)
    image = (image.ljust(0x80, b"\0") + b"PE\0\0" + coff + optional + headers).ljust(start, b"\0") + contents
    image += names if long_names else b""
    return image.ljust(-(-len(image) // 8) * 8, b"\0")


def authenticode(image, algorithm="sha256"):
    """Written without the code under test: the checksum and the entry of the certificate table are left out"""
    checksum = 0x80 + 24 + 64
    table = 0x80 + 24 + 112 + 32
    return hashlib.new(algorithm, image[:checksum] + image[checksum + 4 : table] + image[table + 8 :]).digest()


def sign(image, *signatures):
    table = b""
    for document in signatures:
        entry = struct.pack("<IHH", 8 + len(document), 0x200, 2) + document
        table += entry.ljust(-(-len(entry) // 8) * 8, b"\0")
    signed = bytearray(image + table)
    struct.pack_into("<II", signed, 0x80 + 24 + 112 + 32, len(image), len(table))
    # signing also changes the checksum
    struct.pack_into("<I", signed, 0x80 + 24 + 64, 0xBEEF)
    return bytes(signed)


def signature_list(kind, *contents, owner=OWNER, extra=b""):
    entries = b"".join(owner.bytes_le + content for content in contents) + extra
    header = struct.pack("<III", 28 + len(entries), 0, 16 + len(contents[0]))
    return kind.bytes_le + header + entries


def vendor_section(allowed, denied):
    return struct.pack("<4I", len(allowed), len(denied), 16, 16 + len(allowed)) + allowed + denied


def resources(name, content, address=0x1000):
    """The section .rsrc: another resource first, then one of type RCDATA in two languages"""

    def directory(*entries):
        named = sum(bool(key >> 31) for key, _ in entries)
        return struct.pack("<12xHH", named, len(entries) - named) + b"".join(struct.pack("<II", *e) for e in entries)

    # 24 bytes with an entry, 32 with two
    types, others, names, languages, leaves = 0, 32, 56, 80, 112
    label = leaves + 32
    data = label + 2 + 2 * len(name)
    down = 1 << 31
    return b"".join(
        (
            directory((3, down | others), (10, down | names)),
            directory((1, leaves + 16)),
            directory((down | label, down | languages)),
            directory((1033, leaves), (1036, leaves + 16)),
            struct.pack("<4I", address + data, len(content), 0, 0),
            struct.pack("<4I", address + types, 1, 0, 0),
            struct.pack("<H", len(name)) + name.encode("utf-16-le"),
            content,
        )
    )


SBAT = b"sbat,1,SBAT Version,sbat,1,https://example.com\nshim.toys,3,Toys,shim,15.8,mail:toys@example.com\n"


@pytest.fixture
def extract(tmp_path):
    def run(content, extractor=BOOT_IMAGES, path="/EFI/BOOT/BOOTX64.EFI"):
        file = tmp_path / "file"
        file.write_bytes(content)
        # what neogit checks when it stores the items
        extract_lines(extractor, file, path)
        return list(extractor.extract(FileSource(file, PurePosixPath(path))))

    return run


def children(item, kind):
    return {child.name: child.props for child in item.children if child.kind == kind}


def test_signed_shim(extract):
    denied_hash = bytes(range(32))
    denied = signature_list(CERT_SHA256, denied_hash) + signature_list(CERT_X509, certificate("Old key", "Toys CA"))
    policy = b"sbat,1,2024010900\nshim,2\n\0" + b"sbat,1,2024040900\nshim,4\n\0"
    image = pe(
        {
            b".text": b"code",
            b".data": b"$Version: 15.8 $\n$BuildMachine: toys $",
            b".sbat": SBAT,
            b".sbatlevel": bytes(4) + struct.pack("<II", 8, 8 + policy.index(b"\0") + 1) + policy,
            b".vendor_cert": vendor_section(certificate("Toys CA", "Toys CA"), denied),
        }
    )
    digest = authenticode(image)
    (item,) = extract(sign(image, signature(digest, "UEFI Publisher", "UEFI CA 2011")))
    assert (item.kind, item.name) == ("BootImage", "image")
    assert item.props == {
        "authenticode_sha256": digest.hex(),
        "machine": "amd64",
        "subsystem": "efi_application",
        "signatures": 1,
        "signer": "UEFI Publisher",
        "issuer": "UEFI CA 2011",
        "signature_matches": 1,
        "shim_version": "15.8",
        "sbat": 1,
    }
    assert children(item, "SbatEntry")["shim.toys"] == {
        "component": "shim.toys",
        "generation": 3,
        "level": "shim.toys,3",
        "vendor": "Toys",
        "package": "shim",
        "version": "15.8",
        "url": "mail:toys@example.com",
    }
    publisher = certificate("UEFI Publisher", "UEFI CA 2011")
    assert children(item, "BootSigner")["UEFI Publisher"] == {
        "subject": "UEFI Publisher",
        "issuer": "UEFI CA 2011",
        "sha256": hashlib.sha256(publisher).hexdigest(),
        "sha1": hashlib.sha1(publisher).hexdigest(),
        "not_before": "2020-01-31",
        "not_after": "2051-01-02",
        "role": "signer",
    }
    assert {name: props["role"] for name, props in children(item, "BootSigner").items()} == {
        "UEFI Publisher": "signer",
        "UEFI CA 2011": "chain",
    }
    assert set(children(item, "VendorCertificate")) == {"Toys CA"}
    assert set(children(item, "DeniedCertificate")) == {"Old key"}
    assert children(item, "DeniedHash") == {denied_hash.hex(): {"sha256": denied_hash.hex()}}
    assert children(item, "SbatPolicy") == {
        "automatic sbat": {"policy": "automatic", "component": "sbat", "generation": 1, "date": "2024010900"},
        "automatic shim": {"policy": "automatic", "component": "shim", "generation": 2},
        "latest sbat": {"policy": "latest", "component": "sbat", "generation": 1, "date": "2024040900"},
        "latest shim": {"policy": "latest", "component": "shim", "generation": 4},
    }


def test_two_signatures_of_different_digests(extract):
    image = pe({b".text": b"code"})
    (item,) = extract(
        sign(
            image,
            signature(authenticode(image), "Publisher", "CA 2011"),
            signature(authenticode(image, "sha1"), "Signer", "CA 2023", algorithm="2b0e03021a", serial=2),
        )
    )
    assert item.props["signatures"] == 2
    assert item.props["signer"] == "Publisher + Signer"
    assert item.props["issuer"] == "CA 2011 + CA 2023"
    assert item.props["signature_matches"] == 1
    assert item.props["sbat"] == 0


def test_what_is_between_the_sections_is_not_hashed(extract):
    image = pe({b".text": b"code", b".data": b"data"}, gap=b"gap".ljust(16, b"-"))
    first, second, rest = image[0x400:0x600], image[0x610:0x810], image[0x820:]
    assert (first[:4], second[:4]) == (b"code", b"data")
    # everything but the first gap, that shifts the end: the last bytes that were hashed are hashed again
    checksum, table = 0x80 + 24 + 64, 0x80 + 24 + 112 + 32
    headers = image[:checksum] + image[checksum + 4 : table] + image[table + 8 : 0x400]
    digest = hashlib.sha256(headers + first + second + image[0x800:]).digest()
    assert image[0x800:].endswith(rest)
    (item,) = extract(sign(image, signature(digest, "Publisher", "CA")))
    assert item.props["signature_matches"] == 1


def test_signature_of_another_image(extract):
    image = pe({b".text": b"code"})
    (item,) = extract(sign(image, signature(bytes(32), "Publisher", "CA")))
    assert item.props["signature_matches"] == 0
    assert item.props["authenticode_sha256"] == authenticode(image).hex()


def test_image_without_signature(extract):
    image = pe({b".text": b"code"}, subsystem=11)
    (item,) = extract(image)
    assert item.props == {
        "authenticode_sha256": authenticode(image).hex(),
        "machine": "amd64",
        "subsystem": "efi_boot_service_driver",
        "signatures": 0,
        "sbat": 0,
    }


@pytest.mark.parametrize("major, revoked", [(11, True), (12, False)])
def test_security_version_of_a_windows_boot_application(extract, major, revoked):
    sections = {b".text": b"code", b".rsrc": resources("BOOTMGRSECURITYVERSIONNUMBER", struct.pack("<HH", 0, major))}
    image = pe(sections, subsystem=16)
    (item,) = extract(sign(image, signature(authenticode(image), "Windows", "PCA 2011")), path="/Windows/winload.exe")
    assert item.props["subsystem"] == "windows_boot_application"
    assert item.props["signature_matches"] == 1
    assert item.props["svn"] == f"{major}.0"
    value = b"\1" + UUID("9d132b61-59d5-4388-ab1c-185c3cb2eb92").bytes_le + struct.pack("<HH", 0, 12) + bytes(11)
    thumbprint = hashlib.sha1(certificate("PCA 2011", "Root", 7)).hexdigest().upper()
    document = {
        "images": {},
        "certificates": [{"thumbprint": thumbprint, "subjectName": "CN = PCA 2011", "issuerName": "CN = Root"}],
        "svns": [{"value": value.hex()}],
    }
    refused = extract(json.dumps(document).encode(), RevocationExtractor(), "/dbx_info_msft_latest.json")
    # the equalities of the references of the manifest
    levels = {found.props["level"] for found in refused if found.kind == "RevokedSvn"}
    assert (item.props["svn_level"] in levels) == revoked
    (named,) = [found.props["sha1"] for found in refused if found.kind == "RevokedCertificate"]
    assert children(item, "BootSigner")["PCA 2011"]["sha1"] == named


def test_other_resources_are_not_a_security_version(extract):
    (item,) = extract(pe({b".text": b"code", b".rsrc": resources("OTHER", bytes(4))}))
    assert "svn" not in item.props and "svn_level" not in item.props


def test_section_names_that_are_cut(extract):
    image = pe({b".vendor_cert": vendor_section(certificate("Toys CA", "Toys CA"), b"")}, long_names=False)
    (item,) = extract(image)
    assert set(children(item, "VendorCertificate")) == {"Toys CA"}


def test_vendor_list_with_a_cut_entry(extract):
    allowed = signature_list(CERT_X509, certificate("A", "A")) + signature_list(CERT_X509, certificate("A", "B"))
    denied = signature_list(CERT_SHA256, bytes(32), extra=b"cut")
    (item,) = extract(pe({b".vendor_cert": vendor_section(allowed, denied)}))
    # two certificates can have the same name
    assert set(children(item, "VendorCertificate")) == {"A", "A#2"}
    assert set(children(item, "DeniedHash")) == {bytes(32).hex()}


def test_vendor_section_of_centos_7(extract):
    """Three parts instead of two"""
    known = signature_list(CERT_X509, certificate("A", "A")) + signature_list(CERT_SHA256, b"a" * 32)
    denied = signature_list(CERT_SHA256, b"b" * 32)
    # like there, nothing is aligned
    fields = struct.pack("<6I", 0, len(known), len(denied), 24, 25, 25 + len(known))
    (item,) = extract(pe({b".vendor_cert": fields + b"\0" + known + denied}))
    assert set(children(item, "VendorCertificate")) == {"A"}
    assert set(children(item, "VendorHash")) == {(b"a" * 32).hex()}
    assert set(children(item, "DeniedHash")) == {(b"b" * 32).hex()}


@pytest.mark.parametrize(
    "content",
    [b"", b"MZ" + bytes(100), b"\x7fELF" + bytes(100), pe({b".text": b"code"}, subsystem=3), pe({})[:0x90]],
    ids=["empty", "DOS", "ELF", "console application", "truncated"],
)
def test_files_that_are_not_boot_images(extract, content):
    assert extract(content) == []


def test_damaged_signature_is_reported(extract):
    image = pe({b".text": b"code"})
    with pytest.raises(ValueError):
        extract(sign(image, signature(authenticode(image), "Publisher", "CA")[:-40]))


def revocations(items):
    return [(item.kind, item.name, item.props) for item in items]


def test_dbx_update(extract):
    svn = b"\1" + UUID("9d132b61-59d5-4388-ab1c-185c3cb2eb92").bytes_le + struct.pack("<HH", 1, 12) + bytes(11)
    revoked = certificate("Old CA", "Root")
    update = b"".join(
        (
            bytes(16),
            struct.pack("<IHH", 24, 0x200, 0xEF1),
            bytes(16),
            signature_list(CERT_SHA256, b"a" * 32, b"b" * 32, b"a" * 32),
            signature_list(CERT_X509, revoked),
            signature_list(CERT_SHA256, svn, owner=SVN_OWNER),
        )
    )
    items = revocations(extract(update, RevocationExtractor(), "/dbxupdate_x64.bin"))
    assert items[:2] == [
        ("RevokedImage", (b"a" * 32).hex(), {"sha256": (b"a" * 32).hex()}),
        ("RevokedImage", (b"b" * 32).hex(), {"sha256": (b"b" * 32).hex()}),
    ]
    kind, name, props = items[2]
    assert (kind, name, props["subject"]) == ("RevokedCertificate", hashlib.sha256(revoked).hexdigest(), "Old CA")
    application = "9d132b61-59d5-4388-ab1c-185c3cb2eb92"
    assert items[3] == ("RequiredSvn", application, {"application": application, "version": "12.1"})
    # every version before, and nothing else
    assert items[4:] == [
        ("RevokedSvn", f"{application},{v}", {"level": f"{application},{v}", "application": application, "version": v})
        for v in (f"{major}.0" for major in range(13))
    ]


@pytest.mark.parametrize(
    "content",
    [b"#\r\n", bytes(4) + b"PA30" + bytes(40), bytes(4) + b"PA31" + bytes(40)],
    ids=["no update", "patch", "newer patch"],
)
def test_files_of_windows_without_an_update(extract, content):
    assert extract(content, RevocationExtractor(), "/Windows/System32/SecureBootUpdates/dbxupdate.bin") == []


@pytest.mark.parametrize(
    "content",
    [b"", bytes(100), bytes(16) + struct.pack("<IHH", 24, 0x200, 2) + bytes(16), bytes(16) + b"\x99\0\0\0\0\2\xf1\x0e"],
    ids=["empty", "zeros", "other signature", "cut signature"],
)
def test_damaged_dbx_update(extract, content):
    with pytest.raises((ValueError, struct.error)):
        extract(content, RevocationExtractor(), "/dbxupdate.bin")


def test_dbx_information(extract):
    known = {"filename": "shim.efi", "companyName": "Toys", "dateOfAddition": "2024-01-02"}
    image = {"authenticodeHash": "AB" * 32, **known}
    document = {
        "images": {"x64": [image], "ia32": [image, {**image, "authenticodeHash": "CD" * 32, "isOptional": True}]},
        "certificates": [{"thumbprint": "EF" * 20, "subjectName": "CN = Old CA", "issuerName": "CN = Root"}],
        "svns": [{"value": "01" + "00" * 18 + "0200" + "00" * 11, "filename": "boot.efi"}],
    }
    items = revocations(extract(json.dumps(document).encode(), RevocationExtractor(), "/dbx_info_msft_latest.json"))
    known = {"file": "shim.efi", "company": "Toys", "added": "2024-01-02"}
    assert items == [
        ("RevokedImage", "ab" * 32, {"sha256": "ab" * 32, "machine": "x64", "optional": 0, **known}),
        ("RevokedImage", "cd" * 32, {"sha256": "cd" * 32, "machine": "ia32", "optional": 1, **known}),
        ("RevokedCertificate", "ef" * 20, {"sha1": "ef" * 20, "subject": "Old CA", "issuer": "Root"}),
        ("RequiredSvn", str(UUID(int=0)), {"application": str(UUID(int=0)), "version": "2.0", "file": "boot.efi"}),
        *(
            (
                "RevokedSvn",
                f"{UUID(int=0)},{version}",
                {"level": f"{UUID(int=0)},{version}", "application": str(UUID(int=0)), "version": version},
            )
            for version in ("0.0", "1.0")
        ),
    ]


def test_sbat_level_revokes_the_generations_before(extract):
    items = extract(b"sbat,1,2025021800\nshim,3\ngrub,1\ngrub.toys,2\n", RevocationExtractor(), "/SbatLevel.csv")
    assert [item.name for item in items] == ["shim,1", "shim,2", "grub.toys,1"]
    assert items[2].props == {"level": "grub.toys,1", "component": "grub.toys", "generation": 1}


def test_sbat_level_of_windows(extract):
    extractor, path = RevocationExtractor(), "/Windows/System32/SecureBootUpdates/SbatLevel.txt"
    assert extractor.select.matches(PurePosixPath(path))
    assert [item.name for item in extract(b"sbat,1,2024010900\nshim,2\ngrub,2", extractor, path)] == [
        "shim,1",
        "grub,1",
    ]


def test_references_lead_to_what_other_kinds_have():
    extractors = BootImageExtractor, RevocationExtractor, PeExtractor, CiPolicyExtractor
    kinds = {name: props for extractor in extractors for name, props in extractor.manifest.kinds.items()}
    refs = [ref for kind in kinds.values() for prop in kind.values() for ref in prop.refs]
    assert {ref.kind for ref in refs} >= {
        "RevokedImage",
        "RevokedSbat",
        "RevokedCertificate",
        "RevokedSvn",
        "CiFileRule",
    }
    assert all(ref.prop in kinds[ref.kind] for ref in refs)

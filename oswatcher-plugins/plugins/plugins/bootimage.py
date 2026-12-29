# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""What Secure Boot checks in an EFI image: who signed it, its SBAT generations, and the certificates it trusts

The applications that the Windows boot manager starts (winload, ...) are included, and its security version.

Whether an image is revoked is not one of its properties: they refer to the lists of the manifest `revocation`.
"""

import hashlib
import re
import struct
from typing import Dict, Iterator, List, Optional, Tuple
from uuid import UUID

from neogit.resource import Edge, Item, Manifest, Prop, Ref, Select, Source

from plugins.linux_config import numbered
from plugins.plugins.elf import PropValue, present
from plugins.secure_boot import (
    BOOT_MANAGER,
    CERT_SHA256,
    CERT_X509,
    Signature,
    find,
    read_certificate,
    read_sbat,
    read_signature,
    read_signature_lists,
    read_svn,
    sbat_level,
    svn_level,
    together,
)

SUBSYSTEMS = {
    10: "efi_application",
    11: "efi_boot_service_driver",
    12: "efi_runtime_driver",
    13: "efi_rom",
    16: "windows_boot_application",
}
MACHINES = {0x14C: "i386", 0x1C2: "arm", 0x8664: "amd64", 0xAA64: "arm64", 0x5064: "riscv64", 0x6264: "loongarch64"}
PKCS_SIGNED_DATA = 2
SVN_RESOURCE = "BOOTMGRSECURITYVERSIONNUMBER"
SHIM_VERSION = re.compile(rb"\$Version: ([^$\0]{1,80}?) \$")
# the branches of `capture_revocations`: Windows has copies of the lists, of another date
LISTS = "revocations/"

CERTIFICATE = {
    "subject": Prop("string"),
    "issuer": Prop("string"),
    "not_before": Prop("string"),
    "not_after": Prop("string"),
}


def in_policy(kind: str, prop: str) -> Tuple[Ref, ...]:
    """The rules of code integrity policies: most of them name what is allowed"""
    return (
        Ref(kind, prop, "In a deny rule of a code integrity policy", where={"action": "deny"}),
        Ref(kind, prop, "In an allow rule of a code integrity policy", "neutral", where={"action": "allow"}),
    )


class Image:
    """The parts of a PE file that a signature is about. Raises ValueError or struct.error if it is not one"""

    def __init__(self, data: bytes):
        self.data = data
        (header,) = struct.unpack_from("<I", data, 0x3C)
        if data[:2] != b"MZ" or data[header : header + 4] != b"PE\0\0":
            raise ValueError("this is not a PE file")
        coff = struct.unpack_from("<HHIIIH", data, header + 4)
        self.machine, sections, _, symbols, symbol_count, optional_size = coff
        optional = header + 24
        (magic,) = struct.unpack_from("<H", data, optional)
        (self.subsystem,) = struct.unpack_from("<H", data, optional + 68)
        (self._headers_size,) = struct.unpack_from("<I", data, optional + 60)
        self._checksum = optional + 64
        directories = optional + (112 if magic == 0x20B else 96)
        (count,) = struct.unpack_from("<I", data, directories - 4)
        self._certificates = directories + 4 * 8
        # the only directory with a file offset
        self.table = struct.unpack_from("<II", data, self._certificates) if count > 4 else (0, 0)
        # offset and size of what the sections have in the file
        self._extents: List[Tuple[int, int]] = []
        # the long names follow the symbols, 18 bytes each
        names = symbols + symbol_count * 18
        self.sections = [
            self._section(optional + optional_size + 40 * index, names if symbols else 0) for index in range(sections)
        ]

    def _section(self, offset: int, names: int) -> Tuple[bytes, int, int, int]:
        """Name, address in memory, and the extent in the file"""
        name, size, address, raw_size, start = struct.unpack_from("<8sIIII", self.data, offset)
        if raw_size:
            self._extents.append((start, raw_size))
        name = name.rstrip(b"\0")
        if name[:1] == b"/" and name[1:].isdigit() and names:
            long_name = names + int(name[1:])
            name = self.data[long_name : long_name + 64].partition(b"\0")[0]
        # the file has more, for the alignment. A size of 0 is from old linkers
        return name, address, start, start + min(size or raw_size, raw_size)

    def section(self, name: bytes) -> bytes:
        # without a table of long names, they are cut at 8 characters
        return next((self.data[start:end] for found, _, start, end in self.sections if found in (name, name[:8])), b"")

    def resource(self, name: str) -> Optional[bytes]:
        """The content of the resource that has this name, in the first language"""
        table = self.section(b".rsrc")
        encoded = name.encode("utf-16-le")
        label = table.find(struct.pack("<H", len(name)) + encoded)
        if label < 0:
            return None
        address = next(address for found, address, _, _ in self.sections if found == b".rsrc")

        def entries(offset: int) -> Iterator[Tuple[int, int]]:
            """Name or number, then offset. The first bit is set for a name, and for the offset of a directory"""
            named, others = struct.unpack_from("<HH", table, offset + 12)
            for entry in range(named + others):
                key, target = struct.unpack_from("<II", table, offset + 16 + 8 * entry)
                yield key, target & 0x7FFFFFFF

        for _, kind in entries(0):
            for key, languages in entries(kind):
                if key == label | 1 << 31:
                    _, leaf = next(entries(languages))
                    start, size = struct.unpack_from("<II", table, leaf)
                    return table[start - address : start - address + size]
        return None

    def digest(self, algorithm: str) -> str:
        """The Authenticode hash, computed like the firmware: HashPeImage() of EDK II

        It is the hash of the file without what signing it changes, unless something is between two sections. Then what
        signs, the firmware and shim leave out these bytes, and hash as many at the end twice.
        """
        digest = hashlib.new(algorithm)
        view = memoryview(self.data)
        digest.update(view[: self._checksum])
        digest.update(view[self._checksum + 4 : self._certificates])
        digest.update(view[self._certificates + 8 : self._headers_size])
        hashed = self._headers_size
        for start, size in sorted(self._extents):
            digest.update(view[start : start + size])
            hashed += size
        digest.update(view[hashed : len(view) - self.table[1]])
        return digest.hexdigest()

    def signatures(self) -> Iterator[bytes]:
        offset, size = self.table
        end = min(offset + size, len(self.data))
        while offset and offset + 8 < end:
            length, _, kind = struct.unpack_from("<IHH", self.data, offset)
            if length <= 8:
                raise ValueError("damaged certificate table")
            if kind == PKCS_SIGNED_DATA:
                yield self.data[offset + 8 : offset + length]
            offset += (length + 7) // 8 * 8


def _signers(signatures: List[Signature]) -> Iterator[Item]:
    for signature in signatures:
        for role, certificates in (("signer", signature.signers), ("chain", signature.others)):
            for certificate in certificates:
                props = {**certificate.props, "sha1": certificate.sha1, "role": role}
                yield Item("BootSigner", certificate.subject, props)


def _sbat(image: Image) -> Iterator[Item]:
    for row in read_sbat(image.section(b".sbat")):
        component, generation = row[0], int(row[1])
        props: Dict[str, Optional[PropValue]] = {
            "component": component,
            "generation": generation,
            "level": sbat_level(component, generation),
            "vendor": find(row, 2),
            "package": find(row, 3),
            "version": find(row, 4),
            "url": find(row, 5),
        }
        yield Item("SbatEntry", component, present(props))


def _embedded(image: Image) -> Iterator[Item]:
    """What shim accepts and refuses, in addition to the firmware: cert.S in its sources"""
    # shortcut: shim 0.4 and older have them in .data, where nothing leads to them: look for certificates there if what
    # the distributions of 2012 and 2013 trusted is studied
    section = image.section(b".vendor_cert")
    if len(section) < 24:
        return
    fields = struct.unpack_from("<6I", section)
    # sizes, then offsets. The first data follows them
    if fields[3] == 24:
        # shim 15 of CentOS 7.6 to 7.8: a certificate, a list to accept, a list to refuse
        accepted, refused = [(fields[3], fields[0]), (fields[4], fields[1])], (fields[5], fields[2])
    else:
        accepted, refused = [(fields[2], fields[0])], (fields[3], fields[1])
    for prefix, start, size in (*(("Vendor", *part) for part in accepted), ("Denied", *refused)):
        for signature_type, content in _signature_data(section[start : start + size]):
            if signature_type == CERT_X509:
                certificate = read_certificate(content)
                yield Item(f"{prefix}Certificate", certificate.subject, certificate.props)
            elif signature_type == CERT_SHA256:
                yield Item(f"{prefix}Hash", content.hex(), {"sha256": content.hex()})
            else:
                raise ValueError(f"unknown signature type {signature_type}")


def _signature_data(data: bytes) -> Iterator[Tuple[UUID, bytes]]:
    """One certificate, or signature lists"""
    if data[:1] == b"\x30":
        yield CERT_X509, data
    elif len(data) >= 28:
        for kind, _, content in read_signature_lists(data):
            yield kind, content


def _sbat_policies(image: Image) -> Iterator[Item]:
    """The revocation levels that shim writes in the firmware: sbat_var.S in its sources"""
    section = image.section(b".sbatlevel")
    if len(section) < 12 or section[:4] != bytes(4):
        return
    for policy, offset in zip(("automatic", "latest"), struct.unpack_from("<II", section, 4)):
        for component, generation, *date in read_sbat(section[4 + offset :]):
            props: Dict[str, Optional[PropValue]] = {
                "policy": policy,
                "component": component,
                "generation": int(generation),
                "date": find(date, 0),
            }
            yield Item("SbatPolicy", f"{policy} {component}", present(props))


def _unique(items: Iterator[Item]) -> List[Item]:
    """Two signatures can have the same certificate, and two certificates the same name"""
    distinct = list({(item.kind, item.name, *item.props.items()): item for item in items}.values())
    names = numbered(item.name for item in distinct)
    return [Item(item.kind, name, item.props) for name, item in zip(names, distinct)]


class BootImageExtractor:
    manifest = Manifest(
        name="bootimage",
        version=2,
        kinds={
            "BootImage": {
                "authenticode_sha256": Prop(
                    "string",
                    refs=(
                        Ref("RevokedImage", "sha256", "Revoked", branches=LISTS),
                        Ref("DeniedHash", "sha256", "Denied by a shim"),
                        *in_policy("CiFileRule", "digest"),
                    ),
                ),
                "machine": Prop("string"),
                "subsystem": Prop("string"),
                "signatures": Prop("int"),
                "signer": Prop("string"),
                "issuer": Prop("string"),
                "signature_matches": Prop("int", "flag"),
                "shim_version": Prop("string"),
                "sbat": Prop("int", "flag"),
                "svn": Prop("string"),
                "svn_level": Prop("string", refs=(Ref("RevokedSvn", "level", "Revoked", branches=LISTS),)),
            },
            "SbatEntry": {
                "component": Prop("string"),
                "generation": Prop("int"),
                "level": Prop("string", refs=(Ref("RevokedSbat", "level", "Revoked", branches=LISTS),)),
                "vendor": Prop("string"),
                "package": Prop("string"),
                "version": Prop("string"),
                "url": Prop("string"),
            },
            "BootSigner": {
                **CERTIFICATE,
                "role": Prop("string"),
                "sha1": Prop("string", refs=(Ref("RevokedCertificate", "sha1", "Revoked", branches=LISTS),)),
                "sha256": Prop(
                    "string",
                    refs=(
                        Ref("RevokedCertificate", "sha256", "Revoked", branches=LISTS),
                        Ref("DeniedCertificate", "sha256", "Denied by a shim"),
                    ),
                ),
            },
            "VendorCertificate": {**CERTIFICATE, "sha256": Prop("string")},
            "VendorHash": {"sha256": Prop("string")},
            "DeniedCertificate": {**CERTIFICATE, "sha256": Prop("string")},
            "DeniedHash": {"sha256": Prop("string")},
            "SbatPolicy": {
                "policy": Prop("string"),
                "component": Prop("string"),
                "generation": Prop("int"),
                "date": Prop("string"),
            },
        },
        edges=(
            Edge("Blob", "HAS_BOOT_IMAGE", "BootImage", display="tree", title="Boot image"),
            Edge("BootImage", "HAS_SBAT_ENTRY", "SbatEntry"),
            Edge("BootImage", "HAS_SIGNER", "BootSigner"),
            Edge("BootImage", "HAS_VENDOR_CERTIFICATE", "VendorCertificate"),
            Edge("BootImage", "HAS_VENDOR_HASH", "VendorHash"),
            Edge("BootImage", "HAS_DENIED_CERTIFICATE", "DeniedCertificate"),
            Edge("BootImage", "HAS_DENIED_HASH", "DeniedHash"),
            Edge("BootImage", "HAS_SBAT_POLICY", "SbatPolicy"),
        ),
    )

    def __init__(self, select: Select):
        self.select = select

    def extract(self, src: Source) -> Iterator[Item]:
        with src.local_path() as path:
            data = path.read_bytes()
        try:
            image = Image(data)
        except (ValueError, struct.error):
            return
        if image.subsystem not in SUBSYSTEMS:
            return
        # a damaged signature is an error to look at: the firmware would refuse the image
        signatures = [read_signature(document) for document in image.signatures()]
        sbat = _unique(_sbat(image))
        signers = [certificate for signature in signatures for certificate in signature.signers]
        matches = int(all(s.digest == image.digest(s.algorithm) for s in signatures)) if signatures else None
        version = SHIM_VERSION.search(data)
        resource = image.resource(SVN_RESOURCE)
        svn = read_svn(resource) if resource else None
        props: Dict[str, Optional[PropValue]] = {
            "authenticode_sha256": image.digest("sha256"),
            "machine": MACHINES.get(image.machine, f"{image.machine:#x}"),
            "subsystem": SUBSYSTEMS[image.subsystem],
            "signatures": len(signatures),
            "signer": together(certificate.subject for certificate in signers),
            "issuer": together(certificate.issuer for certificate in signers),
            "signature_matches": matches,
            "shim_version": version[1].decode(errors="replace") if version else None,
            "sbat": int(bool(sbat)),
            "svn": f"{svn[0]}.{svn[1]}" if svn else None,
            "svn_level": svn_level(BOOT_MANAGER, *svn) if svn else None,
        }
        children = [
            *sbat,
            *_unique(_signers(signatures)),
            *_unique(_embedded(image)),
            *_unique(_sbat_policies(image)),
        ]
        yield Item("BootImage", "image", present(props), children=children)

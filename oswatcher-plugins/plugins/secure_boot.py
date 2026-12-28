# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Readers of what Secure Boot is made of, shared by bootimage, revocation and cipolicy: certificates, PKCS #7
signatures and signature lists. The files are untrusted: what is damaged raises ValueError"""

import csv
import struct
from hashlib import sha1, sha256
from typing import Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple
from uuid import UUID

from attrs import frozen

# signature types of the UEFI specification, 32.4.1
CERT_SHA256 = UUID("c1c41626-504c-4092-aca9-41f936934328")
CERT_X509 = UUID("a5c059a1-94e4-4aa7-87b5-ab155c2bf072")

# what the lists name the Windows boot manager by, in its requirements of a security version
BOOT_MANAGER = UUID("9d132b61-59d5-4388-ab1c-185c3cb2eb92")

SEQUENCE, SET, OID, INTEGER, OCTETS, UTC_TIME = 0x30, 0x31, 0x06, 0x02, 0x04, 0x17
COMMON_NAME = bytes.fromhex("550403")
SPC_INDIRECT_DATA = bytes.fromhex("2b060104018237020104")
DIGESTS = {
    bytes.fromhex("2b0e03021a"): "sha1",
    bytes.fromhex("608648016503040201"): "sha256",
    bytes.fromhex("608648016503040202"): "sha384",
    bytes.fromhex("608648016503040203"): "sha512",
}


@frozen
class Der:
    """An element of a DER document. Iterating gives the elements in it"""

    tag: int
    # with the tag and the length
    raw: bytes
    content: bytes

    def __iter__(self) -> Iterator["Der"]:
        data = self.content
        while data:
            element = read_der(data)
            yield element
            data = data[len(element.raw) :]


def read_der(data: bytes) -> Der:
    """The first element: what follows is ignored"""
    if len(data) < 2:
        raise ValueError("truncated DER element")
    size, start = data[1], 2
    if size == 0x80 or size > 0x84:
        raise ValueError(f"unsupported DER length {size:#x}")
    if size > 0x80:
        start += size - 0x80
        size = int.from_bytes(data[2:start], "big")
    if start + size > len(data):
        raise ValueError("truncated DER element")
    return Der(data[0], data[: start + size], data[start : start + size])


def _name(name: Der) -> str:
    """The common name, or else the last attribute: old root certificates only have a unit"""
    text = ""
    for relative in name:
        for attribute in relative:
            kind, value = attribute
            # BMPString
            text = value.content.decode("utf-16-be" if value.tag == 0x1E else "utf-8", errors="replace")
            if kind.content == COMMON_NAME:
                return text
    return text


def _date(time: Der) -> str:
    digits = time.content.decode("ascii", errors="replace")
    if time.tag == UTC_TIME:
        digits = ("19" if digits[:2] >= "50" else "20") + digits
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"


class Certificate(NamedTuple):
    subject: str
    issuer: str
    sha256: str
    not_before: str
    not_after: str
    # what a signature names it by: its issuer and its serial number
    key: bytes
    # what the description of the dbx by Microsoft names it by
    sha1: str

    @property
    def props(self) -> Dict[str, str]:
        return {name: value for name, value in self._asdict().items() if name not in ("key", "sha1")}


def read_certificate(data: bytes) -> Certificate:
    certificate = read_der(data)
    fields = list(next(iter(certificate)))
    if fields[0].tag == 0xA0:
        # the version, optional
        fields = fields[1:]
    serial, _, issuer, validity, subject = fields[:5]
    not_before, not_after = validity
    return Certificate(
        _name(subject),
        _name(issuer),
        sha256(certificate.raw).hexdigest(),
        _date(not_before),
        _date(not_after),
        issuer.raw + serial.raw,
        sha1(certificate.raw).hexdigest(),
    )


class SignedData(NamedTuple):
    # the object identifier of the type of the content
    kind: bytes
    content: Der
    signers: List[Certificate]
    # the certificates that come with them, usually the ones that issued them
    others: List[Certificate]


def read_signed_data(data: bytes) -> SignedData:
    """A PKCS #7 document"""
    content_info = list(read_der(data))
    signed = list(next(iter(content_info[1])))
    kind, content = signed[2]
    certificates = [read_certificate(c.raw) for part in signed[3:] if part.tag == 0xA0 for c in part]
    keys = {list(signer)[1].content for signer in signed[-1]}
    return SignedData(
        kind.content,
        next(iter(content)),
        [c for c in certificates if c.key in keys],
        [c for c in certificates if c.key not in keys],
    )


class Signature(NamedTuple):
    # of the image, as the signature has it
    algorithm: str
    digest: str
    signers: List[Certificate]
    others: List[Certificate]


def read_signature(data: bytes) -> Signature:
    """An Authenticode signature: a PKCS #7 document that signs the digest of an image"""
    signed = read_signed_data(data)
    if signed.kind != SPC_INDIRECT_DATA:
        raise ValueError("this is not the signature of an image")
    _, (algorithm, digest) = signed.content
    return Signature(DIGESTS[next(iter(algorithm)).content], digest.content.hex(), signed.signers, signed.others)


def read_signature_lists(data: bytes) -> Iterator[Tuple[UUID, UUID, bytes]]:
    """Type, owner and data of the entries of an array of EFI_SIGNATURE_LIST: the format of db and dbx"""
    offset = 0
    while offset < len(data):
        if offset + 28 > len(data):
            raise ValueError("truncated signature list")
        kind = UUID(bytes_le=data[offset : offset + 16])
        size, header_size, entry_size = struct.unpack_from("<III", data, offset + 16)
        first, end = offset + 28 + header_size, offset + size
        if not first <= end <= len(data) or entry_size <= 16:
            raise ValueError("damaged signature list")
        # like shim and the firmware, ignore a last entry that is cut: the vendor dbx of some shims has one
        for start in range(first, end - entry_size + 1, entry_size):
            entry = data[start : start + entry_size]
            yield kind, UUID(bytes_le=entry[:16]), entry[16:]
        offset = end


def read_sbat(data: bytes) -> Iterator[List[str]]:
    """The rows of SBAT metadata, or of a revocation level: https://github.com/rhboot/shim/blob/main/SBAT.md"""
    text = data.partition(b"\0")[0].decode("utf-8-sig", errors="replace")
    for row in csv.reader(text.splitlines()):
        if len(row) >= 2 and row[1].strip().isdigit():
            yield [value.strip() for value in row]


def sbat_level(component: str, generation: int) -> str:
    """The name of a generation of a component. A list revokes the ones before the oldest that it accepts"""
    return f"{component},{generation}"


def read_svn(data: bytes) -> Tuple[int, int]:
    """The security version of a Windows boot application, major and minor"""
    minor, major = struct.unpack_from("<HH", data)
    return major, minor


def svn_level(application: UUID, major: int, minor: int) -> str:
    """The name of a security version of an application. A list refuses the ones before the oldest that it accepts"""
    return f"{application},{major}.{minor}"


def together(values: Iterable[str]) -> Optional[str]:
    return " + ".join(dict.fromkeys(values)) or None


def find(values: List[str], index: int) -> Optional[str]:
    return values[index] if index < len(values) else None

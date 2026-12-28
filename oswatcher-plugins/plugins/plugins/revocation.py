# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""What Secure Boot refuses: the dbx updates of Microsoft, their list with descriptions, and the SBAT levels of shim"""

import json
import struct
from typing import Any, Dict, Iterator, Tuple
from uuid import UUID

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source

from plugins.plugins.elf import present
from plugins.secure_boot import (
    CERT_SHA256,
    CERT_X509,
    read_certificate,
    read_sbat,
    read_signature_lists,
    read_svn,
    sbat_level,
    svn_level,
)

# the owner of the entries that are not a hash: the oldest version of a Windows boot application that can run
SVN_OWNER = UUID("9d132b6c-59d5-4388-ab1c-185c3cb2eb92")


def _svn(value: bytes, **described: Any) -> Iterator[Item]:
    """The oldest security version of an application that can run, then the ones before, that are revoked"""
    application = UUID(bytes_le=value[1:17])
    major, minor = read_svn(value[17:])
    props = {"application": str(application), "version": f"{major}.{minor}", **described}
    yield Item("RequiredSvn", str(application), present(props))
    # shortcut: the older major versions are only listed with a minor version of 0, the only one that was ever seen
    for refused in (*((number, 0) for number in range(major)), *((major, number) for number in range(minor))):
        level = svn_level(application, *refused)
        version = ".".join(str(number) for number in refused)
        yield Item("RevokedSvn", level, {"level": level, "application": str(application), "version": version})


def parse_update(data: bytes) -> Iterator[Item]:
    """A signed update of the variable dbx: EFI_VARIABLE_AUTHENTICATION_2, then signature lists"""
    # a date, then a signature that starts with its size
    (size,) = struct.unpack_from("<I", data, 16)
    items: Dict[Tuple[str, str], Item] = {}
    for kind, owner, content in read_signature_lists(data[16 + size :]):
        if kind == CERT_X509:
            certificate = read_certificate(content)
            found = [Item("RevokedCertificate", certificate.sha256, certificate.props)]
        elif kind == CERT_SHA256 and owner == SVN_OWNER:
            found = list(_svn(content))
        elif kind == CERT_SHA256:
            found = [Item("RevokedImage", content.hex(), {"sha256": content.hex()})]
        else:
            raise ValueError(f"unknown signature type {kind}")
        # some lists repeat a hash
        items |= {(item.kind, item.name): item for item in found}
    yield from items.values()


def parse_information(document: Any) -> Iterator[Item]:
    """dbx_info_msft_*.json, https://github.com/microsoft/secureboot_objects"""
    images: Dict[str, Item] = {}
    for machine, entries in document["images"].items():
        for entry in entries:
            sha256 = entry["authenticodeHash"].lower()
            props = {
                "sha256": sha256,
                "machine": machine,
                "file": entry.get("filename"),
                "company": entry.get("companyName"),
                "description": entry.get("description"),
                "authority": entry.get("signingAuthority"),
                "added": entry.get("dateOfAddition"),
                "optional": int(bool(entry.get("isOptional"))),
            }
            # some are listed twice, for the same architecture or not: the first one wins
            images.setdefault(sha256, Item("RevokedImage", sha256, present(props)))
    yield from images.values()
    for entry in document.get("certificates", ()):
        props = {
            "sha1": entry["thumbprint"].lower(),
            "subject": entry["subjectName"].removeprefix("CN = "),
            "issuer": entry["issuerName"].removeprefix("CN = "),
            "description": entry.get("description"),
            "added": entry.get("dateOfAddition"),
        }
        yield Item("RevokedCertificate", entry["thumbprint"].lower(), present(props))
    for entry in document.get("svns", ()):
        yield from _svn(
            bytes.fromhex(entry["value"]),
            file=entry.get("filename"),
            description=entry.get("description"),
            added=entry.get("dateOfLastChange"),
        )


def parse_level(data: bytes) -> Iterator[Item]:
    """The variable SbatLevel: the oldest generation of each component that can run. The ones before are revoked"""
    for component, oldest, *_ in read_sbat(data):
        for generation in range(1, int(oldest)):
            level = sbat_level(component, generation)
            yield Item("RevokedSbat", level, {"level": level, "component": component, "generation": generation})


class RevocationExtractor:
    manifest = Manifest(
        name="revocation",
        version=2,
        kinds={
            "RevokedImage": {
                "sha256": Prop("string"),
                "machine": Prop("string"),
                "file": Prop("string"),
                "company": Prop("string"),
                "description": Prop("string"),
                "authority": Prop("string"),
                "added": Prop("string"),
                "optional": Prop("int", "flag"),
            },
            "RevokedCertificate": {
                "sha256": Prop("string"),
                "sha1": Prop("string"),
                "subject": Prop("string"),
                "issuer": Prop("string"),
                "not_before": Prop("string"),
                "not_after": Prop("string"),
                "description": Prop("string"),
                "added": Prop("string"),
            },
            "RevokedSbat": {"level": Prop("string"), "component": Prop("string"), "generation": Prop("int")},
            "RevokedSvn": {"level": Prop("string"), "application": Prop("string"), "version": Prop("string")},
            "RequiredSvn": {
                "application": Prop("string"),
                "version": Prop("string"),
                "file": Prop("string"),
                "description": Prop("string"),
                "added": Prop("string"),
            },
        },
        edges=(
            Edge("Blob", "HAS_REVOCATION", "RevokedImage", display="table", title="Revocations"),
            Edge("Blob", "HAS_REVOCATION", "RevokedCertificate", display="table", title="Revocations"),
            Edge("Blob", "HAS_REVOCATION", "RevokedSbat", display="table", title="Revocations"),
            Edge("Blob", "HAS_REVOCATION", "RevokedSvn", display="table", title="Revocations"),
            Edge("Blob", "HAS_REVOCATION", "RequiredSvn", display="table", title="Revocations"),
        ),
    )
    # Windows has dbx updates in System32/SecureBootUpdates
    select = Select(paths=("dbxupdate*.bin", "dbx_info_msft*.json", "SbatLevel.csv"))

    def extract(self, src: Source) -> Iterator[Item]:
        with src.local_path() as path:
            data = path.read_bytes()
        suffix = src.path.suffix.lower()
        if suffix == ".json":
            yield from parse_information(json.loads(data))
        elif suffix == ".csv":
            yield from parse_level(data)
        else:
            yield from parse_update(data)

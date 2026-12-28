"""The other repositories read the manifests: they must stay equal to docs/adr/manifests in OSWatcher/oswatcher"""

import json
from importlib.metadata import entry_points

import pytest

from plugins.plugins import EXTRACTORS, MANIFESTS, ON_DEMAND

WINREG = """
{
  "name": "winreg",
  "version": 1,
  "kinds": {
    "WinRegKey": {"props": {}},
    "WinRegValue": {"props": {"type": {"type": "string"}, "value": {"type": "string"}}}
  },
  "edges": [
    {"from": "Blob", "rel": "HAS_WINREG", "to": "WinRegKey", "display": "tree", "title": "Registry"},
    {"from": "WinRegKey", "rel": "HAS_CHILD", "to": "WinRegKey"},
    {"from": "WinRegKey", "rel": "HAS_CHILD", "to": "WinRegValue"}
  ]
}
"""
SYMBOLS = """
{
  "name": "symbols",
  "version": 1,
  "kinds": {
    "Symbol": {"props": {"address": {"type": "string", "format": "hex"}}},
    "Struct": {"props": {"size": {"type": "int", "format": "hex"}, "kind": {"type": "string"}}},
    "StructField": {"props": {
      "offset": {"type": "int", "format": "hex"}, "data_type": {"type": "string", "format": "json"}
    }}
  },
  "edges": [
    {"from": "Blob", "rel": "HAS_SYMBOL", "to": "Symbol", "display": "table", "title": "Symbols"},
    {"from": "Blob", "rel": "HAS_STRUCT", "to": "Struct", "display": "struct", "title": "Structs"},
    {"from": "Struct", "rel": "HAS_FIELD", "to": "StructField"}
  ]
}
"""
ELF = """
{
  "name": "elf",
  "version": 4,
  "kinds": {
    "Elf": {"props": {
      "type": {"type": "string"}, "machine": {"type": "string"}, "pie": {"type": "int", "format": "flag"},
      "relro": {"type": "string"}, "canary": {"type": "int", "format": "flag"}, "stack": {"type": "string"},
      "fortified": {"type": "int"}, "fortifiable": {"type": "int"}, "cet_ibt": {"type": "int", "format": "flag"},
      "cet_shstk": {"type": "int", "format": "flag"}, "rpath": {"type": "string"}, "runpath": {"type": "string"},
      "interp": {"type": "string"}, "build_id": {"type": "string"}, "comment": {"type": "string"},
      "go": {"type": "int", "format": "flag"}, "rust": {"type": "int", "format": "flag"},
      "ifunc": {"type": "int"}, "init_array": {"type": "int"}, "text_size": {"type": "int"},
      "bss_size": {"type": "int"}, "stripped": {"type": "int", "format": "flag"}
    }},
    "ElfNeeded": {"props": {"lib": {"type": "string"}}},
    "ElfImport": {"props": {"symbol": {"type": "string"}, "version": {"type": "string"}}},
    "ElfExport": {"props": {
      "symbol": {"type": "string"}, "version": {"type": "string"}, "type": {"type": "string"}
    }},
    "ElfSection": {"props": {"size": {"type": "int"}, "flags": {"type": "string"}}}
  },
  "edges": [
    {"from": "Blob", "rel": "HAS_ELF", "to": "Elf", "display": "tree", "title": "ELF"},
    {"from": "Elf", "rel": "HAS_NEEDED", "to": "ElfNeeded"},
    {"from": "Elf", "rel": "HAS_IMPORT", "to": "ElfImport"},
    {"from": "Elf", "rel": "HAS_EXPORT", "to": "ElfExport"},
    {"from": "Elf", "rel": "HAS_SECTION", "to": "ElfSection"}
  ]
}
"""
PE = """
{
  "name": "pe",
  "version": 1,
  "kinds": {
    "Pe": {"props": {
      "machine": {"type": "string"}, "subsystem": {"type": "string"},
      "dll": {"type": "int", "format": "flag"}, "dynamic_base": {"type": "int", "format": "flag"},
      "high_entropy_va": {"type": "int", "format": "flag"}, "nx_compat": {"type": "int", "format": "flag"},
      "guard_cf": {"type": "int", "format": "flag"}, "force_integrity": {"type": "int", "format": "flag"},
      "appcontainer": {"type": "int", "format": "flag"}, "no_seh": {"type": "int", "format": "flag"},
      "safe_seh": {"type": "int", "format": "flag"}, "gs": {"type": "int", "format": "flag"},
      "cet_compat": {"type": "int", "format": "flag"},
      "guard_flags": {"type": "string", "format": "hex"}, "linker_version": {"type": "string"},
      "timestamp": {"type": "int"}, "pdb_name": {"type": "string"}, "signed": {"type": "int", "format": "flag"},
      "signer": {"type": "string"}, "file_version": {"type": "string"}, "original_filename": {"type": "string"},
      "company": {"type": "string"}
    }},
    "PeImport": {"props": {
      "dll": {"type": "string"}, "function": {"type": "string"}, "delay": {"type": "int", "format": "flag"}
    }},
    "PeExport": {"props": {
      "function": {"type": "string"}, "ordinal": {"type": "int"}, "forwarder": {"type": "string"}
    }},
    "PeSection": {"props": {
      "size": {"type": "int"}, "virtual_size": {"type": "int"},
      "characteristics": {"type": "string", "format": "hex"}
    }},
    "PeRichEntry": {"props": {"product": {"type": "int"}, "build": {"type": "int"}, "count": {"type": "int"}}}
  },
  "edges": [
    {"from": "Blob", "rel": "HAS_PE", "to": "Pe", "display": "tree", "title": "PE"},
    {"from": "Pe", "rel": "HAS_IMPORT", "to": "PeImport"},
    {"from": "Pe", "rel": "HAS_EXPORT", "to": "PeExport"},
    {"from": "Pe", "rel": "HAS_SECTION", "to": "PeSection"},
    {"from": "Pe", "rel": "HAS_RICH_ENTRY", "to": "PeRichEntry"}
  ]
}
"""
BOOTIMAGE = """
{
  "name": "bootimage",
  "version": 1,
  "kinds": {
    "BootImage": {"props": {"authenticode_sha256": {"type": "string", "refs": [{"kind": "RevokedImage", "prop":
      "sha256", "title": "Revoked"}, {"kind": "DeniedHash", "prop": "sha256", "title": "Denied by a shim"}]},
      "machine": {"type": "string"}, "subsystem": {"type": "string"}, "signatures": {"type": "int"}, "signer":
      {"type": "string"}, "issuer": {"type": "string"}, "signature_matches": {"type": "int", "format": "flag"},
      "shim_version": {"type": "string"}, "sbat": {"type": "int", "format": "flag"}}},
    "SbatEntry": {"props": {"component": {"type": "string"}, "generation": {"type": "int"}, "level": {"type":
      "string", "refs": [{"kind": "RevokedSbat", "prop": "level", "title": "Revoked"}]}, "vendor": {"type": "string"},
      "package": {"type": "string"}, "version": {"type": "string"}, "url": {"type": "string"}}},
    "BootSigner": {"props": {"subject": {"type": "string"}, "issuer": {"type": "string"}, "not_before": {"type":
      "string"}, "not_after": {"type": "string"}, "role": {"type": "string"}, "sha256": {"type": "string", "refs":
      [{"kind": "RevokedCertificate", "prop": "sha256", "title": "Revoked"}, {"kind": "DeniedCertificate", "prop":
      "sha256", "title": "Denied by a shim"}]}}},
    "VendorCertificate": {"props": {"subject": {"type": "string"}, "issuer": {"type": "string"}, "not_before":
      {"type": "string"}, "not_after": {"type": "string"}, "sha256": {"type": "string"}}},
    "VendorHash": {"props": {"sha256": {"type": "string"}}},
    "DeniedCertificate": {"props": {"subject": {"type": "string"}, "issuer": {"type": "string"}, "not_before":
      {"type": "string"}, "not_after": {"type": "string"}, "sha256": {"type": "string"}}},
    "DeniedHash": {"props": {"sha256": {"type": "string"}}},
    "SbatPolicy": {"props": {"policy": {"type": "string"}, "component": {"type": "string"}, "generation": {"type":
      "int"}, "date": {"type": "string"}}}
  },
  "edges": [
    {"from": "Blob", "rel": "HAS_BOOT_IMAGE", "to": "BootImage", "display": "tree", "title": "Boot image"},
    {"from": "BootImage", "rel": "HAS_SBAT_ENTRY", "to": "SbatEntry"},
    {"from": "BootImage", "rel": "HAS_SIGNER", "to": "BootSigner"},
    {"from": "BootImage", "rel": "HAS_VENDOR_CERTIFICATE", "to": "VendorCertificate"},
    {"from": "BootImage", "rel": "HAS_VENDOR_HASH", "to": "VendorHash"},
    {"from": "BootImage", "rel": "HAS_DENIED_CERTIFICATE", "to": "DeniedCertificate"},
    {"from": "BootImage", "rel": "HAS_DENIED_HASH", "to": "DeniedHash"},
    {"from": "BootImage", "rel": "HAS_SBAT_POLICY", "to": "SbatPolicy"}
  ]
}
"""
REVOCATION = """
{
  "name": "revocation",
  "version": 1,
  "kinds": {
    "RevokedImage": {"props": {"sha256": {"type": "string"}, "machine": {"type": "string"}, "file": {"type":
      "string"}, "company": {"type": "string"}, "description": {"type": "string"}, "authority": {"type": "string"},
      "added": {"type": "string"}, "optional": {"type": "int", "format": "flag"}}},
    "RevokedCertificate": {"props": {"sha256": {"type": "string"}, "sha1": {"type": "string"}, "subject": {"type":
      "string"}, "issuer": {"type": "string"}, "not_before": {"type": "string"}, "not_after": {"type": "string"},
      "description": {"type": "string"}, "added": {"type": "string"}}},
    "RevokedSbat": {"props": {"level": {"type": "string"}, "component": {"type": "string"}, "generation": {"type":
      "int"}}},
    "RevokedSvn": {"props": {"application": {"type": "string"}, "version": {"type": "string"}, "file": {"type":
      "string"}, "description": {"type": "string"}, "added": {"type": "string"}}}
  },
  "edges": [
    {"from": "Blob", "rel": "HAS_REVOCATION", "to": "RevokedImage", "display": "table", "title": "Revocations"},
    {"from": "Blob", "rel": "HAS_REVOCATION", "to": "RevokedCertificate", "display": "table", "title": "Revocations"},
    {"from": "Blob", "rel": "HAS_REVOCATION", "to": "RevokedSbat", "display": "table", "title": "Revocations"},
    {"from": "Blob", "rel": "HAS_REVOCATION", "to": "RevokedSvn", "display": "table", "title": "Revocations"}
  ]
}
"""
STRINGS = """
{
  "name": "strings",
  "version": 1,
  "kinds": {"BinString": {"props": {"text": {"type": "string"}}}},
  "edges": [{"from": "Blob", "rel": "HAS_STRING", "to": "BinString", "display": "table", "title": "Strings"}]
}
"""


@pytest.mark.parametrize(
    "expected",
    [WINREG, SYMBOLS, ELF, PE, BOOTIMAGE, REVOCATION, STRINGS],
    ids=["winreg", "symbols", "elf", "pe", "bootimage", "revocation", "strings"],
)
def test_manifest_is_the_normative_one(expected):
    document = json.loads(expected)
    (manifest,) = [m for m in MANIFESTS if m.name == document["name"]]
    assert json.loads(manifest.to_json()) == document


def test_extractors_with_the_same_name_have_the_same_manifest():
    """The manifests are stored by name: the last one would win"""
    assert all(extractor.manifest in MANIFESTS for extractor in EXTRACTORS + ON_DEMAND)


def test_labels_and_entry_points_belong_to_one_manifest():
    labels = [kind for manifest in MANIFESTS for kind in manifest.kinds]
    rels = [rel for manifest in MANIFESTS for rel in {edge.rel for edge in manifest.entry_points}]
    assert len(set(labels)) == len(labels)
    assert len(set(rels)) == len(rels)


def test_manifests_are_published_for_fsck():
    (entry_point,) = entry_points(group="neogit.manifests", name="oswatcher-plugins")
    assert entry_point.load() is MANIFESTS

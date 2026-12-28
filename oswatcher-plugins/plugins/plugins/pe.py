# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Hardening, toolchain, signature, imports and exports of the PE files

The hardening flags have the meaning of checksec.py: https://github.com/Wenzel/checksec.py
"""

import re
import struct
from collections import defaultdict
from typing import DefaultDict, Dict, Iterator, List, Optional

import lief
from neogit.resource import Edge, Item, Manifest, Prop, Ref, Select, Source

from plugins.plugins.bootimage import Image
from plugins.plugins.elf import PropValue, enum_name, present, text, unique
from plugins.secure_boot import read_signers

DllFlag = lief.PE.OptionalHeader.DLL_CHARACTERISTICS
FileFlag = lief.PE.Header.CHARACTERISTICS
CNT_CODE = 0x20
MEM_EXECUTE = 0x20000000
EX_CET_COMPAT = 0x1
GUARD_EH_CONTINUATION = 0x400000
GUARD_XFG = 0x800000
# Where the standard library of Rust was compiled, in its panic messages. Not the pattern of elf: with the compiler of
# Microsoft these paths are relative, or below D:\os. Two patterns, because a search for a constant start is much faster
RUST_SOURCES = (
    re.compile(rb"library[/\\](?:alloc|core|std)[/\\]src[/\\][\w/\\]{1,80}\.rs"),
    re.compile(rb"/rustc/[0-9a-f]{40}[/\\]"),
)
VERSION_STRINGS = (
    ("OriginalFilename", "original_filename"),
    ("InternalName", "internal_name"),
    ("FileDescription", "description"),
    ("ProductName", "product"),
    ("CompanyName", "company"),
)
IN_POLICY = (Ref("CiFileRule", "digest", "In a code integrity policy"),)


def parse_pe(path: str):
    config = lief.PE.ParserConfig()
    config.parse_reloc = False
    try:
        return lief.PE.parse(path, config)
    except (IndexError, ValueError):
        # some damaged files, others give None
        return None


def _imports(pe) -> Iterator[Item]:
    for delay, libraries in enumerate((pe.imports, pe.delay_imports)):
        for library in libraries:
            dll = text(library.name).lower()
            for entry in library.entries:
                function = f"#{entry.ordinal}" if entry.is_ordinal else text(entry.name)
                yield Item("PeImport", f"{dll}!{function}", {"dll": dll, "function": function, "delay": delay})


def _exports(pe, data: bytes) -> Iterator[Item]:
    """Without lief, which gives the target of a forwarded export instead of its name"""

    def read_string(rva: int) -> str:
        start = pe.rva_to_offset(rva)
        return text(data[start : data.index(b"\0", start)])

    directory = pe.data_directory(lief.PE.DataDirectory.TYPES.EXPORT_TABLE)
    if not directory.rva:
        return
    try:
        base, functions_count, names_count, functions_rva, names_rva, indexes_rva = struct.unpack_from(
            "<6I", data, pe.rva_to_offset(directory.rva) + 16
        )
        functions = struct.unpack_from(f"<{functions_count}I", data, pe.rva_to_offset(functions_rva))
        name_rvas = struct.unpack_from(f"<{names_count}I", data, pe.rva_to_offset(names_rva))
        indexes = struct.unpack_from(f"<{names_count}H", data, pe.rva_to_offset(indexes_rva))
        names: DefaultDict[int, List[str]] = defaultdict(list)
        for name_rva, index in zip(name_rvas, indexes):
            names[index].append(read_string(name_rva))
        for index, rva in enumerate(functions):
            if not rva:
                continue
            ordinal = base + index
            forwarded = directory.rva <= rva < directory.rva + directory.size
            forwarder = read_string(rva) if forwarded else None
            for function in names.get(index, [f"#{ordinal}"]):
                yield Item(
                    "PeExport", function, present({"function": function, "ordinal": ordinal, "forwarder": forwarder})
                )
    except (struct.error, ValueError, OverflowError):
        # damaged table: keep what was read
        return


def _sections(pe) -> Iterator[Item]:
    for section in pe.sections:
        props: Dict[str, PropValue] = {
            "size": section.sizeof_raw_data,
            "virtual_size": section.virtual_size,
            "characteristics": f"{section.characteristics:#x}",
        }
        yield Item("PeSection", text(section.name), props)


def _rich_entries(pe) -> Iterator[Item]:
    if pe.has_rich_header:
        for entry in pe.rich_header.entries:
            props = {"product": entry.id, "build": entry.build_id, "count": entry.count}
            yield Item("PeRichEntry", f"{entry.id}.{entry.build_id}", props)


def _cet_compat(pe) -> int:
    for debug in pe.debug:
        if enum_name(debug.type) == "EX_DLLCHARACTERISTICS":
            content = bytes(pe.get_content_from_virtual_address(debug.addressof_rawdata, 4))
            return int.from_bytes(content, "little") & EX_CET_COMPAT
    return 0


def _pdb_name(pe, data: bytes) -> Optional[str]:
    # not CodeViewPDB.filename: it raises if it is not UTF-8, and lief does not read NB10 (before Visual Studio .NET)
    for debug in pe.debug:
        if enum_name(debug.type) == "CODEVIEW":
            content = data[debug.pointerto_rawdata : debug.pointerto_rawdata + debug.sizeof_data]
            start = {b"RSDS": 24, b"NB10": 16}.get(content[:4])
            if start:
                return text(content[start:].split(b"\0", 1)[0])
    return None


def _is_signed(pe, data: bytes) -> bool:
    # not has_signatures: it is false when lief cannot parse the signature
    directory = pe.data_directory(lief.PE.DataDirectory.TYPES.CERTIFICATE_TABLE)
    # the only directory with a file offset
    return bool(data[directory.rva : directory.rva + directory.size])


def _signer(pe) -> Dict[str, Optional[PropValue]]:
    # shortcut: lief 0.14.0 does not parse the signatures of sbsign (GRUB, the shim tools), so they have no signer: read
    # their certificates when secure boot is studied
    for signature in pe.signatures:
        for signer in signature.signers:
            if signer.cert is not None:
                return {"signer": text(signer.cert.subject), "issuer": text(signer.cert.issuer)}
    return {}


def _image(data: bytes) -> Optional[Image]:
    try:
        return Image(data)
    except (ValueError, struct.error):
        # lief reads some damaged files
        return None


def _signers(image: Optional[Image]) -> Iterator[Item]:
    """What a code integrity policy can name the signers of a file by, in one node per certificate"""
    try:
        for document in image.signatures() if image else ():
            for signer in read_signers(document):
                leaf = signer.chain[0]
                for certificate in signer.chain:
                    props = {
                        "subject": certificate.subject,
                        "issuer": certificate.issuer,
                        "role": "signer" if certificate is leaf else "chain",
                        "tbs_hash": certificate.tbs_hash,
                        "publisher": leaf.subject,
                        "oem": signer.oem,
                        "ekus": ", ".join(leaf.ekus),
                    }
                    yield Item("PeSigner", certificate.subject, present(props))
    except (ValueError, LookupError, struct.error, RuntimeError):
        # a damaged signature: keep what was read. `signed` tells that there is one
        return


def _version_info(pe) -> Dict[str, Optional[PropValue]]:
    if not pe.has_resources or not pe.resources_manager.has_version:
        return {}
    version = pe.resources_manager.version
    if not isinstance(version, lief.PE.ResourceVersion):
        # damaged
        return {}
    info: Dict[str, Optional[PropValue]] = {}
    if version.has_fixed_file_info:
        high, low = version.fixed_file_info.file_version_MS, version.fixed_file_info.file_version_LS
        info["file_version"] = f"{high >> 16}.{high & 0xFFFF}.{low >> 16}.{low & 0xFFFF}"
    if version.has_string_file_info:
        for language in version.string_file_info.langcode_items:
            for key, name in VERSION_STRINGS:
                value = text(language.items.get(key, "")).strip("\0 ")
                info[name] = info.get(name) or value
    return info


def _props(pe, data: bytes, image: Optional[Image]) -> Dict[str, PropValue]:
    header, optional = pe.header, pe.optional_header
    machine = enum_name(header.machine).lower()
    # its class, and so its fields, depend on the version. None without a load configuration
    config = pe.load_configuration
    guard_flags = getattr(config, "guard_flags", None)
    dynamic_base = optional.has(DllFlag.DYNAMIC_BASE)
    no_seh = optional.has(DllFlag.NO_SEH)
    props: Dict[str, Optional[PropValue]] = {
        "machine": machine,
        "subsystem": enum_name(optional.subsystem).lower(),
        "dll": int(header.has_characteristic(FileFlag.DLL)),
        "dynamic_base": int(dynamic_base),
        "nx_compat": int(optional.has(DllFlag.NX_COMPAT)),
        # Control Flow Guard needs ASLR
        "guard_cf": int(
            optional.has(DllFlag.GUARD_CF) and dynamic_base and not header.has_characteristic(FileFlag.RELOCS_STRIPPED)
        ),
        "force_integrity": int(optional.has(DllFlag.FORCE_INTEGRITY)),
        "appcontainer": int(optional.has(DllFlag.APPCONTAINER)),
        "no_seh": int(no_seh),
        "gs": int(bool(getattr(config, "security_cookie", 0))),
        "guard_flags": None if guard_flags is None else f"{int(guard_flags):#x}",
        "linker_version": f"{optional.major_linker_version}.{optional.minor_linker_version}",
        "timestamp": header.time_date_stamps,
        "reproducible": int(any(enum_name(debug.type) == "REPRO" for debug in pe.debug)),
        "managed": int(bool(pe.data_directory(lief.PE.DataDirectory.TYPES.CLR_RUNTIME_HEADER).rva)),
        "rust": int(any(pattern.search(data) for pattern in RUST_SOURCES)),
        "pdb_name": _pdb_name(pe, data),
        "signed": int(_is_signed(pe, data)),
        **_signer(pe),
        # what a code integrity policy, a catalog or a signature names the file by
        "authenticode_sha1": image.digest("sha1") if image else None,
        "authenticode_sha256": image.digest("sha256") if image else None,
        **_version_info(pe),
    }
    # the flags that only exist for some architectures
    if enum_name(optional.magic) == "PE32_PLUS":
        props["high_entropy_va"] = int(optional.has(DllFlag.HIGH_ENTROPY_VA))
        props["xfg"] = int(bool(int(guard_flags or 0) & GUARD_XFG))
        props["ehcont"] = int(bool(int(guard_flags or 0) & GUARD_EH_CONTINUATION))
    if machine in ("amd64", "i386"):
        props["cet_compat"] = _cet_compat(pe)
    if machine == "i386":
        props["safe_seh"] = int(
            bool(not no_seh and getattr(config, "se_handler_table", None) and getattr(config, "se_handler_count", None))
        )
    return present(props)


class PeExtractor:
    manifest = Manifest(
        name="pe",
        version=2,
        kinds={
            "Pe": {
                "machine": Prop("string"),
                "subsystem": Prop("string"),
                "dll": Prop("int", "flag"),
                "dynamic_base": Prop("int", "flag"),
                "high_entropy_va": Prop("int", "flag"),
                "nx_compat": Prop("int", "flag"),
                "guard_cf": Prop("int", "flag"),
                "force_integrity": Prop("int", "flag"),
                "appcontainer": Prop("int", "flag"),
                "no_seh": Prop("int", "flag"),
                "safe_seh": Prop("int", "flag"),
                "gs": Prop("int", "flag"),
                "cet_compat": Prop("int", "flag"),
                "xfg": Prop("int", "flag"),
                "ehcont": Prop("int", "flag"),
                "guard_flags": Prop("string", "hex"),
                "linker_version": Prop("string"),
                "timestamp": Prop("int"),
                "reproducible": Prop("int", "flag"),
                "managed": Prop("int", "flag"),
                "rust": Prop("int", "flag"),
                "pdb_name": Prop("string"),
                "signed": Prop("int", "flag"),
                "signer": Prop("string"),
                "issuer": Prop("string"),
                "authenticode_sha1": Prop("string", refs=IN_POLICY),
                "authenticode_sha256": Prop("string", refs=IN_POLICY),
                "file_version": Prop("string"),
                "original_filename": Prop("string"),
                "internal_name": Prop("string"),
                "description": Prop("string"),
                "product": Prop("string"),
                "company": Prop("string"),
            },
            "PeSigner": {
                "subject": Prop("string"),
                "issuer": Prop("string"),
                "role": Prop("string"),
                "tbs_hash": Prop("string", refs=(Ref("CiSigner", "tbs_hash", "In a code integrity policy"),)),
                "publisher": Prop("string"),
                "oem": Prop("string"),
                "ekus": Prop("string"),
            },
            "PeImport": {"dll": Prop("string"), "function": Prop("string"), "delay": Prop("int", "flag")},
            "PeExport": {"function": Prop("string"), "ordinal": Prop("int"), "forwarder": Prop("string")},
            "PeSection": {
                "size": Prop("int"),
                "virtual_size": Prop("int"),
                "characteristics": Prop("string", "hex"),
            },
            "PeRichEntry": {"product": Prop("int"), "build": Prop("int"), "count": Prop("int")},
        },
        edges=(
            Edge("Blob", "HAS_PE", "Pe", display="tree", title="PE"),
            Edge("Pe", "HAS_SIGNER", "PeSigner"),
            Edge("Pe", "HAS_IMPORT", "PeImport"),
            Edge("Pe", "HAS_EXPORT", "PeExport"),
            Edge("Pe", "HAS_SECTION", "PeSection"),
            Edge("Pe", "HAS_RICH_ENTRY", "PeRichEntry"),
        ),
    )
    # the second one is the name before libmagic 5.45
    select = Select(mime_types=("application/vnd.microsoft.portable-executable", "application/x-dosexec"))

    def extract(self, src: Source) -> Iterator[Item]:
        with src.local_path() as path:
            pe = parse_pe(str(path))
            data = path.read_bytes()
        # without code, it only has resources (.mui) or forwarded exports
        if pe is None or not any(s.characteristics & (CNT_CODE | MEM_EXECUTE) for s in pe.sections):
            return
        image = _image(data)
        children = [
            *unique(_signers(image)),
            *unique(_imports(pe)),
            *unique(_exports(pe, data)),
            *unique(_sections(pe)),
            *unique(_rich_entries(pe)),
        ]
        yield Item("Pe", "pe", _props(pe, data, image), children=children)

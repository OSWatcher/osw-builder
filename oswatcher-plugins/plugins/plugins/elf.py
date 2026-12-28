# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Hardening, toolchain, imports and exports of the ELF executables and shared objects

The hardening flags have the meaning of checksec.py: https://github.com/Wenzel/checksec.py
"""

import re
from collections import Counter
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional, Set, Union

import lief
from neogit.resource import Edge, Item, Manifest, Prop, Select, Source

# it prints a warning for each package note, in most binaries of a recent distribution
lief.logging.disable()  # type: ignore[attr-defined]

PropValue = Union[str, int]
Tag = lief.ELF.DYNAMIC_TAGS

# shortcut: relocatable objects are skipped, add "rel" when kernel modules are studied
FILE_TYPES = {"EXECUTABLE": "exec", "DYNAMIC": "dyn"}
SYMBOL_TYPES = {"GNU_IFUNC": "ifunc"}
SHN_UNDEF = 0
NT_GO_BUILD_ID = 4
# Where the standard library of Rust was compiled. It is in its panic messages, that stripping keeps
RUST_SOURCES = re.compile(rb"/rustc[-/][^\0]{1,60}/(library|src)/")
# A read of the canary, on x86-64: sub, xor, cmp or mov %fs:0x28,%rax. Not mov %rax,%fs:0x28, the start of the C library
# that sets it, nor a read before mov %rax,0x28(%rbx), pthread_create that gives it to the new thread: these are there
# whether there is a stack protector or not
CANARY_READ = re.compile(
    rb"\x64[\x48\x4c][\x2b\x33\x39\x3b\x8b][\x04\x0c\x14\x1c\x24\x2c\x34\x3c]\x25\x28\x00\x00\x00"
    rb"(?![\x48\x49\x4c\x4d]\x89[\x40-\x7f]\x28)",
    re.DOTALL,
)
PF_X = 1
# The functions that glibc has a checked variant of: __<name>_chk. Not poll, ppoll, inet_ntop and inet_pton, which got
# theirs years after the others: the binaries of an old distribution could not use it
FORTIFIABLE = frozenset(
    """
    asprintf confstr dprintf explicit_bzero fgets fgets_unlocked fgetws fgetws_unlocked fprintf fread fread_unlocked
    fwprintf getcwd getdomainname getgroups gethostname getlogin_r gets getwd longjmp _longjmp siglongjmp mbsnrtowcs
    mbsrtowcs mbstowcs memcpy memmove mempcpy memset memset_explicit obstack_printf obstack_vprintf pread pread64 printf
    ptsname_r read readlink readlinkat realpath recv recvfrom snprintf sprintf stpcpy stpncpy strcat strcpy strlcat
    strlcpy strncat strncpy swprintf syslog ttyname_r vasprintf vdprintf vfprintf vfwprintf vprintf vsnprintf vsprintf
    vswprintf vsyslog vwprintf wcpcpy wcpncpy wcrtomb wcscat wcscpy wcslcat wcslcpy wcsncat wcsncpy wcsnrtombs wcsrtombs
    wcstombs wctomb wmemcpy wmemmove wmempcpy wmemset wprintf
    """.split()
)
# as printed by readelf
SECTION_FLAGS = {
    0x1: "W",
    0x2: "A",
    0x4: "X",
    0x10: "M",
    0x20: "S",
    0x40: "I",
    0x80: "L",
    0x100: "O",
    0x200: "G",
    0x400: "T",
    0x800: "C",
}


def enum_name(value: Any) -> str:
    """AMD64 for MACHINE_TYPES.AMD64, or the number of a value that lief does not know"""
    try:
        return str(value).rsplit(".", 1)[-1]
    except RuntimeError:
        return f"{int(value):#x}"


def text(value: Union[str, bytes]) -> str:
    """lief returns bytes for what is not UTF-8"""
    return value if isinstance(value, str) else value.decode(errors="replace")


def present(props: Mapping[str, Optional[PropValue]]) -> Dict[str, PropValue]:
    return {name: value for name, value in props.items() if value is not None and value != ""}


def unique(items: Iterable[Item]) -> Iterator[Item]:
    """Drop the repeated items, and number the different ones of the same name"""
    seen: Set[Any] = set()
    names: Counter[str] = Counter()
    for item in items:
        key = (item.name, *item.props.items())
        if key in seen:
            continue
        seen.add(key)
        names[item.name] += 1
        number = names[item.name]
        yield item if number == 1 else Item(item.kind, f"{item.name} ({number})", item.props)


def parse_elf(path: str):
    # shortcut: a damaged file can crash or block lief, run it in another process when a capture has one
    config = lief.ELF.ParserConfig()
    config.parse_relocations = False
    config.parse_overlay = False
    # by default lief counts them with the relocations and the hash table, and misses thousands in some files
    config.count_mtd = lief.ELF.DYNSYM_COUNT_METHODS.SECTION
    elf = lief.ELF.parse(path, config)
    if elf and elf.has(Tag.SYMTAB) and not len(elf.dynamic_symbols):
        # no section headers
        config.count_mtd = lief.ELF.DYNSYM_COUNT_METHODS.AUTO
        elf = lief.ELF.parse(path, config)
    return elf


def _version(symbol) -> Optional[str]:
    if symbol.has_version and symbol.symbol_version.has_auxiliary_version:
        return text(symbol.symbol_version.symbol_version_auxiliary.name)
    return None


def _imports(elf) -> Iterator[Item]:
    for symbol in elf.dynamic_symbols:
        name = text(symbol.name)
        if name and symbol.shndx == SHN_UNDEF:
            version = _version(symbol)
            props = present({"symbol": name, "version": version})
            yield Item("ElfImport", f"{name}@{version}" if version else name, props)


def _exports(elf) -> Iterator[Item]:
    for symbol in elf.dynamic_symbols:
        name = text(symbol.name)
        if not name or symbol.shndx == SHN_UNDEF or enum_name(symbol.binding) == "LOCAL":
            continue
        if enum_name(symbol.visibility) in ("HIDDEN", "INTERNAL"):
            continue
        version = _version(symbol)
        # old linkers define a symbol for each version
        if name == version:
            continue
        symbol_type = enum_name(symbol.type)
        props = {"symbol": name, "version": version, "type": SYMBOL_TYPES.get(symbol_type, symbol_type.lower())}
        yield Item("ElfExport", f"{name}@{version}" if version else name, present(props))


def _sections(elf) -> Iterator[Item]:
    for section in elf.sections:
        if section.name:
            flags = "".join(letter for flag, letter in SECTION_FLAGS.items() if int(section.flags) & flag)
            yield Item("ElfSection", text(section.name), present({"size": section.size, "flags": flags}))


def _relro(elf) -> str:
    if not elf.has(lief.ELF.SEGMENT_TYPES.GNU_RELRO):
        return "none"
    flags, flags_1 = elf.get(Tag.FLAGS), elf.get(Tag.FLAGS_1)
    now = (flags and flags.has(lief.ELF.DYNAMIC_FLAGS.BIND_NOW)) or (
        flags_1 and flags_1.has(lief.ELF.DYNAMIC_FLAGS_1.NOW)
    )
    return "full" if now else "partial"


def _build_id(elf) -> Optional[str]:
    for note in elf.notes:
        if enum_name(note.type) == "GNU_BUILD_ID":
            return bytes(note.description).hex()
    return None


def _is_go(elf) -> bool:
    """The linker of Go stores its own build ID, in a note of its own: .note.go.buildid"""
    # the type first: lief raises on the names of the notes of annobin (Fedora, CentOS), that are not UTF-8
    return any(note.original_type == NT_GO_BUILD_ID and note.name == "Go" for note in elf.notes)


def _stack(elf) -> str:
    header = elf.get(lief.ELF.SEGMENT_TYPES.GNU_STACK)
    if header is None:
        # the kernel decides, by architecture
        return "no header"
    return "executable" if int(header.flags) & PF_X else "not executable"


def _has_canary(names: Set[str], machine: str, elf, image: bytes) -> bool:
    """Is there a function with a stack protector?

    A static program, or one whose only such function never returns, does not name what is called when the check fails.
    """
    if not names.isdisjoint(("__stack_chk_fail", "__intel_security_cookie")):
        return True
    code = elf.get_section(".text") if machine == "x86_64" else None
    return code is not None and bool(CANARY_READ.search(image, code.offset, code.offset + code.size))


def _x86_features(elf) -> Set[str]:
    return {
        enum_name(feature)
        for note in elf.notes
        if isinstance(note, lief.ELF.NoteGnuProperty)
        for prop in note.properties
        if isinstance(prop, lief.ELF.X86Features)
        for _, feature in prop.features
    }


def _comment(elf) -> Optional[str]:
    section = elf.get_section(".comment")
    if section is None:
        return None
    # one string per compiler that built an object file
    strings = bytes(section.content).decode(errors="replace").split("\0")
    return "; ".join(dict.fromkeys(filter(None, strings)))


def _interp(elf) -> Optional[str]:
    # not elf.interpreter, which raises if it is not UTF-8
    segment = elf.get(lief.ELF.SEGMENT_TYPES.INTERP)
    return text(bytes(segment.content).split(b"\0", 1)[0]) if segment else None


def _section_size(elf, name: str) -> Optional[int]:
    # the first section is always there, and empty
    return sum(s.size for s in elf.sections if s.name == name) if len(elf.sections) > 1 else None


def _init_array(elf) -> int:
    # not ctor_functions, which has DT_INIT too
    size = elf.get(Tag.INIT_ARRAYSZ)
    section = elf.get_section(".init_array")
    pointer = 8 if enum_name(elf.header.identity_class) == "CLASS64" else 4
    # a static executable has no dynamic entries
    return (size.value if size else section.size if section else 0) // pointer


def _props(elf, file_type: str, image: bytes) -> Dict[str, PropValue]:
    machine = enum_name(elf.header.machine_type).lower()
    symbols = [(text(s.name), s) for s in elf.dynamic_symbols] + [(text(s.name), s) for s in elf.static_symbols]
    names = {name for name, _ in symbols}
    imports = {text(s.name) for s in elf.dynamic_symbols if s.shndx == SHN_UNDEF}
    # .symtab repeats the ones of .dynsym, with their version in the name
    ifuncs = {(name.split("@")[0], s.value) for name, s in symbols if enum_name(s.type) == "GNU_IFUNC"}
    executable = file_type == "exec" or elf.has(Tag.DEBUG)
    rpath, runpath = elf.get(Tag.RPATH), elf.get(Tag.RUNPATH)
    props: Dict[str, Optional[PropValue]] = {
        "type": file_type,
        "machine": machine,
        # does not apply to a shared library
        "pie": int(file_type == "dyn") if executable else None,
        "relro": _relro(elf),
        "canary": int(_has_canary(names, machine, elf, image)),
        "stack": _stack(elf),
        "fortified": sum(s.shndx == SHN_UNDEF and text(s.name).endswith("_chk") for s in elf.dynamic_symbols),
        "fortifiable": len(imports & FORTIFIABLE),
        "rpath": text(rpath.rpath) if rpath else None,
        "runpath": text(runpath.runpath) if runpath else None,
        "interp": _interp(elf),
        "build_id": _build_id(elf),
        "comment": _comment(elf),
        "go": int(_is_go(elf)),
        "rust": int(bool(RUST_SOURCES.search(image))),
        "ifunc": len(ifuncs),
        "init_array": _init_array(elf),
        "text_size": _section_size(elf, ".text"),
        "bss_size": _section_size(elf, ".bss"),
        "stripped": int(not len(elf.static_symbols)),
    }
    if machine in ("x86_64", "i386"):
        features = _x86_features(elf)
        props |= {"cet_ibt": int("IBT" in features), "cet_shstk": int("SHSTK" in features)}
    return present(props)


class ElfExtractor:
    manifest = Manifest(
        name="elf",
        version=4,
        kinds={
            "Elf": {
                "type": Prop("string"),
                "machine": Prop("string"),
                "pie": Prop("int", "flag"),
                "relro": Prop("string"),
                "canary": Prop("int", "flag"),
                "stack": Prop("string"),
                "fortified": Prop("int"),
                "fortifiable": Prop("int"),
                "cet_ibt": Prop("int", "flag"),
                "cet_shstk": Prop("int", "flag"),
                "rpath": Prop("string"),
                "runpath": Prop("string"),
                "interp": Prop("string"),
                "build_id": Prop("string"),
                "comment": Prop("string"),
                "go": Prop("int", "flag"),
                "rust": Prop("int", "flag"),
                "ifunc": Prop("int"),
                "init_array": Prop("int"),
                "text_size": Prop("int"),
                "bss_size": Prop("int"),
                "stripped": Prop("int", "flag"),
            },
            "ElfNeeded": {"lib": Prop("string")},
            "ElfImport": {"symbol": Prop("string"), "version": Prop("string")},
            "ElfExport": {"symbol": Prop("string"), "version": Prop("string"), "type": Prop("string")},
            "ElfSection": {"size": Prop("int"), "flags": Prop("string")},
        },
        edges=(
            Edge("Blob", "HAS_ELF", "Elf", display="tree", title="ELF"),
            Edge("Elf", "HAS_NEEDED", "ElfNeeded"),
            Edge("Elf", "HAS_IMPORT", "ElfImport"),
            Edge("Elf", "HAS_EXPORT", "ElfExport"),
            Edge("Elf", "HAS_SECTION", "ElfSection"),
        ),
    )
    select = Select(mime_types=("application/x-executable", "application/x-pie-executable", "application/x-sharedlib"))

    def extract(self, src: Source) -> Iterator[Item]:
        with src.local_path() as path:
            elf = parse_elf(str(path))
            image = path.read_bytes()
        file_type = elf and FILE_TYPES.get(enum_name(elf.header.file_type))
        if not file_type:
            return
        children = [
            *unique(Item("ElfNeeded", text(lib), {"lib": text(lib)}) for lib in elf.libraries),
            *unique(_imports(elf)),
            *unique(_exports(elf)),
            *unique(_sections(elf)),
        ]
        yield Item("Elf", "elf", _props(elf, file_type, image), children=children)

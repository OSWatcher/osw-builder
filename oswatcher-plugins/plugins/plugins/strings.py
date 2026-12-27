# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Strings in the read-only data of the ELF and PE files. Too many to extract them from every release"""

import re
from hashlib import sha256
from pathlib import Path
from typing import Iterator

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source

from plugins.plugins.elf import ElfExtractor, parse_elf, text
from plugins.plugins.pe import PeExtractor, parse_pe

MAX_LENGTH = 200
# shortcut: Go and Rust do not end their strings with a zero, so many come as one: split them when they are studied
ASCII = re.compile(rb"[ -~]{6,}")
UTF_16 = re.compile(rb"(?:[ -~]\0){6,}")


def _read_strings(path: Path) -> Iterator[str]:
    elf = parse_elf(str(path))
    if elf is not None:
        for section in elf.sections:
            if text(section.name).startswith(".rodata"):
                yield from (match.decode() for match in ASCII.findall(bytes(section.content)))
        return
    pe = parse_pe(str(path))
    if pe is None:
        return
    # shortcut: the old Windows binaries have their strings in .text, read it too when they are studied
    for section in pe.sections:
        if text(section.name) == ".rdata":
            content = bytes(section.content)
            yield from (match.decode() for match in ASCII.findall(content))
            yield from (match.decode("utf-16-le") for match in UTF_16.findall(content))


def _cut(string: str) -> str:
    if len(string) <= MAX_LENGTH:
        return string
    return f"{string[:MAX_LENGTH]}~{sha256(string.encode()).hexdigest()[:8]}"


class StringsExtractor:
    manifest = Manifest(
        name="strings",
        version=1,
        kinds={"BinString": {"text": Prop("string")}},
        edges=(Edge("Blob", "HAS_STRING", "BinString", display="table", title="Strings"),),
    )
    select = Select(mime_types=ElfExtractor.select.mime_types + PeExtractor.select.mime_types)

    def extract(self, src: Source) -> Iterator[Item]:
        with src.local_path() as path:
            strings = dict.fromkeys(map(_cut, _read_strings(path)))
        for string in strings:
            yield Item("BinString", string, {"text": string})

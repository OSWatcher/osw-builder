# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Readers of Linux configuration files, shared by the extractors of what is in them. The files are untrusted"""

from collections import Counter
from typing import Counter as CounterType
from typing import Dict, Iterable, Iterator, List, Sequence, Set, Tuple
from xml.etree.ElementTree import Element, TreeBuilder
from xml.parsers.expat import ExpatError, ParserCreate

from neogit.resource import Source, Unavailable

BLANKS = " \t\r\n"


def read_text(src: Source) -> str:
    with src.local_path() as path:
        return path.read_text(encoding="utf-8-sig", errors="replace")


def overriding(files: Iterable[Source], folders: Sequence[str]) -> List[Source]:
    """The files that count, in the order of their names: one in a folder hides those with its name in the next ones"""
    by_name: Dict[str, Source] = {}
    for folder in folders:
        for file in files:
            if str(file.path.parent) == folder:
                by_name.setdefault(file.path.name, file)
    return [by_name[name] for name in sorted(by_name)]


def numbered(names: Iterable[str]) -> Iterator[str]:
    """Edge names must be unique: a, a, b becomes a, a#2, b"""
    counts: CounterType[str] = Counter()
    used: Set[str] = set()
    for name in names:
        counts[name] += 1
        unique = name if counts[name] == 1 else f"{name}#{counts[name]}"
        # a file can also have a name that ends with #2
        while unique in used:
            counts[name] += 1
            unique = f"{name}#{counts[name]}"
        used.add(unique)
        yield unique


def parse_xml(data: bytes) -> Element:
    """The root of a document. Its DTD is not loaded, and a document that declares entities is refused"""

    def refuse_entity(name, *_):
        raise Unavailable(f"the document declares the entity {name}")

    builder = TreeBuilder()
    # not ElementTree.XMLParser, which expands the entities of the document
    parser = ParserCreate()
    parser.EntityDeclHandler = refuse_entity
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
    except (ExpatError, LookupError, ValueError) as e:
        raise Unavailable(f"not an XML document: {e}") from e
    return builder.close()


def read_xml(src: Source, root_tag: str) -> Element:
    with src.local_path() as path:
        root = parse_xml(path.read_bytes())
    if root.tag != root_tag:
        raise Unavailable(f"the root element is {root.tag}, not {root_tag}")
    return root


def _unit_lines(text: str) -> Iterator[str]:
    """Lines without the comments, and with the continued ones joined"""
    parts: List[str] = []
    for line in text.split("\n"):
        line = line.lstrip(BLANKS)
        # also between two continued lines
        if line.startswith(("#", ";")):
            continue
        if (len(line) - len(line.rstrip("\\"))) % 2:
            parts.append(line[:-1] + " ")
            continue
        yield "".join([*parts, line]).strip(BLANKS)
        parts.clear()
    yield "".join(parts).strip(BLANKS)


def parse_unit(text: str) -> Dict[str, List[Tuple[str, str]]]:
    """The assignments of each section, in the order of the file. The parts of a repeated section are merged

    Like config_parse() of systemd, ignores the lines without '=' and the ones before the first section.
    """
    sections: Dict[str, List[Tuple[str, str]]] = {}
    assignments: List[Tuple[str, str]] = []
    for line in _unit_lines(text):
        if line.startswith("["):
            if not line.endswith("]"):
                raise Unavailable(f"invalid section header: {line[:80]}")
            assignments = sections.setdefault(line[1:-1], [])
        elif "=" in line:
            key, _, value = line.partition("=")
            assignments.append((key.rstrip(BLANKS), value.lstrip(BLANKS)))
    return sections

# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""A toy extractor: the proof that a new resource kind is one file"""

from configparser import RawConfigParser
from typing import Iterator

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source


class IniExtractor:
    manifest = Manifest(
        name="ini",
        version=1,
        kinds={"IniFile": {}, "IniSection": {}, "IniKey": {"value": Prop("string")}},
        edges=(
            Edge("Blob", "HAS_INI", "IniFile", display="tree", title="INI"),
            Edge("IniFile", "HAS_SECTION", "IniSection"),
            Edge("IniSection", "HAS_KEY", "IniKey"),
        ),
    )
    select = Select(paths=("*.ini",))

    def extract(self, src: Source) -> Iterator[Item]:
        # no section can have an empty name: [DEFAULT] becomes a section like the others
        parser = RawConfigParser(default_section="", strict=False, allow_no_value=True)
        parser.optionxform = str  # type: ignore[assignment, method-assign]  # keep the case of the keys
        with src.local_path() as path:
            parser.read_string(path.read_text(encoding="utf-8"))
        yield Item(
            "IniFile",
            "ini",
            children=(
                Item(
                    "IniSection",
                    section,
                    children=(Item("IniKey", key, {"value": value or ""}) for key, value in parser.items(section)),
                )
                for section in parser.sections()
            ),
        )

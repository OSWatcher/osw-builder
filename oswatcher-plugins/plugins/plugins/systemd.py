# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Units of the systemd system manager"""

from typing import Iterator

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source

from plugins.linux_config import numbered, parse_unit, read_text

FOLDERS = ("/usr/lib/systemd/system", "/lib/systemd/system", "/etc/systemd/system")
TYPES = ("service", "socket", "timer", "path", "mount")


class SystemdExtractor:
    manifest = Manifest(
        name="systemd",
        version=1,
        kinds={"UnitSection": {}, "UnitDirective": {"key": Prop("string"), "value": Prop("string")}},
        edges=(
            Edge("Blob", "HAS_UNIT_SECTION", "UnitSection", display="tree", title="Unit"),
            Edge("UnitSection", "HAS_UNIT_DIRECTIVE", "UnitDirective"),
        ),
    )
    # shortcut: no drop-in directories (foo.service.d/*.conf), add them when the units that they change matter
    select = Select(paths=tuple(f"{folder}/*.{suffix}" for folder in FOLDERS for suffix in TYPES))

    def extract(self, src: Source) -> Iterator[Item]:
        for section, assignments in parse_unit(read_text(src)).items():
            names = numbered(key for key, _ in assignments)
            yield Item(
                "UnitSection",
                section,
                children=[
                    Item("UnitDirective", name, {"key": key, "value": value})
                    for name, (key, value) in zip(names, assignments)
                ],
            )

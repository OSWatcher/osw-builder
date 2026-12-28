# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Who can run what as somebody else with sudo"""

import re
from pathlib import PurePosixPath
from typing import Iterator, Mapping, Sequence, Set

from attrs import evolve
from neogit.resource import Edge, Item, Manifest, Prop, Select, Source

from plugins.linux_config import numbered, read_text

# The first one that exists. /usr/etc is where openSUSE has the files of the packages
MAIN = ("/etc/sudoers", "/usr/etc/sudoers")
# #1000 is a user, #include and #includedir are commands
COMMENT = re.compile(r"(?<!\\)#(?!\d|include).*")
INCLUDE = re.compile(r"[@#]include(?P<is_directory>dir)?\s+(?P<path>.+)")
SKIPPED = re.compile(r"(User|Runas|Host|Cmnd|Cmd)_Alias\s")
DEFAULTS = re.compile(r"Defaults(?P<scope>[@:!>]\S+)?\s+(?P<settings>.*)")
COMMAND = re.compile(r"(?:\((?P<runas>[^)]*)\)\s*)?(?P<tags>(?:[A-Z_]+:\s*)*)(?P<command>.+)")
# not the ones in quotes or in parentheses
COMMA = re.compile(r""",\s*(?=(?:[^"]*"[^"]*")*[^"]*$)(?![^(]*\))""")


def _lines(text: str) -> Iterator[str]:
    for line in text.replace("\\\n", " ").split("\n"):
        if line := COMMENT.sub("", line).strip():
            yield line


def _read(files: Mapping[PurePosixPath, Source], path: PurePosixPath, seen: Set[PurePosixPath]) -> Iterator[Item]:
    """What a file says, and the ones that it includes, in the order in which sudo reads them"""
    # shortcut: the aliases are not replaced by what they stand for, do it when a distribution defines some
    if path not in files or path in seen:
        return
    seen.add(path)
    for line in _lines(read_text(files[path])):
        if include := INCLUDE.match(line):
            target = path.parent / include["path"].strip('"')
            if not include["is_directory"]:
                yield from _read(files, target, seen)
                continue
            for file in sorted(files):
                # like sudo, ignore the backups and the files of package managers
                if file.parent == target and "." not in file.name and not file.name.endswith("~"):
                    yield from _read(files, file, seen)
        elif not SKIPPED.match(line):
            yield from _parse(line, str(path))


def _parse(line: str, file: str) -> Iterator[Item]:
    if match := DEFAULTS.fullmatch(line):
        scope = match["scope"] or ""
        for setting in COMMA.split(match["settings"]):
            setting = re.sub(r"\s*([-+]?=)\s*", r"\1", setting.strip())
            props = {"setting": setting, "file": file}
            yield Item("SudoDefault", f"Defaults{scope} {setting}", {**props, "scope": scope} if scope else props)
        return
    who_and_host, separator, commands = line.partition("=")
    # "a, b ALL": the last word is the host
    who, _, host = re.sub(r"\s*,\s*", ",", who_and_host.strip()).replace("\t", " ").rpartition(" ")
    if not separator or not who:
        return
    who = who.strip()
    # they go on with the next commands of the line
    runas, nopasswd = "root", 0
    for command in COMMA.split(commands.strip()):
        match = COMMAND.fullmatch(command.strip())
        if not match:
            continue
        if match["runas"] is not None:
            runas = match["runas"].replace(" ", "")
        if "PASSWD:" in match["tags"]:
            nopasswd = int("NOPASSWD:" in match["tags"])
        yield Item(
            "SudoRule",
            f"{who} {host}=({runas}) {'NOPASSWD: ' * nopasswd}{match['command']}",
            {
                "who": who,
                "host": host,
                "runas": runas,
                "nopasswd": nopasswd,
                "command": match["command"],
                "file": file,
            },
        )


class SudoExtractor:
    """The rules that count: the files that nothing includes, such as a copy in /usr/share, are not read"""

    manifest = Manifest(
        name="sudo",
        version=2,
        kinds={
            "SudoRule": {
                "who": Prop("string"),
                "host": Prop("string"),
                "runas": Prop("string"),
                "nopasswd": Prop("int", format="flag"),
                "command": Prop("string"),
                "file": Prop("string"),
            },
            # they can change what the rules mean: "ALL ALL=(ALL) ALL" with targetpw asks for the password of root
            "SudoDefault": {"scope": Prop("string"), "setting": Prop("string"), "file": Prop("string")},
        },
        edges=(
            Edge("Tree", "HAS_SUDO_RULE", "SudoRule", display="table", title="Sudo rules"),
            Edge("Tree", "HAS_SUDO_DEFAULT", "SudoDefault", display="table", title="Sudo defaults"),
        ),
    )
    select = Select(paths=tuple(f"{path}{more}" for path in MAIN for more in ("", ".d/*")))

    def extract_tree(self, files: Sequence[Source]) -> Iterator[Item]:
        by_path = {file.path: file for file in files}
        main = next((path for path in map(PurePosixPath, MAIN) if path in by_path), None)
        if main:
            items = list(_read(by_path, main, set()))
            yield from (evolve(item, name=name) for name, item in zip(numbered(item.name for item in items), items))

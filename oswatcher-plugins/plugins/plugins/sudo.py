# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Who can run what as somebody else with sudo"""

import re
from typing import Dict, Iterator, List

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source

from plugins.linux_config import numbered, read_text

# #1000 is a user, #include and #includedir are commands
COMMENT = re.compile(r"(?<!\\)#(?!\d|include).*")
SKIPPED = re.compile(r"[@#]include|(User|Runas|Host|Cmnd|Cmd)_Alias\s")
DEFAULTS = re.compile(r"Defaults(?P<scope>[@:!>]\S+)?\s+(?P<settings>.*)")
COMMAND = re.compile(r"(?:\((?P<runas>[^)]*)\)\s*)?(?P<tags>(?:[A-Z_]+:\s*)*)(?P<command>.+)")
# not the ones in quotes or in parentheses
COMMA = re.compile(r""",\s*(?=(?:[^"]*"[^"]*")*[^"]*$)(?![^(]*\))""")


def parse_sudoers(text: str) -> Iterator[Item]:
    # shortcut: the aliases are not replaced by what they stand for, do it when a distribution defines some
    rules: List[Dict[str, str | int]] = []
    defaults: List[Dict[str, str]] = []
    for line in text.replace("\\\n", " ").split("\n"):
        line = COMMENT.sub("", line).strip()
        if SKIPPED.match(line):
            continue
        if match := DEFAULTS.fullmatch(line):
            scope = {"scope": match["scope"]} if match["scope"] else {}
            defaults += [
                {**scope, "setting": re.sub(r"\s*([-+]?=)\s*", r"\1", setting.strip())}
                for setting in COMMA.split(match["settings"])
            ]
            continue
        who_and_host, separator, commands = line.partition("=")
        # "a, b ALL": the last word is the host
        who, _, host = re.sub(r"\s*,\s*", ",", who_and_host.strip()).replace("\t", " ").rpartition(" ")
        if not separator or not who:
            continue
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
            rules.append(
                {"who": who.strip(), "host": host, "runas": runas, "nopasswd": nopasswd, "command": match["command"]}
            )
    names = [
        f"{rule['who']} {rule['host']}=({rule['runas']}) {'NOPASSWD: ' * bool(rule['nopasswd'])}{rule['command']}"
        for rule in rules
    ]
    yield from (Item("SudoRule", name, rule) for name, rule in zip(numbered(names), rules))
    names = [f"Defaults{setting.get('scope', '')} {setting['setting']}" for setting in defaults]
    yield from (Item("SudoDefault", name, setting) for name, setting in zip(numbered(names), defaults))


class SudoExtractor:
    manifest = Manifest(
        name="sudo",
        version=1,
        kinds={
            "SudoRule": {
                "who": Prop("string"),
                "host": Prop("string"),
                "runas": Prop("string"),
                "nopasswd": Prop("int", format="flag"),
                "command": Prop("string"),
            },
            # they can change what the rules mean: "ALL ALL=(ALL) ALL" with targetpw asks for the password of root
            "SudoDefault": {"scope": Prop("string"), "setting": Prop("string")},
        },
        edges=(
            Edge("Blob", "HAS_SUDO_RULE", "SudoRule", display="table", title="Sudo rules"),
            Edge("Blob", "HAS_SUDO_DEFAULT", "SudoDefault", display="table", title="Sudo defaults"),
        ),
    )
    # /usr/etc is where openSUSE has the files of the packages
    select = Select(paths=("/etc/sudoers", "/etc/sudoers.d/*", "/usr/etc/sudoers", "/usr/etc/sudoers.d/*"))

    def extract(self, src: Source) -> Iterator[Item]:
        # like sudo, ignore the backups and the files of package managers
        if "." not in src.path.name and not src.path.name.endswith("~"):
            yield from parse_sudoers(read_text(src))

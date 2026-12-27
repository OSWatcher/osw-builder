# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""What makes the Linux kernel load a module, and what modprobe is told to do about it"""

import re
from collections import defaultdict
from typing import DefaultDict, Iterator, Set, Tuple

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source

from plugins.linux_config import numbered, read_text

# The aliases of a device bus are <bus>:<device>. The ones that the kernel requests by name start with one of these
TRIGGERS = (
    "binfmt",
    "block-major",
    "bt-proto",
    "can-proto",
    "char-major",
    "crypto",
    "dm",
    "ematch-kind",
    "fs",
    "irda-dongle",
    "md",
    "net-act",
    "net-cls",
    "net-dccp-ccid",
    "net-pf",
    "net-sch",
    "netdev",
    "nf-flowtable",
    "nf-logger",
    "nf-nat-helper",
    "nf_conntrack",
    "nfct-helper",
    "nfnetlink",
    "nfs-layouttype",
    "nft",
    "nvmet-transport",
    "ppp-compress",
    "pppox-proto",
    "rdma",
    "rpc-auth",
    "rtnl",
    "snd",
    "sound",
    "tcp-ulp",
    "team-mode",
    "tty-ldisc",
    "vport-type",
    "w1-family",
    "xfrm",
)
# acpi*:PNP0C0A:*, nfs-layouttype4-1, crypto-aes
TRIGGER_CLASS = re.compile(rf"([\w-]+)\*?:|({'|'.join(TRIGGERS)})(?=[-\d])")  # noqa: E231
# mostly other names of a module: sha1, ipt_LOG
OTHER = "other"

COMMANDS = ("alias", "blacklist", "install", "options", "remove", "softdep", "weakdep")


def parse_aliases(text: str) -> Iterator[Item]:
    classes: DefaultDict[str, Set[Tuple[str, str]]] = defaultdict(set)
    for line in text.split("\n"):
        if line.startswith("alias "):
            pattern, _, module = line[len("alias ") :].strip().rpartition(" ")
            match = TRIGGER_CLASS.match(pattern)
            if pattern:
                classes[(match[1] or match[2]) if match else OTHER].add((pattern, module))
    for name, aliases in sorted(classes.items()):
        # several modules can have the same alias: modprobe loads them all
        ordered = sorted(aliases)
        yield Item(
            "KmodAliasClass",
            name,
            children=(
                Item("KmodAlias", unique, {"alias": pattern, "module": module})
                for unique, (pattern, module) in zip(numbered(pattern for pattern, _ in ordered), ordered)
            ),
        )


def parse_rules(text: str) -> Iterator[Item]:
    rules = {}
    for line in text.replace("\\\n", "").split("\n"):
        words = line.split(None, 2)
        # like modprobe, ignore what is not a command
        if len(words) < 2 or words[0] not in COMMANDS:
            continue
        command, target = words[:2]
        # what follows the target of a blacklist is ignored too
        args = words[2].rstrip() if len(words) == 3 and command != "blacklist" else ""
        rules[command, target, args] = {"command": command, "target": target, "args": args}
    names = numbered(f"{command} {target}" for command, target, _ in rules)
    for name, props in zip(names, rules.values()):
        yield Item("ModprobeRule", name, props)


class KmodExtractor:
    manifest = Manifest(
        name="kmod",
        version=1,
        kinds={
            "KmodAliasClass": {},
            "KmodAlias": {"alias": Prop("string"), "module": Prop("string")},
            "ModprobeRule": {"command": Prop("string"), "target": Prop("string"), "args": Prop("string")},
        },
        edges=(
            Edge("Blob", "HAS_KMOD_ALIASES", "KmodAliasClass", display="tree", title="Module aliases"),
            Edge("KmodAliasClass", "HAS_KMOD_ALIAS", "KmodAlias"),
            Edge("Blob", "HAS_MODPROBE_RULE", "ModprobeRule", display="table", title="Modprobe rules"),
        ),
    )
    select = Select(
        paths=(
            "/lib/modules/*/modules.alias",
            "/usr/lib/modules/*/modules.alias",
            "/etc/modprobe.d/*",
            "/lib/modprobe.d/*.conf",
            "/usr/lib/modprobe.d/*.conf",
        )
    )

    def extract(self, src: Source) -> Iterator[Item]:
        if src.path.name.lower() == "modules.alias":
            yield from parse_aliases(read_text(src))
        # Before 2009, the files of /etc/modprobe.d had no extension. The others are backups
        elif src.path.suffix.lower() in ("", ".conf"):
            yield from parse_rules(read_text(src))

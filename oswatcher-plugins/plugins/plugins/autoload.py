# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Which modules the Linux kernel loads by itself when it needs a protocol, a filesystem..., if modprobe agrees"""

import re
from collections import defaultdict
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import DefaultDict, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source

from plugins.linux_config import overriding, read_text
from plugins.plugins.kmod import TRIGGER_CLASS, parse_rules

# How an ordinary user can make the kernel ask for a class of modules. This is an upper bound, made by hand from the
# callers of request_module(): the kernel can check a capability first, and sysctl, seccomp or an LSM can forbid the
# rest. "other" is for a device node, a program to run, or another part of the kernel
REACH = {
    # socket(), bind() and setsockopt() on one
    **dict.fromkeys(("algif", "bt-proto", "can-proto", "net-dccp-ccid", "net-pf", "pppox-proto"), "socket"),
    # mount(): root of a user namespace, only for some filesystems
    **dict.fromkeys(("fs", "nfs-layouttype", "rpc-auth"), "mount"),
    # ioctl(TIOCSETD), unless dev.tty.ldisc_autoload is 0
    "tty-ldisc": "tty",
    # CAP_NET_ADMIN, that the root of a user namespace has on its own network
    **dict.fromkeys(
        (
            "ematch-kind",
            "net-act",
            "net-cls",
            "net-sch",
            "netdev",
            "nf-flowtable",
            "nf-logger",
            "nf-nat-helper",
            "nf_conntrack",
            "nfct-helper",
            "nfnetlink",
            "nft",
            "rtnl",
            "tcp-ulp",
            "team-mode",
            "vport-type",
            "xfrm",
        ),
        "netlink admin",
    ),
}
# AF_ALG asks for a module by its name, algif-<type>: there is no alias to find
ALGIF = "algif"
# So does traffic control before Linux 6.9, which gave its modules an alias: act_<kind>, then net-act-<kind>
TRAFFIC_CONTROL = {"act": "net-act", "cls": "net-cls", "sch": "net-sch"}
# What still has no alias, because it is not the name of a kind: parts of other modules, and teql0
NOT_A_KIND = re.compile("act_meta_|sch_mqprio_lib|sch_teql")

# Before Linux 5.2, modules.builtin only has the names of what is built in, not the aliases. These are the modules that
# the distributions built in, among those with an alias for a socket, a filesystem or a tty
BUILTIN_ALIASES = {
    "af_alg": ("net-pf-38",),
    "af_packet": ("net-pf-17",),
    "autofs4": ("fs-autofs",),
    "cn": ("net-pf-16-proto-11",),
    "configfs": ("fs-configfs",),
    "drop_monitor": ("net-pf-16-proto-16-family-NET_DM",),
    "ecryptfs": ("fs-ecryptfs",),
    "efivarfs": ("fs-efivarfs",),
    "ext4": ("fs-ext2", "fs-ext3", "fs-ext4"),
    "fuse": ("fs-fuse", "fs-fuseblk", "fs-fusectl"),
    "ipv6": ("net-pf-10",),
    "serport": ("tty-ldisc-2",),
    "squashfs": ("fs-squashfs",),
    "unix": ("net-pf-1",),
    "vfat": ("fs-vfat",),
    "xfrm_user": ("net-pf-16-proto-6",),
}

# The kernel gave another name to the same module: a row has the last one, or it would be removed and added
RENAMED = {
    ("fs", "overlayfs"): "overlay",
    ("net-pf", "af_802154"): "ieee802154_socket",
    ("net-pf", "af_rxrpc"): "rxrpc",
    ("net-pf", "diag"): "tipc_diag",
    ("rtnl", "6lowpan"): "ieee802154_6lowpan",
}

MODPROBE_FOLDERS = ("/etc/modprobe.d", "/usr/lib/modprobe.d", "/lib/modprobe.d")
KERNEL_FOLDERS = ("/usr/lib/modules", "/lib/modules")
KERNEL_FILES = ("modules.alias", "modules.dep", "modules.builtin", "modules.builtin.modinfo")

Alias = Tuple[str, str]
Rule = Mapping[str, str]


def _same(name: str) -> str:
    """- and _ are the same for modprobe"""
    return name.replace("-", "_")


def _trigger(alias: str) -> Optional[str]:
    match = TRIGGER_CLASS.match(alias)
    # the first group is a bus: only a device triggers it
    return match[2] if match else None


def _class(alias: str) -> str:
    """The trigger of what the kernel asks for, which is an alias or the name of a module"""
    return _trigger(alias) or TRAFFIC_CONTROL.get(alias.partition("_")[0], ALGIF)


def _version(kernel: str) -> List[Tuple[int, str]]:
    return [(int(part), "") if part.isdigit() else (-1, part) for part in re.findall(r"\d+|\D+", kernel)]


def newest_kernel(files: Sequence[Source]) -> Dict[str, str]:
    """The text of the files of depmod, by name. An image with several kernels boots the newest one by default"""
    kernels: DefaultDict[str, Dict[str, Source]] = defaultdict(dict)
    for file in files:
        if str(file.path.parent.parent) in KERNEL_FOLDERS:
            kernels[file.path.parent.name][file.path.name] = file
    complete = [kernel for kernel, found in kernels.items() if "modules.alias" in found]
    if not complete:
        return {}
    return {name: read_text(file) for name, file in kernels[max(complete, key=_version)].items()}


def _modules(kernel: Mapping[str, str], name: str) -> Set[str]:
    """The modules that a file of depmod has a line for: kernel/crypto/algif_hash.ko.xz is algif_hash"""
    paths = (line.partition(":")[0] for line in kernel.get(name, "").split("\n"))
    return {_same(PurePosixPath(path).name.partition(".ko")[0]) for path in paths if ".ko" in path}


def _algif(modules: Set[str]) -> Set[Alias]:
    return {(module.replace("_", "-", 1), module) for module in modules if module.startswith(f"{ALGIF}_")}


def _traffic_control(modules: Set[str]) -> Set[Alias]:
    return {(m, m) for m in modules if m.partition("_")[0] in TRAFFIC_CONTROL and not NOT_A_KIND.match(m)}


def loadable_aliases(kernel: Mapping[str, str], rules: Sequence[Rule]) -> Set[Alias]:
    found = set()
    for line in kernel["modules.alias"].split("\n"):
        words = line.split()
        if len(words) == 3 and words[0] == "alias" and _trigger(words[1]):
            found.add((words[1], _same(words[2])))
    modules = _modules(kernel, "modules.dep")
    for rule in rules:
        # a distribution can add some. The ones to "off" lead to no module
        if rule["command"] == "alias" and _trigger(rule["target"]) and _same(rule["args"]) in modules:
            found.add((rule["target"], _same(rule["args"])))
    return found | _algif(modules)


def builtin_aliases(kernel: Mapping[str, str]) -> Set[Alias]:
    modules = _modules(kernel, "modules.builtin")
    found = _algif(modules)
    if "modules.builtin.modinfo" not in kernel:
        return found | {(alias, module) for module in modules for alias in BUILTIN_ALIASES.get(module, ())}
    for entry in kernel["modules.builtin.modinfo"].split("\0"):
        key, _, alias = entry.partition("=")
        module, _, field = key.rpartition(".")
        if field == "alias" and _trigger(alias):
            found.add((alias, _same(module)))
    return found


def _is_for(target: str, name: str) -> bool:
    return fnmatchcase(_same(name), _same(target))


def blocker(alias: str, module: str, rules: Sequence[Rule]) -> Optional[Rule]:
    """The rule that keeps modprobe from loading a module when the kernel asks for this alias"""
    is_module_name = _same(alias) == module
    for rule in rules:
        command, target, args = rule["command"], rule["target"], rule["args"]
        if command == "alias" and not is_module_name:
            # also "off", which is the name of no module
            if _is_for(target, alias) and _same(args) != module:
                return rule
        elif command == "blacklist" and not is_module_name:
            # the kernel does not use modprobe -b: a module can still be loaded by its own name
            if _same(target) == module:
                return rule
        elif command == "install" and "modprobe" not in args and "insmod" not in args:
            if _is_for(target, module) or _is_for(target, alias):
                return rule
    return None


class AutoloadExtractor:
    """One row per class of request and module. Its name has no version, so that it is the same row in every release"""

    manifest = Manifest(
        name="autoload",
        version=3,
        kinds={
            "AutoloadModule": {
                "trigger": Prop("string"),
                "module": Prop("string"),
                "old_name": Prop("string"),
                "state": Prop("string"),
                "reach": Prop("string"),
                "blocked_by": Prop("string"),
                "aliases": Prop("string"),
            }
        },
        edges=(Edge("Tree", "HAS_AUTOLOAD_MODULE", "AutoloadModule", display="table", title="Module autoload"),),
    )
    select = Select(
        paths=(
            *(f"{folder}/*/{name}" for folder in KERNEL_FOLDERS for name in KERNEL_FILES),
            *(f"{folder}/*.conf" for folder in MODPROBE_FOLDERS),
        )
    )

    def extract_tree(self, files: Sequence[Source]) -> Iterator[Item]:
        kernel = newest_kernel(files)
        if not kernel:
            return
        rules = [
            {**rule.props, "file": str(file.path)}
            for file in overriding(files, MODPROBE_FOLDERS)
            for rule in parse_rules(read_text(file))
        ]
        loadable, included = loadable_aliases(kernel, rules), builtin_aliases(kernel)
        if not any(_trigger(alias) in TRAFFIC_CONTROL.values() for alias, _ in loadable | included):
            loadable |= _traffic_control(_modules(kernel, "modules.dep"))
            included |= _traffic_control(_modules(kernel, "modules.builtin"))
        rows: DefaultDict[Tuple[str, str], Dict[str, Optional[Rule]]] = defaultdict(dict)
        for alias, module in loadable:
            rows[_class(alias), module][alias] = blocker(alias, module, rules)
        builtin: DefaultDict[Tuple[str, str], Set[str]] = defaultdict(set)
        for alias, module in included:
            builtin[_class(alias), module].add(alias)
        for trigger, module in sorted({*rows, *builtin}):
            row = trigger, module
            name = RENAMED.get(row, module)
            props = {"trigger": trigger, "module": name, "reach": REACH.get(trigger, "other")}
            if name != module:
                props["old_name"] = module
            if row in builtin:
                # there is nothing to load: modprobe cannot block it
                props.update(state="builtin", aliases=" ".join(sorted(builtin[row])))
            else:
                blockers = [rows[row][alias] for alias in sorted(rows[row])]
                props.update(state="loadable", aliases=" ".join(sorted(rows[row])))
                if all(blockers):
                    texts = [f"{rule['command']} {rule['target']} ({rule['file']})" for rule in blockers if rule]
                    props.update(state="blocked", blocked_by=", ".join(dict.fromkeys(texts)))
            yield Item("AutoloadModule", f"{trigger} {name}", props)

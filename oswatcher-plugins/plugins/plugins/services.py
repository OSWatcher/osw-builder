# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""The services and sockets of the systemd system manager as they run: a unit and its drop-ins together"""

import logging
import re
from collections import defaultdict
from typing import DefaultDict, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source, Unavailable

from plugins.linux_config import overriding, parse_unit, read_text

logger = logging.getLogger(__name__)

# the first one wins
FOLDERS = ("/etc/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system")


def _select(unit_type: str) -> Select:
    # the last one is for every unit of this type
    files = (f"*.{unit_type}", f"*.{unit_type}.d/*.conf", f"{unit_type}.d/*.conf")
    return Select(paths=tuple(f"{folder}/{file}" for file in files for folder in FOLDERS))


SELECT = _select("service")

# What systemd.exec(5) has to confine a service, with one value: the last one counts
SWITCHES = (
    "DevicePolicy",
    "DynamicUser",
    "KeyringMode",
    "LockPersonality",
    "MemoryDenyWriteExecute",
    "NoNewPrivileges",
    "PrivateDevices",
    "PrivateIPC",
    "PrivateMounts",
    "PrivateNetwork",
    "PrivatePIDs",
    "PrivateTmp",
    "PrivateUsers",
    "ProcSubset",
    "ProtectClock",
    "ProtectControlGroups",
    "ProtectHome",
    "ProtectHostname",
    "ProtectKernelLogs",
    "ProtectKernelModules",
    "ProtectKernelTunables",
    "ProtectProc",
    "ProtectSystem",
    "RemoveIPC",
    "RestrictRealtime",
    "RestrictSUIDSGID",
    "RootDirectory",
    "RootImage",
    "UMask",
)
# The same, with values that add up. An empty one forgets the ones before
LISTS = (
    "AmbientCapabilities",
    "CapabilityBoundingSet",
    "DeviceAllow",
    "IPAddressAllow",
    "IPAddressDeny",
    "InaccessiblePaths",
    "NoExecPaths",
    "ReadOnlyPaths",
    "ReadWritePaths",
    "RestrictAddressFamilies",
    "RestrictFileSystems",
    "RestrictNamespaces",
    "SystemCallArchitectures",
    "SystemCallFilter",
)
# before systemd 231
OLD_NAMES = {
    "InaccessibleDirectories": "InaccessiblePaths",
    "ReadOnlyDirectories": "ReadOnlyPaths",
    "ReadWriteDirectories": "ReadWritePaths",
}
# parse_boolean() of systemd
BOOLEANS = {
    **dict.fromkeys(("1", "yes", "y", "true", "t", "on"), "yes"),
    **dict.fromkeys(("0", "no", "n", "false", "f", "off"), "no"),
}

# What systemd.socket(5) can listen on
LISTEN = {
    "ListenStream": "stream",
    "ListenDatagram": "datagram",
    "ListenSequentialPacket": "sequential packet",
    "ListenFIFO": "fifo",
    "ListenSpecial": "special file",
    "ListenNetlink": "netlink",
    "ListenMessageQueue": "message queue",
    "ListenUSBFunction": "usb function",
}
# systemd does not create the file, or not with SocketMode
WITHOUT_MODE = ("special file", "usb function")

Assignments = List[Tuple[str, str]]


def link_target(text: str) -> Optional[str]:
    """A symlink is stored as its target, which no unit looks like"""
    return text if re.fullmatch(r"[^\s=\[]+", text) else None


def _sections(file: Source, text: str) -> Dict[str, Assignments]:
    try:
        return parse_unit(text)
    except Unavailable as e:
        # systemd ignores it too
        logger.warning("%s: %s", file.path, e)
        return {}


def _drop_in_folders(unit_type: str, names: Sequence[str]) -> List[str]:
    """From the most specific: a-b.service.d, a-.service.d, service.d"""
    stems = [name.removesuffix(f".{unit_type}") for name in names]
    prefixes = [stem[: i + 1] for stem in stems for i in reversed(range(len(stem) - 1)) if stem[i] == "-"]
    return [f"{stem}.{unit_type}.d" for stem in [*stems, *prefixes]] + [f"{unit_type}.d"]


def read_units(files: Sequence[Source], unit_type: str = "service") -> Tuple[Dict[str, Assignments], Dict[str, str]]:
    """The [Service] section of each service, its drop-ins included, and the other names of the services. Or of sockets

    A masked unit is not there. Neither is one that links to a file out of the folders of units.
    """
    section = unit_type.capitalize()
    suffix = f".{unit_type}"
    units: Dict[str, Dict[str, Assignments]] = {}
    aliases: Dict[str, str] = {}
    for folder in FOLDERS:
        for file in files:
            name = file.path.name
            if str(file.path.parent) != folder or file.path.suffix != suffix or name in units or name in aliases:
                continue
            text = read_text(file)
            target = link_target(text)
            target_name = target.rpartition("/")[2] if target else None
            if target_name == name:
                # the unit is in another folder
                continue
            if target_name and target_name.endswith(suffix):
                aliases[name] = target_name
            else:
                # /dev/null and an empty file have no section
                units[name] = _sections(file, text)

    drop_ins: DefaultDict[str, List[Source]] = defaultdict(list)
    for file in files:
        if str(file.path.parent.parent) in FOLDERS:
            drop_ins[file.path.parent.name].append(file)
    found = {}
    for name, sections in units.items():
        if section not in sections:
            continue
        names = [name, *sorted(alias for alias, target in aliases.items() if target == name)]
        folders = _drop_in_folders(unit_type, names)
        chosen = [file for folder in folders for file in _by_folder(drop_ins.get(folder, []))]
        by_name = {file.path.name: file for file in reversed(chosen)}
        found[name] = sections[section] + [
            assignment
            for _, file in sorted(by_name.items())
            for assignment in _sections(file, read_text(file)).get(section, ())
        ]
    # the names that a unit gets when it is enabled
    for name in found:
        for alias in " ".join(_values(units[name].get("Install", []), "Alias")).split():
            aliases.setdefault(alias, name)
    return found, aliases


def _by_folder(drop_ins: Sequence[Source]) -> List[Source]:
    if not drop_ins:
        return []
    folder = drop_ins[0].path.parent.name
    return overriding(drop_ins, [f"{parent}/{folder}" for parent in FOLDERS])


def _values(assignments: Assignments, name: str) -> List[str]:
    """What is assigned to a directive. An empty value forgets the ones before"""
    values: List[str] = []
    for key, value in assignments:
        if OLD_NAMES.get(key, key) == name:
            values = [*values, value] if value else []
    return values


def service_user(assignments: Assignments) -> str:
    """Who runs it. "dynamic" is a user that only exists while the service runs"""
    user = (_values(assignments, "User") or [""])[-1]
    if user:
        return "root" if user == "0" else user
    return "dynamic" if _is_on(assignments, "DynamicUser") else "root"


def _is_on(assignments: Assignments, name: str) -> bool:
    return BOOLEANS.get((_values(assignments, name) or [""])[-1].lower()) == "yes"


def _addresses(assignments: Assignments) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    for key, value in assignments:
        if key in LISTEN:
            # an empty one forgets those of every kind. %t is /run for the system manager
            found = [*found, (LISTEN[key], value.replace("%t", "/run"))] if value else []
    return found


def _sockets(files: Sequence[Source], services: Dict[str, Assignments], aliases: Dict[str, str]) -> Iterator[Item]:
    for name, assignments in sorted(read_units(files, "socket")[0].items()):
        stem = name.removesuffix(".socket").removesuffix("@")
        own = f"{stem}@.service" if "@" in name or _is_on(assignments, "Accept") else f"{stem}.service"
        service = (_values(assignments, "Service") or [own])[-1]
        service = aliases.get(service, service)
        # an instance is described by its template
        template = re.sub(r"@.+\.service$", "@.service", service)
        props: Dict[str, Union[str, int]] = {"socket": name, "service": template}
        if template in services:
            props["service_user"] = service_user(services[template])
        user, group = (_values(assignments, key)[-1:] for key in ("SocketUser", "SocketGroup"))
        modes = [mode for mode in _values(assignments, "SocketMode") if re.fullmatch("[0-7]{1,4}", mode)]
        mode = int((modes or ["0666"])[-1], 8)
        access: Dict[str, Union[str, int]] = {"mode": f"{mode:04o}", "user": "".join(user) or "root"}
        # without a group, it is the one of the user, that no unit tells
        if group or not user:
            access["group"] = "".join(group) or "root"
        access["any_user"] = int(bool(mode & 0o002))
        for kind, address in dict.fromkeys(_addresses(assignments)):
            has_mode = address.startswith("/") and kind not in WITHOUT_MODE
            yield Item(
                "SystemdSocket",
                f"{name} {kind} {address}",
                {**props, "kind": kind, "address": address, **(access if has_mode else {})},
            )


class ServicesExtractor:
    """One row per service, with what systemd confines it with. No score: it would depend on a version of systemd.

    And one row per address that a socket unit listens on. "any_user" is about the mode of its file only: a directory
    above it, or the service, can refuse. Without a file, there is no such permission.
    """

    manifest = Manifest(
        name="services",
        version=3,
        kinds={
            # with its name: two services that are confined alike are not the same thing
            "SystemdService": {name: Prop("string") for name in ("service", "user", *SWITCHES, *LISTS)},
            "SystemdSocket": {
                "socket": Prop("string"),
                "kind": Prop("string"),
                "address": Prop("string"),
                "mode": Prop("string"),
                "user": Prop("string"),
                "group": Prop("string"),
                "any_user": Prop("int", format="flag"),
                "service": Prop("string"),
                "service_user": Prop("string"),
            },
        },
        edges=(
            Edge("Tree", "HAS_SYSTEMD_SERVICE", "SystemdService", display="table", title="Services"),
            Edge("Tree", "HAS_SYSTEMD_SOCKET", "SystemdSocket", display="table", title="Sockets"),
        ),
    )
    select = Select(paths=(*SELECT.paths, *_select("socket").paths))

    def extract_tree(self, files: Sequence[Source]) -> Iterator[Item]:
        services, aliases = read_units(files)
        for name, assignments in sorted(services.items()):
            props = {"service": name, "user": service_user(assignments)}
            for directive in SWITCHES:
                if values := _values(assignments, directive):
                    props[directive] = BOOLEANS.get(values[-1].lower(), values[-1])
            for directive in LISTS:
                if values := _values(assignments, directive):
                    # RestrictNamespaces is a boolean or a list
                    props[directive] = BOOLEANS.get(values[-1].lower(), " ".join(values))
            yield Item("SystemdService", name, props)
        yield from _sockets(files, services, aliases)

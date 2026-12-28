# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""The services of the systemd system manager as they run: a unit and its drop-ins together"""

import logging
import re
from collections import defaultdict
from typing import DefaultDict, Dict, Iterator, List, Optional, Sequence, Tuple

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source, Unavailable

from plugins.linux_config import overriding, parse_unit, read_text

logger = logging.getLogger(__name__)

# the first one wins
FOLDERS = ("/etc/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system")
SUFFIX = ".service"
SELECT = Select(
    paths=(
        *(f"{folder}/*{SUFFIX}" for folder in FOLDERS),
        *(f"{folder}/*{SUFFIX}.d/*.conf" for folder in FOLDERS),
        # for every service
        *(f"{folder}/service.d/*.conf" for folder in FOLDERS),
    )
)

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


def _drop_in_folders(names: Sequence[str]) -> List[str]:
    """From the most specific: a-b.service.d, a-.service.d, service.d"""
    stems = [name[: -len(SUFFIX)] for name in names]
    prefixes = [stem[: i + 1] for stem in stems for i in reversed(range(len(stem) - 1)) if stem[i] == "-"]
    return [f"{stem}{SUFFIX}.d" for stem in [*stems, *prefixes]] + ["service.d"]


def read_services(files: Sequence[Source]) -> Tuple[Dict[str, Assignments], Dict[str, str]]:
    """The [Service] section of each service, its drop-ins included, and the other names of the services

    A masked unit is not there. Neither is one that links to a file out of the folders of units.
    """
    units: Dict[str, Dict[str, Assignments]] = {}
    aliases: Dict[str, str] = {}
    for folder in FOLDERS:
        for file in files:
            name = file.path.name
            if str(file.path.parent) != folder or name in units or name in aliases:
                continue
            text = read_text(file)
            target = link_target(text)
            target_name = target.rpartition("/")[2] if target else None
            if target_name == name:
                # the unit is in another folder
                continue
            if target_name and target_name.endswith(SUFFIX):
                aliases[name] = target_name
            else:
                # /dev/null and an empty file have no section
                units[name] = _sections(file, text)

    drop_ins: DefaultDict[str, List[Source]] = defaultdict(list)
    for file in files:
        if str(file.path.parent.parent) in FOLDERS:
            drop_ins[file.path.parent.name].append(file)
    services = {}
    for name, sections in units.items():
        if "Service" not in sections:
            continue
        names = [name, *sorted(alias for alias, target in aliases.items() if target == name)]
        chosen = [file for folder in _drop_in_folders(names) for file in _by_folder(drop_ins.get(folder, []))]
        by_name = {file.path.name: file for file in reversed(chosen)}
        services[name] = sections["Service"] + [
            assignment
            for _, file in sorted(by_name.items())
            for assignment in _sections(file, read_text(file)).get("Service", ())
        ]
    # the names that a service gets when it is enabled
    for name in services:
        for alias in " ".join(_values(units[name].get("Install", []), "Alias")).split():
            aliases.setdefault(alias, name)
    return services, aliases


def _by_folder(drop_ins: Sequence[Source]) -> List[Source]:
    if not drop_ins:
        return []
    folder = drop_ins[0].path.parent.name
    return overriding(drop_ins, [f"{parent}/{folder}" for parent in FOLDERS])


def _values(assignments: Assignments, name: str) -> List[str]:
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
    is_dynamic = BOOLEANS.get((_values(assignments, "DynamicUser") or [""])[-1].lower()) == "yes"
    return "dynamic" if is_dynamic else "root"


class ServicesExtractor:
    """One row per service, with what systemd confines it with. No score: it would depend on a version of systemd"""

    manifest = Manifest(
        name="services",
        version=2,
        # with its name: two services that are confined alike are not the same thing
        kinds={"SystemdService": {name: Prop("string") for name in ("service", "user", *SWITCHES, *LISTS)}},
        edges=(Edge("Tree", "HAS_SYSTEMD_SERVICE", "SystemdService", display="table", title="Services"),),
    )
    select = SELECT

    def extract_tree(self, files: Sequence[Source]) -> Iterator[Item]:
        services, _ = read_services(files)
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

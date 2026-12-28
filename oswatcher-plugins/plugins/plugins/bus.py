# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Who has each name of the D-Bus system bus, and whether an ordinary user can call it"""

import logging
from collections import defaultdict
from pathlib import PurePosixPath
from typing import DefaultDict, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple
from xml.etree.ElementTree import Element

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source, Unavailable

from plugins.linux_config import parse_unit, read_text, read_xml
from plugins.plugins import services
from plugins.plugins.dbus import DbusExtractor

logger = logging.getLogger(__name__)

# The first one that exists includes the others
MAIN = ("/usr/share/dbus-1/system.conf", "/etc/dbus-1/system.conf")
# What makes a rule about a part of the calls only
NARROWING = ("send_interface", "send_member", "send_path")

Policy = Tuple[Mapping[str, str], Element]


def _policies(files: Mapping[PurePosixPath, Source], path: PurePosixPath, seen: Set[PurePosixPath]) -> Iterator[Policy]:
    """The rules, each with the attributes of its policy, in the order in which the daemon reads them"""
    if path not in files or path in seen:
        return
    seen.add(path)
    try:
        root = read_xml(files[path], "busconfig")
    except Unavailable as e:
        # a symlink, or a file that the daemon cannot read either
        logger.warning("%s: %s", path, e)
        return
    for element in root:
        target = path.parent / (element.text or "").strip()
        if element.tag == "policy":
            yield from ((element.attrib, rule) for rule in element if rule.tag in ("allow", "deny"))
        elif element.tag == "include":
            yield from _policies(files, target, seen)
        elif element.tag == "includedir":
            # the daemon reads a directory in no order: this one is only stable
            for file in sorted(files):
                if file.parent == target and file.suffix == ".conf":
                    yield from _policies(files, file, seen)


def read_policies(files: Sequence[Source]) -> List[Policy]:
    """Empty when the system bus is not installed"""
    by_path = {file.path: file for file in files}
    main = next((path for path in map(PurePosixPath, MAIN) if path in by_path), None)
    return list(_policies(by_path, main, set())) if main else []


def _is_below(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(f"{prefix}.")


def _covers(rule: Element, bus_name: str) -> Optional[bool]:
    """Is the rule about all the calls to a name (True), a part of them (False), or none (None)?"""
    if not any(key.startswith("send_") for key in rule.attrib):
        return None
    # "*" is the same as no attribute
    asked = {key: value for key, value in rule.attrib.items() if value != "*"}
    if asked.get("send_type", "method_call") != "method_call" or "send_error" in asked:
        return None
    if asked.get("send_broadcast") == "true" or (rule.tag == "deny" and asked.get("eavesdrop") == "true"):
        return None
    is_part = any(key in asked for key in NARROWING)
    if "send_destination" in asked:
        applies = asked["send_destination"] == bus_name
    elif "send_destination_prefix" in asked:
        applies = _is_below(bus_name, asked["send_destination_prefix"])
    else:
        # An interface can be called on any service, but only the ones that have it answer: those named like it
        applies = not is_part or _is_below(asked.get("send_interface", ""), bus_name)
    return not is_part if applies else None


def callable_by_any_user(bus_name: str, policies: Sequence[Policy]) -> str:
    """Can a user who is in no special group, and not at the console, call all, some or none of its methods?

    The last rule that matches wins, and the contexts are read in this order. What the service itself refuses, for
    example by asking polkit, is not known here.
    """
    contexts = ({"context": "default"}, {"at_console": "false"}, {"context": "mandatory"})
    result = "none"
    for context in contexts:
        for policy, rule in policies:
            covers = _covers(rule, bus_name) if policy == context else None
            if covers is None:
                continue
            allowed = rule.tag == "allow"
            if covers:
                result = "all" if allowed else "none"
            elif result != ("all" if allowed else "none"):
                result = "some"
    return result


def _owners(policies: Sequence[Policy]) -> Dict[str, str]:
    """Who can have each name"""
    owners: DefaultDict[str, Set[str]] = defaultdict(set)
    for policy, rule in policies:
        name = rule.get("own")
        if rule.tag == "allow" and name and name != "*":
            group = policy.get("group")
            owners[name].add(policy.get("user") or (f"group {group}" if group else "any"))
    return {name: ", ".join(sorted(users)) for name, users in owners.items()}


def _activatable(files: Sequence[Source]) -> Dict[str, str]:
    """The names that the bus starts a service for, and the user who runs it"""
    units, aliases = services.read_services(files)
    found = {}
    for file in files:
        if file.path.parent.name != "system-services":
            continue
        try:
            values = dict(parse_unit(read_text(file)).get("D-BUS Service", ()))
        except Unavailable as e:
            logger.warning("%s: %s", file.path, e)
            continue
        if not values.get("Name"):
            continue
        unit = values.get("SystemdService", "")
        unit = aliases.get(unit, unit)
        # the bus asks systemd to start the unit, and then User= does not count
        found[values["Name"]] = services.service_user(units[unit]) if unit in units else values.get("User", "root")
    return found


class BusExtractor:
    manifest = Manifest(
        name="bus",
        version=2,
        kinds={
            "BusName": {
                "bus_name": Prop("string"),
                "user": Prop("string"),
                "activatable": Prop("int", format="flag"),
                "any_user": Prop("string"),
            }
        },
        edges=(Edge("Tree", "HAS_BUS_NAME", "BusName", display="table", title="D-Bus names"),),
    )
    select = Select(paths=(*DbusExtractor.select.paths, "/etc/dbus-1/system-local.conf", *services.SELECT.paths))

    def extract_tree(self, files: Sequence[Source]) -> Iterator[Item]:
        policies = read_policies(files)
        if not policies:
            return
        activatable = _activatable(files)
        for name, user in sorted({**_owners(policies), **activatable}.items()):
            props = {
                "bus_name": name,
                "user": user,
                "activatable": int(name in activatable),
                "any_user": callable_by_any_user(name, policies),
            }
            yield Item("BusName", name, props)

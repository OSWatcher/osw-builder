# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Services that D-Bus starts on the system bus, and who can talk to them"""

from typing import Dict, Iterator, List
from xml.etree.ElementTree import Element

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source, Unavailable

from plugins.linux_config import parse_unit, read_text, read_xml

SERVICE_KEYS = {"Name": "bus_name", "Exec": "exec", "User": "user", "SystemdService": "systemd_service"}
RULE_ATTRIBUTES = ("own", "send_destination", "send_interface", "send_member", "receive_sender")


def parse_service(text: str) -> Iterator[Item]:
    values = dict(parse_unit(text).get("D-BUS Service", ()))
    props = {prop: values[key] for key, prop in SERVICE_KEYS.items() if key in values}
    if not props.get("bus_name"):
        raise Unavailable("not a D-Bus service file")
    yield Item("DbusService", props["bus_name"], props)


def parse_policies(root: Element) -> Iterator[Item]:
    # the policies of a context add up: a file can have several
    policies: Dict[str, List[Element]] = {}
    for policy in root.findall("policy"):
        name = " ".join(value if key == "context" else f"{key}={value}" for key, value in sorted(policy.items()))
        if not name:
            raise Unavailable("a policy has no context")
        policies.setdefault(name, []).extend(element for element in policy if element.tag in ("allow", "deny"))
    for name, elements in policies.items():
        # shortcut: the last rule that matches wins, but the position only orders the rules of one context in one file.
        # Merge the files in the order of system.conf to compute who can do what
        rules: Dict[str, Item] = {}
        for position, element in enumerate(elements):
            rule = " ".join([element.tag, *(f"{key}={value}" for key, value in sorted(element.items()))])
            attributes = {key: element.attrib[key] for key in RULE_ATTRIBUTES if key in element.attrib}
            # a repeated rule keeps its last position, the one that counts
            rules[rule] = Item(
                "DbusRule", rule, {"rule": rule, "position": position, "effect": element.tag, **attributes}
            )
        yield Item("DbusPolicy", name, children=rules.values())


class DbusExtractor:
    manifest = Manifest(
        name="dbus",
        version=1,
        kinds={
            "DbusService": {prop: Prop("string") for prop in SERVICE_KEYS.values()},
            "DbusPolicy": {},
            "DbusRule": {
                "rule": Prop("string"),
                "position": Prop("int"),
                "effect": Prop("string"),
                **{name: Prop("string") for name in RULE_ATTRIBUTES},
            },
        },
        edges=(
            Edge("Blob", "HAS_DBUS_SERVICE", "DbusService", display="table", title="D-Bus system services"),
            Edge("Blob", "HAS_DBUS_POLICY", "DbusPolicy", display="tree", title="D-Bus policy"),
            Edge("DbusPolicy", "HAS_DBUS_RULE", "DbusRule"),
        ),
    )
    select = Select(
        paths=(
            "/usr/share/dbus-1/system-services/*.service",
            "/etc/dbus-1/system.conf",
            "/usr/share/dbus-1/system.conf",
            "/etc/dbus-1/system.d/*.conf",
            "/usr/share/dbus-1/system.d/*.conf",
        )
    )

    def extract(self, src: Source) -> Iterator[Item]:
        if src.path.suffix.lower() == ".service":
            yield from parse_service(read_text(src))
        else:
            yield from parse_policies(read_xml(src, "busconfig"))

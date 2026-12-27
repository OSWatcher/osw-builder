# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Actions that polkit authorizes, and who can do them without being an administrator"""

from typing import Dict, Iterator

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source, Unavailable

from plugins.linux_config import numbered, read_xml

IMPLICIT = ("allow_any", "allow_inactive", "allow_active")
EXEC_PATH = "org.freedesktop.policykit.exec.path"


class PolkitExtractor:
    manifest = Manifest(
        name="polkit",
        version=1,
        kinds={
            "PolkitAction": {
                "action": Prop("string"),
                **{name: Prop("string") for name in IMPLICIT},
                "exec_path": Prop("string"),
                "vendor": Prop("string"),
            }
        },
        edges=(Edge("Blob", "HAS_POLKIT_ACTION", "PolkitAction", display="table", title="Polkit actions"),),
    )
    # PolicyKit is the name of polkit before 0.92 (2009)
    select = Select(paths=("/usr/share/polkit-1/actions/*.policy", "/usr/share/PolicyKit/policy/*.policy"))

    def extract(self, src: Source) -> Iterator[Item]:
        root = read_xml(src, "policyconfig")
        actions = root.findall("action")
        for action, name in zip(actions, numbered(action.get("id", "") for action in actions)):
            if not action.get("id"):
                raise Unavailable("an action has no id")
            values: Dict[str, str | None] = {
                "action": action.get("id"),
                # polkit reads a missing one as "no"
                **{name: action.findtext(f"defaults/{name}") for name in IMPLICIT},
                "exec_path": next((a.text for a in action.findall("annotate") if a.get("key") == EXEC_PATH), None),
                "vendor": action.findtext("vendor") or root.findtext("vendor"),
            }
            yield Item("PolkitAction", name, {key: value.strip() for key, value in values.items() if value})

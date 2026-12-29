# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Components of Windows: the files, the registry keys and the security descriptors that their manifests declare

Since Windows 10, a manifest is compressed: a delta from a dictionary that all of them share, a resource of wcp.dll.
"""

import re
import subprocess
from base64 import b64decode
from pathlib import Path
from typing import Dict, Iterator, List, Optional
from xml.etree.ElementTree import Element

from neogit.resource import Edge, Item, Manifest, Prop, Select, Source, Unavailable

from plugins.config import settings
from plugins.linux_config import numbered, parse_xml
from plugins.plugins.elf import PropValue, present

COMPRESSED = b"DCM\x01"
MAX_VALUE = 256
FLAGS = {"true": 1, "false": 0}
VARIABLE = re.compile(r"(\$\([^)]*\))?(.*)", re.DOTALL)
# in lower case. The ones that are not here are kept in the paths
FOLDERS = {
    "$(runtime.apppatch)": "/Windows/AppPatch",
    "$(runtime.bootdrive)": "",
    "$(runtime.commonfiles)": "/Program Files/Common Files",
    "$(runtime.drivers)": "/Windows/System32/drivers",
    "$(runtime.fonts)": "/Windows/Fonts",
    "$(runtime.help)": "/Windows/Help",
    "$(runtime.inf)": "/Windows/INF",
    "$(runtime.programdata)": "/ProgramData",
    "$(runtime.programfiles)": "/Program Files",
    "$(runtime.public)": "/Users/Public",
    "$(runtime.startmenu)": "/ProgramData/Microsoft/Windows/Start Menu",
    "$(runtime.system)": "/Windows/System",
    "$(runtime.system32)": "/Windows/System32",
    "$(runtime.systemroot)": "/Windows",
    "$(runtime.syswow64)": "/Windows/SysWOW64",
    "$(runtime.userprofile)": "/Users/Default",
    "$(runtime.wbem)": "/Windows/System32/wbem",
    "$(runtime.windir)": "/Windows",
    "$(runtime.windows)": "/Windows",
}
# shortcut: x86 is taken for the 32-bit part of a 64-bit system, tell them apart when a 32-bit one is captured
FOLDERS_32 = {
    **FOLDERS,
    "$(runtime.commonfiles)": "/Program Files (x86)/Common Files",
    "$(runtime.drivers)": "/Windows/SysWOW64/drivers",
    "$(runtime.programfiles)": "/Program Files (x86)",
    "$(runtime.system32)": "/Windows/SysWOW64",
    "$(runtime.wbem)": "/Windows/SysWOW64/wbem",
}
# a 64-bit system does not redirect it
DRIVER_STORE = "$(runtime.system32)\\driverstore\\"


def decompress(path: Path) -> bytes:
    """Raises something else than Unavailable: it can be tried again with the right settings"""
    dictionary = settings.get("MANIFEST_DICTIONARY")
    if not dictionary:
        raise RuntimeError("compressed manifest: set GPLUGINS_MANIFEST_DICTIONARY to the dictionary of wcp.dll")
    try:
        result = subprocess.run(["msdelta", "apply", dictionary, path], capture_output=True)
    except FileNotFoundError:
        raise FileNotFoundError("msdelta not found on PATH. Install from https://github.com/jlevere/msdelta") from None
    if result.returncode:
        raise ValueError(f"msdelta: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def named(parent: Element, *path: str) -> List[Element]:
    """The elements at a path below another one, whatever their namespaces: each version of the format has its own"""
    elements = [parent]
    for name in path:
        elements = [child for element in elements for child in element if child.tag.rpartition(":")[2] == name]
    return elements


def on_disk(path: str, architecture: str) -> str:
    """Where a 64-bit system has a path of a manifest"""
    is_32_bit = architecture in ("x86", "wow64") and not path.lower().startswith(DRIVER_STORE)
    variable, rest = VARIABLE.fullmatch(path).groups(default="")  # type: ignore[union-attr]
    folder = (FOLDERS_32 if is_32_bit else FOLDERS).get(variable.lower(), variable)
    return "/".join([folder, *filter(None, rest.split("\\"))])


def descriptor(element: Element) -> Optional[str]:
    return next((reference.get("name") for reference in named(element, "securityDescriptor")), None)


def file_items(file: Element, architecture: str) -> Iterator[Item]:
    """One per path: a file can have hard links"""
    name = file.get("name", "")
    props: Dict[str, Optional[PropValue]] = {"name": name, "descriptor": descriptor(file)}
    methods, values = named(file, "hash", "DigestMethod"), named(file, "hash", "DigestValue")
    if methods and values:
        props["digest"] = b64decode(values[0].text or "").hex()
        props["algorithm"] = methods[0].get("Algorithm", "").rpartition("#")[2]
    else:
        # Windows XP
        props |= {"digest": file.get("hash", "").lower(), "algorithm": file.get("hashalg", "").lower()}
    paths: List[Optional[str]] = [on_disk(link.get("destination", ""), architecture) for link in named(file, "link")]
    if folder := file.get("destinationPath"):
        paths.insert(0, on_disk(f"{folder}\\{file.get('destinationName') or name}", architecture))
    # without any, the file stays in WinSxS
    for path in paths or [None]:
        yield Item("ComponentFile", path or name, present({**props, "path": path}))


def value_items(key: Element) -> Iterator[Item]:
    values = named(key, "registryValue")
    for value, name in zip(values, numbered(value.get("name") or "(default)" for value in values)):
        data = value.get("value", "")
        props = present({"name": value.get("name"), "type": value.get("valueType"), "owner": owner(value)})
        # the hash covers the full value, and the key: the same value of two keys is not one node
        yield Item(
            "ComponentValue", name, {**props, "value": data[:MAX_VALUE]}, content=f"{key.get('keyName')}\0{data}"
        )


def owner(element: Element) -> Optional[int]:
    return FLAGS.get(element.get("owner", "").lower())


def component_items(root: Element, architecture: str) -> Iterator[Item]:
    files = [item for file in named(root, "file") for item in file_items(file, architecture)]
    for item, name in zip(files, numbered(item.name for item in files)):
        yield Item(item.kind, name, item.props)
    keys = named(root, "registryKeys", "registryKey")
    for key, name in zip(keys, numbered(key.get("keyName", "") for key in keys)):
        props = {"key": key.get("keyName"), "owner": owner(key), "descriptor": descriptor(key)}
        yield Item("ComponentKey", name, present(props), children=value_items(key))
    definitions = named(root, "trustInfo", "security", "accessControl", "securityDescriptorDefinitions")
    definitions = [definition for group in definitions for definition in named(group, "securityDescriptorDefinition")]
    for definition, name in zip(definitions, numbered(definition.get("name", "") for definition in definitions)):
        props = {"name": definition.get("name"), "sddl": definition.get("sddl")}
        yield Item("ComponentDescriptor", name, present(props))


def read_component(data: bytes) -> Item:
    root = parse_xml(data)
    identities = named(root, "assemblyIdentity")
    if root.tag.rpartition(":")[2] != "assembly" or not identities:
        raise Unavailable("not the manifest of a component")
    identity = identities[0]
    architecture = identity.get("processorArchitecture", "")
    props = {
        "name": identity.get("name"),
        "version": identity.get("version"),
        "architecture": architecture,
        "language": identity.get("language"),
        "public_key_token": identity.get("publicKeyToken"),
        "version_scope": identity.get("versionScope"),
        "type": identity.get("type"),
    }
    return Item(
        "Component", identity.get("name", ""), present(props), children=component_items(root, architecture.lower())
    )


class ComponentExtractor:
    manifest = Manifest(
        name="component",
        version=1,
        kinds={
            "Component": {
                "name": Prop("string"),
                "version": Prop("string"),
                "architecture": Prop("string"),
                "language": Prop("string"),
                "public_key_token": Prop("string"),
                "version_scope": Prop("string"),
                "type": Prop("string"),
            },
            "ComponentFile": {
                "name": Prop("string"),
                "path": Prop("string", "path"),
                "digest": Prop("string"),
                "algorithm": Prop("string"),
                "descriptor": Prop("string", "sibling"),
            },
            "ComponentKey": {
                "key": Prop("string"),
                "owner": Prop("int", "flag"),
                "descriptor": Prop("string", "sibling"),
            },
            "ComponentValue": {
                "name": Prop("string"),
                "type": Prop("string"),
                "value": Prop("string"),
                "owner": Prop("int", "flag"),
            },
            "ComponentDescriptor": {"name": Prop("string"), "sddl": Prop("string")},
        },
        edges=(
            Edge(
                "Blob",
                "HAS_COMPONENT",
                "Component",
                display="tree",
                title="Component",
                # what a Windows assembly is, without its version: the name of the manifest has them all
                identity=("name", "architecture", "language", "public_key_token"),
            ),
            Edge("Component", "HAS_FILE", "ComponentFile"),
            Edge("Component", "HAS_KEY", "ComponentKey"),
            Edge("ComponentKey", "HAS_VALUE", "ComponentValue"),
            Edge("Component", "HAS_DESCRIPTOR", "ComponentDescriptor"),
        ),
    )
    select = Select(paths=("WinSxS/Manifests/*.manifest",))

    def extract(self, src: Source) -> Iterator[Item]:
        with src.local_path() as path:
            data = path.read_bytes()
            compressed = data.startswith(COMPRESSED)
            if compressed:
                data = decompress(path)
        try:
            yield read_component(data)
        except Unavailable as e:
            if compressed:
                # the format has no checksum: this is how another dictionary shows
                raise ValueError(f"wrong dictionary, or damaged manifest: {e}") from e
            raise

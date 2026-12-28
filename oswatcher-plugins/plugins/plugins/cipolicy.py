# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""What the code integrity policies of Windows (App Control for Business) deny and allow: the driver block list, ...

The layout is the one that two converters read: https://github.com/mattifestation/WDACTools up to format 7, and
AppControl Manager for the sections that came after, https://github.com/HotCakeX/Harden-Windows-Security
Nothing in a policy tells if the hash of a rule is the Authenticode hash of a file, or the one of its first page.
"""

import struct
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple
from uuid import UUID

from attrs import define, field
from neogit.resource import Edge, Item, Manifest, Prop, Select, Source, Unavailable

from plugins.linux_config import numbered
from plugins.lzms import DCS, read_dcs
from plugins.plugins.elf import PropValue, present, unique
from plugins.secure_boot import dotted, read_signed_data, together

# the types of the content of a signed policy: any one, and the list of what Windows revokes (RvkSiPolicy, 2017)
CODE_INTEGRITY_POLICIES = (bytes.fromhex("2b0601040182374f01"), bytes.fromhex("2b0601040182375d01"))
# shortcut: 1 is not read, because no policy has shown what it has after the scenarios
FORMATS = range(2, 12)
HEADER_SIZE = 64
AUDIT_MODE = 0x10000
ACTIONS = {0: "deny", 1: "allow", 2: "attribute"}
SCENARIOS = {131: "kernel", 12: "user"}
# of the signers and of the rules of a scenario
GROUPS = ("", " (test)", " (test signing)")
ALGORITHMS = {20: "sha1", 32: "sha256", 48: "sha384", 64: "sha512"}
NO_VERSION = "0.0.0.0"
# what WinSxS has of an updated file, in the directories f, r and n: a checksum, then a patch
PATCHES = (b"PA30", b"PA31")
# and of a file that it does not have: these four bytes, then eight that are not its content
STUB = b"DCH\x01"
# what a capture has instead of a file that Windows compressed on the disk (CompactOS)
LOST = b"unsupported reparse tag"


class Reader:
    """Raises ValueError or struct.error at the end of the data"""

    def __init__(self, data: bytes):
        self.data = data
        self.offset = 0

    def unpack(self, layout: str) -> Tuple[Any, ...]:
        values = struct.unpack_from(f"<{layout}", self.data, self.offset)
        self.offset += struct.calcsize(f"<{layout}")
        return values

    def number(self) -> int:
        return self.unpack("I")[0]

    def numbers(self) -> Tuple[int, ...]:
        return self.unpack(f"{self.number()}I")

    def guid(self) -> str:
        return str(UUID(bytes_le=self.unpack("16s")[0]))

    def version(self) -> str:
        return ".".join(str(part) for part in reversed(self.unpack("4H")))

    def content(self) -> bytes:
        size = self.number()
        return self.unpack(f"{size}s{-size % 4}x")[0]

    def text(self) -> str:
        value = self.content().decode("utf-16-le", errors="replace")
        # the end of the string
        self.number()
        return value


@define
class Signer:
    props: Dict[str, Optional[PropValue]]
    # indexes of the rules that have the names and the versions of what it is about: all that it signed without any
    attributes: Tuple[int, ...]
    # what is done with what it signs, and the indexes of the rules that are exceptions, to the scenarios where it is
    uses: Dict[Tuple[str, Tuple[int, ...]], List[str]] = field(factory=dict)

    def use(self, action: str, exceptions: Tuple[int, ...] = (), scenario: Optional[str] = None):
        self.uses.setdefault((action, exceptions), []).extend([scenario] if scenario else [])


class Policy:
    """A binary policy. Raises ValueError or struct.error if something in it is not known"""

    def __init__(self, data: bytes):
        self.props: Dict[str, Optional[PropValue]] = {}
        self.rules: List[Dict[str, Optional[PropValue]]] = []
        self.rule_scenarios: Dict[int, List[str]] = {}
        self.signers: List[Signer] = []
        reader = Reader(data)
        last = reader.number()
        if last not in FORMATS:
            raise ValueError(f"unknown format {last} of code integrity policy")
        self.props |= {"format": last, "policy_type": reader.guid(), "platform": reader.guid()}
        options = reader.number()
        self.props |= {"options": f"{options:#x}", "audit": int(bool(options & AUDIT_MODE))}
        ekus, rules, signers, scenarios = reader.unpack("4I")
        self.props["version"] = reader.version()
        if reader.number() != HEADER_SIZE:
            raise ValueError("unknown header of code integrity policy")
        # DER, but the tag is not always the right one
        identifiers = [dotted(reader.content()[2:]) for _ in range(ekus)]
        for _ in range(rules):
            self._read_rule(reader)
        for _ in range(signers):
            self._read_signer(reader, identifiers)
        for action in ("sign an update of the policy", "code integrity signer"):
            for index in reader.numbers():
                self.signers[index].use(action)
        for _ in range(scenarios):
            self._read_scenario(reader)
        # how many counts the sections 8 to 11 have when they are empty. They are about settings of applications, hot
        # patches, artifacts (rules, signers, three per scenario), and EKUs that a signer must not have
        self.empty = {8: 1, 9: 1, 10: 2 + 3 * scenarios, 11: 1}
        # the options of HVCI
        options = reader.number()
        if last == 2:
            # it ends here, without settings, sections or the number of the next one
            if options or reader.offset != len(data):
                raise ValueError(f"unknown data at {reader.offset:#x} of a code integrity policy")
            return
        self._read_settings(reader)
        # each format adds a section to the previous one. The number of the next section ends the policy
        for number in range(3, last + 1):
            if reader.number() != number:
                raise ValueError(f"no section {number} in the code integrity policy")
            if number in SECTIONS:
                SECTIONS[number](self, reader)
            elif any(reader.unpack(f"{self.empty[number]}I")):
                # shortcut: no policy that was read has something there, read it when one does
                raise ValueError(f"the section {number} of a code integrity policy is not empty")
        if reader.number() != last + 1 or reader.offset != len(data):
            raise ValueError(f"unknown data at {reader.offset:#x} of a code integrity policy")

    def _read_rule(self, reader: Reader):
        action, name, version, digest = reader.number(), reader.text(), reader.version(), reader.content()
        self.rules.append(
            {
                "action": ACTIONS[action],
                "file_name": name,
                # meaningless with a hash
                "min_version": None if digest else version,
                "digest": digest.hex(),
                "algorithm": ALGORITHMS.get(len(digest)),
            }
        )

    def _read_signer(self, reader: Reader, identifiers: List[str]):
        props: Dict[str, Optional[PropValue]] = {}
        # a certificate, by the hash of its signed part, or the number of a root that Windows knows
        if reader.number():
            props["known_root"] = reader.number()
        else:
            props["tbs_hash"] = reader.content().hex()
        props["ekus"] = ", ".join(identifiers[index] for index in reader.numbers())
        props |= {"issuer": reader.text(), "publisher": reader.text(), "oem": reader.text()}
        self.signers.append(Signer(props, reader.numbers()))

    def _read_scenario(self, reader: Reader):
        value = reader.number() & 0xFF
        if reader.numbers():
            raise ValueError("a signing scenario inherits from another one")
        # the minimum hash algorithm
        reader.number()
        for group in GROUPS:
            scenario = SCENARIOS.get(value, str(value)) + group
            for action in ("allow", "deny"):
                for _ in range(reader.number()):
                    self.signers[reader.number()].use(action, reader.numbers(), scenario)
            for index in reader.numbers():
                self.rule_scenarios.setdefault(index, []).append(scenario)

    def _read_settings(self, reader: Reader):
        for _ in range(reader.number()):
            names = reader.text(), reader.text(), reader.text()
            kind = reader.number()
            value = (reader.number, reader.number, reader.content, reader.text)[kind]()
            if names == ("PolicyInfo", "Information", "Name") and isinstance(value, str):
                self.props["name"] = value

    def _read_versions(self, reader: Reader):
        for rule in self.rules:
            version = reader.version()
            rule["max_version"] = None if version == NO_VERSION else version
            rule["app_ids"] = "".join(reader.text() for _ in range(reader.number()))
        for signer in self.signers:
            # in units of 100 ns
            (time,) = reader.unpack("Q")
            if time:
                signer.props["signed_after"] = f"{datetime(1601, 1, 1) + timedelta(microseconds=time // 10):%Y-%m-%d}"

    def _read_names(self, reader: Reader):
        for rule in self.rules:
            rule |= {"internal_name": reader.text(), "description": reader.text(), "product": reader.text()}

    def _read_packages(self, reader: Reader):
        for rule in self.rules:
            package, version = reader.text(), reader.version()
            rule |= {"package": package, "package_version": version if package else None}

    def _read_identifiers(self, reader: Reader):
        self.props |= {"policy_id": reader.guid(), "base_policy_id": reader.guid()}
        for index in reader.numbers():
            self.signers[index].use("sign a supplemental policy")

    def _read_paths(self, reader: Reader):
        for rule in self.rules:
            rule["path"] = reader.text()

    def rule(self, index: int) -> Item:
        props = self.rules[index]
        names = ("file_name", "internal_name", "description", "product", "package", "path", "digest")
        name = next((str(props[name]) for name in names if props.get(name)), "")
        if props["min_version"] not in (None, NO_VERSION):
            # a list has a rule per branch of Windows, that starts at this version
            name += f" from {props['min_version']}"
        scenarios = ", ".join(self.rule_scenarios.get(index, ()))
        return Item("CiFileRule", name, present({**props, "scenarios": scenarios}))

    def items(self) -> Iterator[Item]:
        yield from unique(self.rule(index) for index in range(len(self.rules)))
        signers = []
        for signer in self.signers:
            for (action, exceptions), scenarios in signer.uses.items() or [(("unused", ()), [])]:
                props = present({"action": action, "scenarios": ", ".join(scenarios), **signer.props})
                files = unique(self.rule(index) for index in (*signer.attributes, *exceptions))
                root = props.get("tbs_hash", f"root {props.get('known_root')}")
                names = root, props.get("publisher"), props.get("oem")
                name = " ".join(str(value) for value in names if value)
                signers.append(Item("CiSigner", name, props, children=list(files)))
        for name, item in zip(numbered(item.name for item in signers), signers):
            yield Item(item.kind, name, item.props, children=item.children)


SECTIONS: Mapping[int, Callable[[Policy, Reader], None]] = {
    3: Policy._read_versions,
    4: Policy._read_names,
    5: Policy._read_packages,
    6: Policy._read_identifiers,
    7: Policy._read_paths,
}


class CiPolicyExtractor:
    manifest = Manifest(
        name="cipolicy",
        version=1,
        kinds={
            "CiPolicy": {
                "name": Prop("string"),
                "version": Prop("string"),
                "format": Prop("int"),
                "policy_type": Prop("string"),
                "platform": Prop("string"),
                "policy_id": Prop("string"),
                "base_policy_id": Prop("string"),
                "options": Prop("string", "hex"),
                "audit": Prop("int", "flag"),
                "deny_rules": Prop("int"),
                "allow_rules": Prop("int"),
                "attribute_rules": Prop("int"),
                "signer_rules": Prop("int"),
                "signer": Prop("string"),
                "issuer": Prop("string"),
            },
            "CiFileRule": {
                "action": Prop("string"),
                "scenarios": Prop("string"),
                "file_name": Prop("string"),
                "internal_name": Prop("string"),
                "description": Prop("string"),
                "product": Prop("string"),
                "min_version": Prop("string"),
                "max_version": Prop("string"),
                "digest": Prop("string"),
                "algorithm": Prop("string"),
                "package": Prop("string"),
                "package_version": Prop("string"),
                "path": Prop("string"),
                "app_ids": Prop("string"),
            },
            "CiSigner": {
                "action": Prop("string"),
                "scenarios": Prop("string"),
                "tbs_hash": Prop("string"),
                "known_root": Prop("int"),
                "ekus": Prop("string"),
                "issuer": Prop("string"),
                "publisher": Prop("string"),
                "oem": Prop("string"),
                "signed_after": Prop("string"),
            },
        },
        edges=(
            Edge("Blob", "HAS_CI_POLICY", "CiPolicy", display="tree", title="Code integrity policy"),
            Edge("CiPolicy", "HAS_FILE_RULE", "CiFileRule"),
            Edge("CiPolicy", "HAS_SIGNER", "CiSigner"),
            Edge("CiSigner", "HAS_FILE_RULE", "CiFileRule"),
        ),
    )
    # driversipolicy.p7b, winsipolicy.p7b, SkuSiPolicy.p7b, VbsSiPolicy.p7b, VbsSi_Audit.p7b, CIPolicies/Active/*.cip
    select = Select(paths=("*sipolicy*.p7b", "vbssi*.p7b", "*.cip"))

    def extract(self, src: Source) -> Iterator[Item]:
        with src.local_path() as path:
            data = path.read_bytes()
        if data[4:8] in PATCHES or data[:4] == STUB:
            return
        if data.startswith(LOST):
            raise Unavailable("the capture does not have the content of this file")
        if data[:4] == DCS:
            data = read_dcs(data)
        signers = []
        # some are signed twice
        while data[:1] == b"\x30":
            signed = read_signed_data(data)
            if signed.kind not in CODE_INTEGRITY_POLICIES:
                raise ValueError(f"this is not a signed code integrity policy, but {dotted(signed.kind)}")
            data = signed.content.content
            signers += signed.signers
        policy = Policy(data)
        actions = [rule["action"] for rule in policy.rules]
        props = {
            **policy.props,
            "deny_rules": actions.count("deny"),
            "allow_rules": actions.count("allow"),
            "attribute_rules": actions.count("attribute"),
            "signer_rules": len(policy.signers),
            "signer": together(certificate.subject for certificate in signers),
            "issuer": together(certificate.issuer for certificate in signers),
        }
        yield Item("CiPolicy", "policy", present(props), children=list(policy.items()))

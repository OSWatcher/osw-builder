"""Code integrity policies, written here: no file of Microsoft"""

import struct
from pathlib import PurePosixPath
from uuid import UUID

import pytest
from neogit.resource import Unavailable

from plugins.plugins.cipolicy import CiPolicyExtractor
from tests.golden import FileSource, extract_lines
from tests.test_secure_boot import certificate, der, name, oid, seq

TYPE, PLATFORM, POLICY, BASE = (UUID(int=number) for number in range(1, 5))
DENY, ALLOW, ATTRIBUTE = range(3)
KERNEL, USER = 131, 12
HIGHEST = "65535.65535.65535.65535"
SHA1, SHA256 = b"\x01" * 20, b"\x02" * 32
TBS = b"\x03" * 48


def numbers(*values):
    return struct.pack(f"<{len(values)}I", *values)


def counted(*values):
    return numbers(len(values), *values)


def content(data):
    return numbers(len(data)) + data + bytes(-len(data) % 4)


def text(value=""):
    return content(value.encode("utf-16-le")) + bytes(4)


def version(value="0.0.0.0"):
    return struct.pack("<4H", *(int(part) for part in reversed(value.split("."))))


def rule(action, file_name="", low="0.0.0.0", high="0.0.0.0", digest=b"", **others):
    return {"action": action, "file_name": file_name, "low": low, "high": high, "digest": digest, **others}


def signer(tbs=TBS, root=None, ekus=(), issuer="", publisher="", oem="", files=(), time=0):
    start = numbers(0) + content(tbs) if root is None else numbers(1, root)
    return start + counted(*ekus) + text(issuer) + text(publisher) + text(oem) + counted(*files), time


def group(allowed=(), denied=(), rules=()):
    """Signers with the rules that are exceptions, then rules, by index"""
    signers = (numbers(len(some)) + b"".join(numbers(i) + counted(*e) for i, e in some) for some in (allowed, denied))
    return b"".join(signers) + counted(*rules)


def scenario(value, *groups, inherited=()):
    groups = (*groups, *[group()] * (3 - len(groups)))
    return numbers(value) + counted(*inherited) + numbers(0x800C) + b"".join(groups)


def policy(
    rules=(),
    signers=(),
    scenarios=(),
    last=8,
    options=0x80880000,
    ekus=(),
    update_signers=(),
    ci_signers=(),
    supplemental_signers=(),
    settings=b"",
    filled=None,
):
    """`filled` is a section after 7 that has something in it"""
    counts = len(ekus), len(rules), len(signers), len(scenarios)
    data = numbers(last) + TYPE.bytes_le + PLATFORM.bytes_le + numbers(options, *counts) + version("10.0.1.2")
    data += numbers(len(data)) + b"".join(content(eku) for eku in ekus)
    for r in rules:
        # the tools of Microsoft write this version when there is a hash
        low = HIGHEST if r["digest"] else r["low"]
        data += numbers(r["action"]) + text(r["file_name"]) + version(low) + content(r["digest"])
    data += b"".join(body for body, _ in signers) + counted(*update_signers) + counted(*ci_signers)
    data += b"".join(scenarios) + numbers(0)
    if last == 2:
        return data
    data += settings or numbers(0)
    sections = {
        3: b"".join(
            version(r["high"]) + numbers(len(r.get("apps", ()))) + b"".join(text(app) for app in r.get("apps", ()))
            for r in rules
        )
        + b"".join(struct.pack("<Q", time) for _, time in signers),
        4: b"".join(text(r.get(key, "")) for r in rules for key in ("internal_name", "description", "product")),
        5: b"".join(text(r.get("package", "")) + version(r.get("package_version", "0.0.0.0")) for r in rules),
        6: POLICY.bytes_le + BASE.bytes_le + counted(*supplemental_signers),
        7: b"".join(text(r.get("path", "")) for r in rules),
        8: numbers(0),
        9: numbers(0),
        10: numbers(0, 0) + numbers(0, 0, 0) * len(scenarios),
        11: numbers(0),
    }
    if filled:
        sections[filled] = numbers(1) + sections[filled][4:]
    for number in range(3, last + 1):
        data += numbers(number) + sections[number]
    return data + numbers(last + 1)


def envelope(data, kind="2b0601040182374f01", signer="Signer"):
    """PKCS #7, without the encrypted digest"""
    certificates = der(0xA0, certificate("Policy CA", "Root", 7), certificate(signer, "Policy CA"))
    signers = der(0x31, seq(der(2, b"\1"), seq(name("Policy CA"), der(2, b"\1"))))
    signed = seq(der(2, b"\1"), der(0x31), seq(oid(kind), der(0xA0, der(4, data))), certificates, signers)
    return seq(oid("2a864886f70d010702"), der(0xA0, signed))


@pytest.fixture
def extract(tmp_path):
    def run(data, path="/Windows/System32/CodeIntegrity/driversipolicy.p7b"):
        file = tmp_path / "file"
        file.write_bytes(data)
        extractor = CiPolicyExtractor()
        assert extractor.select.matches(PurePosixPath(path))
        # what neogit checks when it stores the items
        extract_lines(extractor, file, path)
        return list(extractor.extract(FileSource(file, PurePosixPath(path))))

    return run


def children(item, kind):
    return {child.name: child.props for child in item.children if child.kind == kind}


def test_rules_of_each_type(extract):
    rules = (
        rule(ALLOW, "*"),
        rule(DENY, digest=SHA1),
        rule(DENY, digest=SHA256),
        rule(DENY, "old.sys", high="1.2.3.4"),
        rule(DENY, "kernel.exe", low="10.0.1.0", high="10.0.1.99"),
        rule(DENY, "kernel.exe", low="10.0.2.0", high="10.0.2.99"),
        rule(ATTRIBUTE, internal_name="INTERNAL", low="2.0.0.0"),
        rule(DENY, description="A tool", product="Tools", apps=("a", "b")),
        rule(ALLOW, package="Toy_123", package_version="1.0.0.0"),
        rule(ALLOW, path="%OSDRIVE%\\toys\\*"),
        # twice the same, then one that no scenario has
        rule(DENY, digest=SHA1),
        rule(DENY, "forgotten.sys", high=HIGHEST),
    )
    scenarios = scenario(KERNEL, group(rules=range(11))), scenario(USER, group(rules=(0,)), group(rules=(3,)))
    (item,) = extract(policy(rules, scenarios=scenarios))
    assert (item.kind, item.name) == ("CiPolicy", "policy")
    assert item.props == {
        "format": 8,
        "version": "10.0.1.2",
        "policy_type": str(TYPE),
        "platform": str(PLATFORM),
        "policy_id": str(POLICY),
        "base_policy_id": str(BASE),
        "options": "0x80880000",
        "audit": 0,
        "deny_rules": 8,
        "allow_rules": 3,
        "attribute_rules": 1,
        "signer_rules": 0,
    }
    deny = {"action": "deny", "scenarios": "kernel"}
    allow = {"action": "allow", "scenarios": "kernel", "min_version": "0.0.0.0"}
    no_low = {"min_version": "0.0.0.0"}
    assert children(item, "CiFileRule") == {
        "*": {**allow, "file_name": "*", "scenarios": "kernel, user"},
        SHA1.hex(): {**deny, "digest": SHA1.hex(), "algorithm": "sha1"},
        SHA256.hex(): {**deny, "digest": SHA256.hex(), "algorithm": "sha256"},
        "old.sys": {
            **deny,
            **no_low,
            "file_name": "old.sys",
            "max_version": "1.2.3.4",
            "scenarios": "kernel, user (test)",
        },
        "kernel.exe from 10.0.1.0": {
            **deny,
            "file_name": "kernel.exe",
            "min_version": "10.0.1.0",
            "max_version": "10.0.1.99",
        },
        "kernel.exe from 10.0.2.0": {
            **deny,
            "file_name": "kernel.exe",
            "min_version": "10.0.2.0",
            "max_version": "10.0.2.99",
        },
        "INTERNAL from 2.0.0.0": {
            "action": "attribute",
            "scenarios": "kernel",
            "internal_name": "INTERNAL",
            "min_version": "2.0.0.0",
        },
        "A tool": {**deny, **no_low, "description": "A tool", "product": "Tools", "app_ids": "ab"},
        "Toy_123": {**allow, "package": "Toy_123", "package_version": "1.0.0.0"},
        "%OSDRIVE%\\toys\\*": {**allow, "path": "%OSDRIVE%\\toys\\*"},
        "forgotten.sys": {"action": "deny", **no_low, "file_name": "forgotten.sys", "max_version": HIGHEST},
    }


def test_signers(extract):
    rules = rule(ATTRIBUTE, "driver.sys", high="5.0.0.0"), rule(DENY, "bad.sys", high=HIGHEST)
    signers = (
        signer(publisher="Toys", files=(0,)),
        signer(publisher="Toys"),
        # 20,000 days after 1970, in units of 100 ns since 1601
        signer(root=6, ekus=(0,), issuer="CA", oem="Maker", time=116444736000000000 + 20000 * 864000000000),
        signer(tbs=b"\4" * 32),
        signer(tbs=b"\5" * 32),
    )
    kernel = group(allowed=((2, (1,)),), denied=((0, ()), (1, ())))
    user = group(allowed=((1, ()),), denied=((0, ()),))
    data = policy(
        rules,
        signers,
        (scenario(KERNEL, kernel), scenario(USER, user)),
        # 1.3.6.1.4.1.311.10.3.6, with the tag that these tools write
        ekus=(bytes.fromhex("010a2b0601040182370a0306"),),
        update_signers=(3,),
        supplemental_signers=(3,),
    )
    (item,) = extract(data)
    tbs = TBS.hex()
    by_toys = {"tbs_hash": tbs, "publisher": "Toys"}
    assert item.props["signer_rules"] == 5
    assert children(item, "CiSigner") == {
        f"{tbs} Toys": {"action": "deny", "scenarios": "kernel, user", **by_toys},
        f"{tbs} Toys#2": {"action": "deny", "scenarios": "kernel", **by_toys},
        f"{tbs} Toys#3": {"action": "allow", "scenarios": "user", **by_toys},
        "root 6 Maker": {
            "action": "allow",
            "scenarios": "kernel",
            "known_root": 6,
            "ekus": "1.3.6.1.4.1.311.10.3.6",
            "issuer": "CA",
            "oem": "Maker",
            "signed_after": "2024-10-04",
        },
        "04" * 32: {"action": "sign an update of the policy", "tbs_hash": "04" * 32},
        "04" * 32 + "#2": {"action": "sign a supplemental policy", "tbs_hash": "04" * 32},
        "05" * 32: {"action": "unused", "tbs_hash": "05" * 32},
    }
    files = {child.name: children(child, "CiFileRule") for child in item.children if child.kind == "CiSigner"}
    assert {name: list(found) for name, found in files.items() if found} == {
        f"{tbs} Toys": ["driver.sys"],
        # an exception
        "root 6 Maker": ["bad.sys"],
    }
    assert files[f"{tbs} Toys"]["driver.sys"]["max_version"] == "5.0.0.0"


@pytest.mark.parametrize("last", range(2, 12))
def test_formats(extract, last):
    rules = (rule(DENY, "bad.sys", high="1.0.0.0", internal_name="BAD", package="Bad_1", path="C:\\bad"),)
    data = policy(rules, (signer(),), (scenario(KERNEL, group(rules=(0,))), scenario(USER)), last)
    (item,) = extract(data)
    assert item.props["format"] == last
    props = children(item, "CiFileRule")["bad.sys"]
    since = {"max_version": 3, "internal_name": 4, "package": 5, "path": 7}
    assert {key for key in since if key in props} == {key for key, first in since.items() if first <= last}
    assert ("policy_id" in item.props) == (last >= 6)


def test_signed_policy(extract):
    setting = text("PolicyInfo") + text("Information")
    settings = numbers(4) + b"".join(
        (
            setting + text("Name") + numbers(3) + text("Toys"),
            setting + text("Flag") + numbers(0, 1),
            setting + text("Number") + numbers(1, 7),
            setting + text("Bytes") + numbers(2) + content(b"12345"),
        )
    )
    data = policy(settings=settings, options=0x80010000)
    (item,) = extract(envelope(data), "/Windows/System32/CodeIntegrity/CIPolicies/Active/{1}.cip")
    assert item.props["name"] == "Toys"
    assert (item.props["signer"], item.props["issuer"], item.props["audit"]) == ("Signer", "Policy CA", 1)
    # the same policy, without its signature
    (bare,) = extract(data)
    assert bare.props == {key: value for key, value in item.props.items() if key not in ("signer", "issuer")}


def test_policy_signed_twice(extract):
    (item,) = extract(envelope(envelope(policy(), signer="First"), signer="Second"))
    assert item.props["signer"] == "Second + First"


def test_signed_list_of_revoked_files(extract):
    (item,) = extract(envelope(policy(last=3), kind="2b0601040182375d01"), "/Boot/updaterevokesipolicy.p7b")
    assert (item.props["format"], item.props["signer"]) == (3, "Signer")


def test_files_without_a_policy(extract):
    # the place of a file in the component store
    assert extract(b"DCH\x01" + bytes(range(8)), "/Windows/WinSxS/amd64_boot/winsipolicy.p7b") == []
    with pytest.raises(Unavailable):
        extract(b"unsupported reparse tag 0x80000017", "/ProgramData/{1}.cip")


WHOLE = policy((rule(DENY, "bad.sys"),), (signer(),), (scenario(KERNEL),))


@pytest.mark.parametrize(
    "data",
    [
        *(WHOLE[:size] for size in range(0, len(WHOLE), 4)),
        WHOLE + bytes(4),
        WHOLE[:-4] + numbers(10),
        numbers(12) + WHOLE[4:],
        numbers(1) + WHOLE[4:],
        policy(last=2)[:-4],
        policy(last=2)[:-4] + numbers(1),
        policy(last=2) + numbers(3),
        envelope(WHOLE[:-8]),
        envelope(WHOLE, kind="2a864886f70d010701"),
        *(policy(last=11, filled=number) for number in range(8, 12)),
        policy(scenarios=(scenario(KERNEL), scenario(USER, inherited=(0,)))),
        policy((rule(7),)),
    ],
)
def test_what_is_not_understood_is_an_error(extract, data):
    with pytest.raises((ValueError, struct.error, LookupError)):
        extract(data)


def test_patch_of_an_update(extract):
    """WinSxS has patches under the name of the file that they are for"""
    assert extract(bytes(4) + b"PA30" + bytes(40), "/Windows/WinSxS/driverpolicy/f/driversipolicy.p7b") == []

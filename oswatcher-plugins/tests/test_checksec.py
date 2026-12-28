"""The hardening flags of elf and pe, compared with the ones of checksec.py

checksec.json is what checksec.py gives (commit 07b880d, lief 0.17.2) for the binaries of
https://github.com/Wenzel/checksec.py-test-binaries.
They are downloaded, because of their license. For the fortified symbols, its libc is the one of Debian 12.
"""

import json
import tarfile
from io import BytesIO
from pathlib import Path, PurePosixPath

import pytest
import requests

from plugins.plugins.elf import ElfExtractor
from plugins.plugins.pe import PeExtractor
from tests.golden import DATA, FileSource

pytestmark = pytest.mark.integration

EXPECTED = json.loads((DATA / "binaries" / "checksec.json").read_text())
COMMIT = "2cab6fbb72d55afa5907372b08282371b005c327"


def checksec_flags(kind, props):
    """Our properties, in the terms of checksec.py"""
    if kind == "elf":
        return {
            "relro": {"none": "No", "partial": "Partial", "full": "Full"}[props["relro"]],
            "canary": bool(props["canary"]),
            "nx": props["stack"] == "not executable",
            "pie": {None: "DSO", 0: "No", 1: "PIE"}[props.get("pie")],
            "rpath": "rpath" in props,
            "runpath": "runpath" in props,
            "symbols": not props["stripped"],
            "fortified": props["fortified"],
        }
    return {
        "nx": bool(props["nx_compat"]),
        "canary": bool(props["gs"]),
        "dynamic_base": bool(props["dynamic_base"]),
        # not stored for the architectures without them
        "high_entropy_va": bool(props.get("high_entropy_va")),
        "safe_seh": bool(props.get("safe_seh")),
        "seh": not props["no_seh"],
        "force_integrity": bool(props["force_integrity"]),
        "guard_cf": bool(props["guard_cf"]),
        # checksec.py verifies the signature, we only tell if there is one
        "authenticode": bool(props["signed"]),
    }


def check(root: Path, name: PurePosixPath):
    kind = name.parts[0]
    expected = dict(EXPECTED[kind][name.name])
    items = list({"elf": ElfExtractor, "pe": PeExtractor}[kind]().extract(FileSource(root / name, name)))
    if expected.get("pie") == "REL":
        # checksec.py reads the relocatable objects
        assert not items
        return
    if name.name == "libc-2.27.so":
        # checksec.py counts the _chk functions that the libc defines, and we count the imports
        assert expected["fortified"] == 79
        expected["fortified"] = 0
    flags = checksec_flags(kind, items[0].props)
    assert flags == {flag: expected[flag] for flag in flags}


def test_flags_match_checksec(tmp_path):
    """Downloads 5 MB"""
    url = f"https://codeload.github.com/Wenzel/checksec.py-test-binaries/tar.gz/{COMMIT}"
    response = requests.get(url, timeout=300)
    response.raise_for_status()
    with tarfile.open(fileobj=BytesIO(response.content)) as archive:
        archive.extractall(tmp_path, filter="data")
    (root,) = tmp_path.iterdir()
    for kind, names in EXPECTED.items():
        for name in names:
            check(root, PurePosixPath(kind, name))

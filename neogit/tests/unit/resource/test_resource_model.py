"""Unit tests of the resource contract: hash v1, manifests, selection"""
import json
from hashlib import sha256
from pathlib import PurePosixPath

import pytest

from neogit.core.merkle import FSMerkleVisitor
from neogit.core.model import FSDirectoryNode
from neogit.resource import FILESYSTEM, Child, Edge, Manifest, Prop, Ref, Select, hash_v1
from neogit.testing.ini import IniExtractor

A = "a" * 64
B = "b" * 64


@pytest.mark.parametrize(
    "kind, props, content, children, hashed",
    [
        ("Leaf", {}, b"", [], b"v1\0Leaf\0{}\0\0"),
        ("Leaf", {"b": 1, "a": "é"}, "ü", [], 'v1\0Leaf\0{"a":"é","b":1}\0ü\0'.encode()),
        (
            "Dir",
            {},
            b"",
            [Child("Leaf", "a", A, {}), Child("Dir", "z", B, {}), Child("Dir", "b", A, {})],
            f"v1\0Dir\0{{}}\0\0Dir\0b\0{A}\nDir\0z\0{B}\nLeaf\0a\0{A}\n".encode(),
        ),
    ],
    ids=["empty", "props and content", "children"],
)
def test_hash_v1_hashes_the_specified_bytes(kind, props, content, children, hashed):
    assert hash_v1(kind, props, content, children) == sha256(hashed).hexdigest()
    assert hash_v1(kind, props, content, reversed(children)) == sha256(hashed).hexdigest()


def test_hash_v1_golden():
    # printf 'v1\0Dir\0{}\0\0' | sha256sum
    assert hash_v1("Dir", {}, b"", []) == "f16b091bb60e20a1e0d1ad30b66d293c6dd36d994f5d9f99707369c519d1d22e"


def test_hash_v1_tells_kinds_apart():
    assert hash_v1("Dir", {}, b"", []) != hash_v1("Leaf", {}, b"", [])
    assert hash_v1("A", {"value": "x"}, b"", []) != hash_v1("B", {"value": "x"}, b"", [])


# Must stay equal to docs/adr/manifests/filesystem.json in OSWatcher/oswatcher
FILESYSTEM_JSON = """
{
  "name": "filesystem",
  "version": 1,
  "kinds": {
    "Tree": {"props": {}},
    "Blob": {"props": {}}
  },
  "edges": [
    {"from": "Commit", "rel": "OWNS_FILESYSTEM", "to": "Tree", "display": "tree", "title": "Filesystem"},
    {"from": "Tree", "rel": "HAS_CHILD_TREE", "to": "Tree"},
    {"from": "Tree", "rel": "HAS_CHILD_BLOB", "to": "Blob"}
  ]
}
"""


def test_filesystem_manifest_is_the_normative_one():
    assert json.loads(FILESYSTEM.to_json()) == json.loads(FILESYSTEM_JSON)


def test_tree_hasher_is_the_rule_of_the_commit(tmp_path):
    for name in ("b-dir", "a-file", "z-dir", "é"):
        (tmp_path / name).mkdir() if "dir" in name else (tmp_path / name).write_text(name)
    (tmp_path / "link").symlink_to("a-file")
    tree = FSMerkleVisitor().visit(FSDirectoryNode(tmp_path)).return_value
    children = [Child(node.label.name, name, node.hash, {}) for name, node in tree.children.items()]
    assert FILESYSTEM.hash("Tree", {}, children=children[::-1]) == tree.hash


def test_manifest_json_round_trip():
    manifest = Manifest(
        "demo",
        3,
        {"Struct": {"size": Prop("int", "hex"), "packed": Prop("int", "flag"), "kind": Prop("string")}},
        (Edge("Blob", "HAS_STRUCT", "Struct", "struct", "Structs"), Edge("Struct", "HAS_CHILD", "Struct")),
    )
    assert Manifest.from_json(manifest.to_json()) == manifest


def test_references_in_json():
    manifest = Manifest(
        "demo",
        1,
        {"Key": {"id": Prop("string", refs=(Ref("Revoked", "id", "Revoked"), Ref("Lost", "key", "Lost")))}},
        (Edge("Blob", "HAS_KEY", "Key"),),
    )
    assert json.loads(manifest.to_json())["kinds"]["Key"]["props"]["id"] == {
        "type": "string",
        "refs": [
            {"kind": "Revoked", "prop": "id", "title": "Revoked"},
            {"kind": "Lost", "prop": "key", "title": "Lost"},
        ],
    }
    assert Manifest.from_json(manifest.to_json()) == manifest


def test_where_a_reference_looks_and_what_identifies_an_item_in_json():
    ref = Ref("Rule", "id", "Allowed", "neutral", branches="lists/", where={"action": "allow"})
    manifest = Manifest(
        "demo",
        1,
        {"Key": {"id": Prop("string", refs=(ref,)), "file": Prop("string", "path")}},
        (Edge("Blob", "HAS_KEY", "Key", "tree", "Keys", ("id",)),),
    )
    document = json.loads(manifest.to_json())
    assert document["kinds"]["Key"]["props"]["id"]["refs"] == [
        {
            "kind": "Rule",
            "prop": "id",
            "title": "Allowed",
            "tone": "neutral",
            "branches": "lists/",
            "where": {"action": "allow"},
        }
    ]
    assert document["edges"][0]["identity"] == ["id"]
    assert Manifest.from_json(manifest.to_json()) == manifest


@pytest.mark.parametrize(
    "ref",
    [
        ("A`", "id", "T"),
        ("A", "id) DELETE n //", "T"),
        ("A", "id", ""),
        ("A", "id", "T", "loud"),
        ("A", "id", "T", None, None, {"b) DELETE n //": 1}),
    ],
)
def test_invalid_reference_is_rejected(ref):
    with pytest.raises(ValueError):
        Ref(*ref)


def test_an_entry_point_without_display_is_an_attribute():
    manifest = Manifest("a", 1, {"A": {}}, (Edge("Blob", "HAS_A", "A"),))
    assert Manifest.from_json(manifest.to_json()).entry_points == (Edge("Blob", "HAS_A", "A"),)


ENTRY = Edge("Blob", "HAS_A", "A", "tree", "As")


@pytest.mark.parametrize(
    "change, error",
    [
        ({"name": "not a name"}, "identifier"),
        ({"version": 0}, "version"),
        ({"kinds": {"A": {"hash": Prop("string")}}}, "reserved"),
        ({"kinds": {"A": {}, "B`) DELETE n //": {}}}, "identifier"),
        ({"edges": (ENTRY, Edge("A", "HAS_B", "B"))}, "unknown kind B"),
        ({"edges": (ENTRY, Edge("A", "HAS_A", "A", "tree", "As"))}, "only entry points"),
        ({"edges": (Edge("Blob", "HAS_A", "A", display="tree"),)}, "with a title"),
        ({"edges": (Edge("Blob", "HAS_A", "A", title="As"),)}, "with a title"),
        ({"edges": (Edge("Blob", "HAS A", "A", "tree", "As"),)}, "identifier"),
        ({"edges": (Edge("Blob", "HAS_A", "A", "tree", "As", ("b",)),)}, "identity"),
        ({"edges": (ENTRY, Edge("Blob", "ALSO_A", "A", "tree", "As"))}, "more than one edge"),
        ({"edges": (Edge("A", "HAS_A", "A"),)}, "no entry point"),
        ({"hashers": {"B": lambda props, content, children: ""}}, "hasher"),
    ],
)
def test_invalid_manifest_is_rejected(change, error):
    with pytest.raises(ValueError, match=error):
        Manifest(**{"name": "a", "version": 1, "kinds": {"A": {}}, "edges": (ENTRY,), **change})


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        '{"name": "a", "version": 1, "kinds": {}}',
        '{"name": "a", "version": 1, "kinds": {"A": {"props": {"p": {"type": "float"}}}}, "edges": []}',
        '{"name": "a", "version": 1, "kinds": {"A": {"props": {"p": {"kind": "int"}}}}, "edges": []}',
        '{"name": "a", "version": 1, "kinds": {"A": {"props": {"p": {"type": "int", "format": "bool"}}}}, "edges": []}',
    ],
)
def test_malformed_json_is_rejected(text):
    with pytest.raises(ValueError):
        Manifest.from_json(text)


@pytest.mark.parametrize(
    "select, path, mime_types, expected",
    [
        (Select(), "/any/file", [], True),
        (Select(paths=("*.INI",)), "/Windows/win.ini", [], True),
        (Select(paths=("/windows/system32/config/sam",)), "/Windows/System32/config/SAM", [], True),
        (Select(paths=("/etc/*.conf",)), "/etc/a.conf", [], True),
        (Select(paths=("/etc/*.conf",)), "/etc/sub/a.conf", [], False),
        (Select(paths=("/etc/*.conf",)), "/usr/etc/a.conf", [], False),
        (Select(mime_types=("text/plain",)), "/a", ["text/plain"], True),
        (Select(mime_types=("text/plain",)), "/a", [], False),
        (Select(paths=("*.sys",), mime_types=("application/pe",)), "/a.sys", ["text/plain"], False),
        (Select(paths=("*.sys",), mime_types=("application/pe",)), "/a.sys", ["application/pe"], True),
    ],
)
def test_select(select, path, mime_types, expected):
    assert select.matches(PurePosixPath(path), mime_types) is expected


def test_select_rejects_recursive_globs():
    with pytest.raises(ValueError):
        Select(paths=("/usr/**/x",))


def test_ini_manifest_hashes_with_v1():
    assert not IniExtractor.manifest.hashers
    assert IniExtractor.manifest.containers == {"IniFile", "IniSection"}

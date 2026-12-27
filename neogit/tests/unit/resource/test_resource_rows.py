"""Unit tests of the conversion of an item stream into the rows to write"""
import tracemalloc
from pathlib import PurePosixPath

import pytest

from neogit.resource import BlobSource, Child, Edge, Item, Link, Manifest, Node, Prop, hash_v1, rows
from neogit.testing.ini import IniExtractor

SOURCE = ("Blob", "0" * 40)

TREE = Manifest(
    name="demo",
    version=1,
    kinds={"Dir": {}, "Leaf": {"value": Prop("int")}},
    edges=(
        Edge("Blob", "HAS_DEMO", "Dir", display="tree", title="Demo"),
        Edge("Dir", "HAS_DIR", "Dir"),
        Edge("Dir", "HAS_LEAF", "Leaf"),
    ),
)


def ini_items(text: str):
    source = BlobSource("0" * 40, PurePosixPath("/etc/a.ini"), lambda blob_hash: iter([text.encode()]))
    return IniExtractor().extract(source)


def test_ini_extraction():
    (ini_file,) = ini_items("[b]\nKey = 1 = 2\nflag\n[DEFAULT]\n; comment\n[é]\nclé = été\n")
    assert (ini_file.kind, ini_file.name) == ("IniFile", "ini")
    sections = {
        section.name: [(key.kind, key.name, dict(key.props)) for key in section.children]
        for section in ini_file.children
    }
    assert sections == {
        "b": [("IniKey", "Key", {"value": "1 = 2"}), ("IniKey", "flag", {"value": ""})],
        "DEFAULT": [],
        "é": [("IniKey", "clé", {"value": "été"})],
    }


def test_rows_of_an_ini_file():
    key = hash_v1("IniKey", {"value": "1"}, b"", [])
    section = hash_v1("IniSection", {}, b"", [Child("IniKey", "k", key, {})])
    ini_file = hash_v1("IniFile", {}, b"", [Child("IniSection", "s", section, {})])
    assert list(rows(IniExtractor.manifest, *SOURCE, ini_items("[s]\nk = 1\n"))) == [
        Node("IniKey", key, {"value": "1"}),
        Node("IniSection", section, {}),
        Link("IniSection", section, "HAS_KEY", "k", "IniKey", key),
        Node("IniFile", ini_file, {}),
        Link("IniFile", ini_file, "HAS_SECTION", "s", "IniSection", section),
        Link(*SOURCE, "HAS_INI", "ini", "IniFile", ini_file),
    ]


def test_hasher_of_the_manifest_replaces_hash_v1():
    manifest = Manifest(
        TREE.name, 1, TREE.kinds, TREE.edges, hashers={"Leaf": lambda props, content, children: f"{content}{props}"}
    )
    leaf, *_ = rows(manifest, *SOURCE, [Item("Dir", "d", children=[Item("Leaf", "l", {"value": 1}, "full")])])
    assert leaf == Node("Leaf", "full{'value': 1}", {"value": 1})


@pytest.mark.parametrize(
    "item, error",
    [
        (Item("Leaf", "x"), "no edge from Blob to Leaf"),
        (Item("Other", "x"), "no edge from Blob to Other"),
        (Item("Dir", "x", {"value": 1}), "does not allow Dir.value"),
        (Item("Dir", "x", children=[Item("Leaf", "y", {"value": "1"})]), "does not allow Leaf.value"),
        (Item("Dir", "x", children=[Item("Leaf", "y", {"value": True})]), "does not allow Leaf.value"),
        (Item("Dir", "x", content="text"), "content cannot be hashed"),
        (Item("Dir", "x", children=[Item("Leaf", "y"), Item("Leaf", "y", {"value": 1})]), "same kind and name"),
    ],
)
def test_items_outside_of_the_manifest_are_rejected(item, error):
    with pytest.raises(ValueError, match=error):
        list(rows(TREE, *SOURCE, [item]))


def test_a_wide_tree_is_read_lazily_in_bounded_memory():
    width = 1000
    created = 0

    def leaves():
        nonlocal created
        for i in range(width):
            created += 1
            yield Item("Leaf", f"leaf-{i}", {"value": i})

    directories = (Item("Dir", f"dir-{i}", children=leaves()) for i in range(width))
    closed = 0
    try:
        for row in rows(TREE, *SOURCE, [Item("Dir", "root", children=directories)]):
            if isinstance(row, Node) and row.kind == "Dir" and closed < width:
                closed += 1
                assert created == closed * width
                if closed == width * 9 // 10:
                    # tracing is slow, and the last 100,000 leaves are enough to see if they stay in memory
                    tracemalloc.start()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert created == width * width
    # one directory of 1000 leaves, and the last 100 directories: 0.5 MB. The traced leaves take 40 MB
    assert peak < 2_000_000


def test_a_deep_tree_does_not_recurse():
    depth = 2000

    def nested(level: int):
        if level < depth:
            yield Item("Dir", f"level-{level}", children=nested(level + 1))

    result = list(rows(TREE, *SOURCE, nested(0)))
    assert sum(isinstance(row, Node) for row in result) == depth
    assert result[-1].name == "level-0"

# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""The filesystem, as a resource: the kinds that a commit stores, and that extractors read"""

from hashlib import sha1
from typing import Iterator, Mapping, Sequence

from neo4j import Record, Session

from .model import Child, Content, Edge, Manifest, PropValue

TREE = "Tree"
BLOB = "Blob"
# set on a Blob that was committed by its hash, and whose bytes are in no storage. Bookkeeping, like a run record
ABSENT = "absent"


def _hash_tree(props: Mapping[str, PropValue], content: Content, children: Sequence[Child]) -> str:
    """The rule of FSMerkleVisitor

    The visitor also sorts a symlink among the directories if its target is a directory on the capturing host. The
    graph does not tell which ones, so fsck reports these trees.
    """
    digest = sha1()
    for child in sorted(children, key=lambda c: (c.kind != TREE, c.name)):
        digest.update(f"{child.name}{child.hash}\n".encode())
    return digest.hexdigest()


FILESYSTEM = Manifest(
    name="filesystem",
    version=1,
    kinds={TREE: {}, BLOB: {}},
    edges=(
        Edge("Commit", "OWNS_FILESYSTEM", TREE, display="tree", title="Filesystem"),
        Edge(TREE, "HAS_CHILD_TREE", TREE),
        Edge(TREE, "HAS_CHILD_BLOB", BLOB),
    ),
    hashers={TREE: _hash_tree},
)


def iter_blobs(session: Session, tree_hash: str, props: Sequence[str], with_mime_types: bool) -> Iterator[Record]:
    """Walk a tree: for each path, the names leading to a blob, its hash, MIME types and the requested properties"""
    mime_types = "[(b)-[:HAS_MIME_TYPE]->(m:MimeType) | m.mime]" if with_mime_types else "[]"
    query = f"""
    MATCH path = (:Tree {{hash: $tree_hash}})-[:HAS_CHILD_TREE|HAS_CHILD_BLOB*]->(b:Blob)
    RETURN [r IN relationships(path) | r.name] AS names, b.hash AS hash, {mime_types} AS mime_types,
           [prop IN $props | b[prop]] AS props
    """
    yield from session.run(query, tree_hash=tree_hash, props=props)

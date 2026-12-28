# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Writes resources to the graph. Labels and relationship types only come from the manifests"""

from collections import defaultdict
from itertools import islice
from typing import DefaultDict, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Tuple, Union

from attrs import define, field
from neo4j import Driver, ManagedTransaction

from .model import Child, Item, Manifest, PropValue

# rows written by one transaction
BATCH_SIZE = 5000


class Node(NamedTuple):
    kind: str
    hash: str
    props: Mapping[str, PropValue]


class Link(NamedTuple):
    from_kind: str
    from_hash: str
    rel: str
    name: str
    to_kind: str
    to_hash: str


@define
class _Open:
    """An item whose children are being read"""

    item: Item
    pending: Iterator[Item]
    children: List[Child] = field(factory=list)


def _check(manifest: Manifest, item: Item):
    specs = manifest.kinds[item.kind]
    for name, value in item.props.items():
        if name not in specs or not specs[name].accepts(value):
            raise ValueError(f"{manifest.name}: the manifest does not allow {item.kind}.{name} = {value!r}")
    if item.content and item.kind in manifest.containers:
        raise ValueError(f"{manifest.name}: {item.kind} can have children, its content cannot be hashed")


def rows(manifest: Manifest, source_kind: str, source_hash: str, items: Iterable[Item]) -> Iterator[Union[Node, Link]]:
    """Hash a tree of items bottom-up, into the nodes and links to write

    The next item is only requested when the rows of the previous one were consumed, and a link always comes
    after its two nodes. Only the direct children of the open containers are in memory.
    """
    # an explicit stack, because the depth of the tree is not ours to choose
    root = _Open(Item(source_kind, ""), iter(items))
    stack = [root]
    while True:
        top = stack[-1]
        item = next(top.pending, None)
        if item is not None:
            manifest.rel(top.item.kind, item.kind)
            _check(manifest, item)
            stack.append(_Open(item, iter(item.children)))
            continue
        stack.pop()
        if top is root:
            return
        item, children = top.item, top.children
        if item.kind not in manifest.hashers and len({(c.kind, c.name) for c in children}) != len(children):
            raise ValueError(f"{manifest.name}: {item.kind} {item.name!r} has two children of the same kind and name")
        item_hash = manifest.hash(item.kind, item.props, item.content, children)
        yield Node(item.kind, item_hash, item.props)
        for child in children:
            rel = manifest.rel(item.kind, child.kind)
            yield Link(item.kind, item_hash, rel, child.name, child.kind, child.hash)
        parent = stack[-1]
        if parent is root:
            rel = manifest.rel(source_kind, item.kind)
            yield Link(source_kind, source_hash, rel, item.name, item.kind, item_hash)
        else:
            parent.children.append(Child(item.kind, item.name, item_hash, item.props))


def _write_nodes(tx: ManagedTransaction, nodes: Iterable[Node]):
    # by hash: a node repeated in the batch is sent once
    by_kind: DefaultDict[str, Dict[str, Mapping[str, PropValue]]] = defaultdict(dict)
    for node in nodes:
        by_kind[node.kind][node.hash] = node.props
    for kind, props_by_hash in by_kind.items():
        tx.run(
            f"UNWIND $rows AS row MERGE (n:{kind} {{hash: row[0]}}) ON CREATE SET n += row[1]",
            rows=[[node_hash, dict(props)] for node_hash, props in props_by_hash.items()],
        ).consume()


def _write_links(tx: ManagedTransaction, links: Iterable[Link]):
    by_type: DefaultDict[Tuple[str, str, str], List[List[str]]] = defaultdict(list)
    for link in links:
        by_type[link.from_kind, link.rel, link.to_kind].append([link.from_hash, link.name, link.to_hash])
    for (from_kind, rel, to_kind), values in by_type.items():
        tx.run(
            f"""
            UNWIND $rows AS row
            MATCH (parent:{from_kind} {{hash: row[0]}})
            MATCH (child:{to_kind} {{hash: row[2]}})
            MERGE (parent)-[:{rel} {{name: row[1]}}]->(child)
            """,
            rows=values,
        ).consume()


def _write_batch(tx: ManagedTransaction, nodes: List[Node], links: List[Link]):
    _write_nodes(tx, nodes)
    _write_links(tx, links)


def _write_record(tx: ManagedTransaction, manifest: Manifest, source_kind: str, source_hash: str, version: int):
    """Set the run record, and return the previous one"""
    record = tx.run(
        f"""
        MATCH (source:{source_kind} {{hash: $hash}})
        WITH source, source.{manifest.run_record} AS previous
        SET source.{manifest.run_record} = $version
        RETURN previous
        """,
        hash=source_hash,
        version=version,
    ).single()
    if record is None:
        raise LookupError(f"No {source_kind} with hash {source_hash}")
    return record["previous"]


def _finish(tx: ManagedTransaction, manifest: Manifest, source_kind: str, source_hash: str, entries: List[Link]):
    if _write_record(tx, manifest, source_kind, source_hash, manifest.version) is not None:
        # replace what the previous extraction attached
        rels = "|".join({e.rel for e in manifest.entry_points if e.from_kind == source_kind})
        tx.run(f"MATCH (:{source_kind} {{hash: $hash}})-[r:{rels}]->() DELETE r", hash=source_hash).consume()
    remaining = iter(entries)
    while batch := list(islice(remaining, BATCH_SIZE)):
        _write_links(tx, batch)


def persist(driver: Driver, manifest: Manifest, source_kind: str, source_hash: str, items: Iterable[Item]):
    """Store what was extracted from a source node, and record it

    Nothing is attached to the source until everything is stored: readers see all of it or nothing.
    """
    nodes: List[Node] = []
    links: List[Link] = []
    entries: List[Link] = []
    with driver.session() as session:
        for row in rows(manifest, source_kind, source_hash, items):
            if isinstance(row, Node):
                nodes.append(row)
            elif row.from_kind == source_kind:
                entries.append(row)
            else:
                links.append(row)
            if len(nodes) + len(links) >= BATCH_SIZE:
                session.execute_write(_write_batch, nodes, links)
                nodes.clear()
                links.clear()
        session.execute_write(_write_batch, nodes, links)
        session.execute_write(_finish, manifest, source_kind, source_hash, entries)


def recorded_version(driver: Driver, manifest: Manifest, source_kind: str, source_hash: str) -> Optional[int]:
    """The run record of a source node, None if there is none"""
    with driver.session() as session:
        record = session.run(
            f"MATCH (source:{source_kind} {{hash: $hash}}) RETURN source[$record]",
            hash=source_hash,
            record=manifest.run_record,
        ).single()
        return None if record is None else record[0]


def record_complete(driver: Driver, manifest: Manifest, source_kind: str, source_hash: str):
    """Record that this version extracted everything there is below a source, which keeps what is attached to it"""
    with driver.session() as session:
        session.execute_write(_write_record, manifest, source_kind, source_hash, manifest.version)


def record_unavailable(driver: Driver, manifest: Manifest, source_kind: str, source_hash: str):
    """Record that this version cannot extract the source. What a previous version attached stays"""
    with driver.session() as session:
        session.execute_write(_write_record, manifest, source_kind, source_hash, -manifest.version)


def register(driver: Driver, manifest: Manifest):
    """Store the manifest, and create the constraints of its kinds"""
    with driver.session() as session:
        for label, prop in [("Manifest", "name"), *((kind, "hash") for kind in manifest.kinds)]:
            session.run(f"CREATE CONSTRAINT IF NOT EXISTS FOR (n:{label}) REQUIRE n.{prop} IS UNIQUE").consume()
        session.run(
            """
            MERGE (m:Manifest {name: $name})
            WITH m WHERE m.json IS NULL OR m.json <> $json
            SET m.version = $version, m.json = $json
            """,
            name=manifest.name,
            version=manifest.version,
            json=manifest.to_json(),
        ).consume()


def stored_manifests(driver: Driver) -> List[Manifest]:
    """The manifests of this graph. They have no hashers"""
    with driver.session() as session:
        return [Manifest.from_json(json) for (json,) in session.run("MATCH (m:Manifest) RETURN m.json")]

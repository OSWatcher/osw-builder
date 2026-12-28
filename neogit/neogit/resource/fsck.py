# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Checks that containers still have the hash of their content"""

import logging
from importlib.metadata import entry_points
from typing import Iterable, Iterator, List, Optional

from attrs import frozen
from neo4j import Driver

from .model import Child, Manifest

logger = logging.getLogger(__name__)

# length of a hash v1. The kinds hashed otherwise use SHA-1
_HASH_V1_LENGTH = 64


@frozen
class Checked:
    kind: str
    hash: Optional[str]
    # None when the kind is not hashed with hash v1, and the package that knows how is not installed
    expected: Optional[str]

    @property
    def mismatch(self) -> bool:
        return self.expected is not None and self.hash != self.expected


def installed_manifests() -> List[Manifest]:
    """The manifests of the installed packages, with their hashers

    A package publishes them in the entry point group ``neogit.manifests``, as an iterable of Manifest.
    """
    manifests: List[Manifest] = []
    for entry_point in entry_points(group="neogit.manifests"):
        try:
            manifests.extend(entry_point.load())
        except ImportError as e:
            logger.warning("Manifests %s are not importable: %s", entry_point.value, e)
    return manifests


def _projection(node: str, props: Iterable[str]) -> str:
    return f"{node} {{{', '.join(f'.{prop}' for prop in sorted(props))}}}"


def _check_kind(driver: Driver, manifest: Manifest, kind: str, limit: Optional[int]) -> Iterator[Checked]:
    edges = [e for e in manifest.edges if e.from_kind == kind]
    # hash v1 covers them all, and a node of a previous version can have one that the manifest dropped since. The kinds
    # hashed otherwise have more on their nodes than what they hash
    props_of_node = "properties(n)" if kind not in manifest.hashers else _projection("n", manifest.kinds[kind])
    child_props = {prop for e in edges for prop in manifest.kinds[e.to_kind]}
    query = f"""
    MATCH (n:{kind})
    {"" if limit is None else "WITH n LIMIT $limit"}
    RETURN n.hash AS hash, {props_of_node} AS props, COLLECT {{
        MATCH (n)-[r:{"|".join({e.rel for e in edges})}]->(c)
        RETURN [labels(c)[0], coalesce(r.name, ""), c.hash, {_projection("c", child_props)}]
        ORDER BY id(r)
    }} AS children
    """
    # a hash can depend on the order of the children (struct fields): the relationship ids are the only trace of it.
    # a directory can have 100,000 children: do not buffer too many of them
    with driver.session(fetch_size=100, notifications_disabled_categories=["DEPRECATION", "UNRECOGNIZED"]) as session:
        for stored_hash, props, children in session.run(query, limit=limit):
            if kind not in manifest.hashers and stored_hash and len(stored_hash) != _HASH_V1_LENGTH:
                yield Checked(kind, stored_hash, None)
                continue
            # a property that is not set is null in a projection
            props = {name: value for name, value in props.items() if value is not None and name != "hash"}
            yield Checked(kind, stored_hash, manifest.hash(kind, props, b"", [Child(*c) for c in children]))


def fsck(
    driver: Driver, manifests: Iterable[Manifest], kind: Optional[str] = None, limit: Optional[int] = None
) -> Iterator[Checked]:
    """Recompute the hash of the containers from their children

    The kinds without children are not checked: part of what they hash may not be in the graph.

    Args:
        manifests: the manifests to check. They need their hashers for the kinds not hashed with hash v1
        kind: check only this kind
        limit: check at most this number of nodes of each kind
    """
    containers = {container: manifest for manifest in manifests for container in sorted(manifest.containers)}
    if kind is not None:
        if kind not in containers:
            raise ValueError(f"{kind} is not a container. Containers: {', '.join(containers)}")
        containers = {kind: containers[kind]}
    for container, manifest in containers.items():
        yield from _check_kind(driver, manifest, container, limit)

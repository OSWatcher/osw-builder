# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""The resource contract: what an extractor declares, receives and yields"""

import json
import re
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Callable,
    ContextManager,
    Dict,
    FrozenSet,
    Iterable,
    Mapping,
    NamedTuple,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    Union,
    runtime_checkable,
)

from attrs import asdict, field, frozen

PropValue = Union[str, int]
Content = Union[str, bytes]

_canonical_json = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode

# manifest names, labels, relationship types and properties are interpolated into Cypher
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PROP_TYPES = {"string": str, "int": int}
_PROP_FORMATS = (None, "hex", "json", "flag", "path", "sibling")


def _check_identifiers(*names: str):
    for name in names:
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
            raise ValueError(f"{name!r} is not a valid identifier")


class Child(NamedTuple):
    """What a container hash can depend on. The props are the stored ones"""

    kind: str
    name: str
    hash: str
    props: Mapping[str, PropValue]


# computes a node hash from (props, content, children).
# The children are in the order the extractor yielded them. Do not depend on it for a new kind: fsck reads them in the
# order of the relationship ids, which is another one if Neo4j reused the ids of deleted relationships
Hasher = Callable[[Mapping[str, PropValue], Content, Sequence[Child]], str]


def hash_v1(kind: str, props: Mapping[str, PropValue], content: Content, children: Iterable[Child]) -> str:
    """Kind-tagged SHA-256, the hash of every kind without a hasher of its own"""
    digest = sha256(f"v1\0{kind}\0{_canonical_json(dict(props))}\0".encode())
    digest.update(content.encode() if isinstance(content, str) else content)
    digest.update(b"\0")
    for child in sorted(children, key=lambda c: (c.kind, c.name)):
        digest.update(f"{child.kind}\0{child.name}\0{child.hash}\n".encode())
    return digest.hexdigest()


@frozen
class Ref:
    """What a property refers to: the nodes of a kind, of any manifest, that have the same value in one of theirs

    Readers show the title, with the first commit that has such a node. As a warning, unless the tone is neutral.
    """

    kind: str
    prop: str
    title: str
    tone: Optional[str] = None
    # start of the names of the branches whose commits date it. All of them by default
    branches: Optional[str] = None
    # only the nodes that have these values too
    where: Mapping[str, PropValue] = field(factory=dict)

    def __attrs_post_init__(self):
        _check_identifiers(self.kind, self.prop, *self.where)
        if not self.title:
            raise ValueError(f"The reference to {self.kind}.{self.prop} needs a title")
        if self.tone not in (None, "neutral"):
            raise ValueError(f"Unknown tone {self.tone!r}")


@frozen
class Prop:
    """A property stored on a node

    The format is a display hint: an int that is 0 or 1 is a flag, a path is one of a file of the same commit, and a
    sibling is the name of an item next to this one.
    """

    type: str
    format: Optional[str] = None
    refs: Tuple[Ref, ...] = ()

    def __attrs_post_init__(self):
        if self.type not in _PROP_TYPES:
            raise ValueError(f"Unknown property type {self.type!r}")
        if self.format not in _PROP_FORMATS:
            raise ValueError(f"Unknown property format {self.format!r}")

    def accepts(self, value: Any) -> bool:
        return isinstance(value, _PROP_TYPES[self.type]) and not isinstance(value, bool)


@frozen
class Edge:
    """An allowed (from_kind)-[rel]->(to_kind)

    Only entry points have a display and a title. One without them is an attribute of the node, not something to browse.
    An entry point can have an identity: the properties that make two items the same one, in two versions, when the name
    of their file changes with the version.
    """

    from_kind: str
    rel: str
    to_kind: str
    display: Optional[str] = None
    title: Optional[str] = None
    identity: Tuple[str, ...] = ()


@frozen
class Manifest:
    """Describes the resource kinds of one extractor

    Kinds are hashed with hash v1, unless ``hashers`` has another function for them.
    """

    name: str
    version: int
    kinds: Mapping[str, Mapping[str, Prop]]
    edges: Tuple[Edge, ...]
    hashers: Mapping[str, Hasher] = field(factory=dict, eq=False, repr=False)
    # kinds with an outgoing edge
    containers: FrozenSet[str] = field(init=False, eq=False, repr=False)
    _rels: Dict[Tuple[str, str], str] = field(init=False, eq=False, repr=False)

    @containers.default
    def _default_containers(self):
        return frozenset(e.from_kind for e in self.edges if e.from_kind in self.kinds)

    @_rels.default
    def _default_rels(self):
        return {(e.from_kind, e.to_kind): e.rel for e in self.edges}

    def __attrs_post_init__(self):
        _check_identifiers(self.name, *self.kinds)
        if not isinstance(self.version, int) or self.version < 1:
            # a run record stores the version, and its opposite
            raise ValueError(f"{self.name}: the version must be a positive integer")
        for kind, props in self.kinds.items():
            _check_identifiers(*props)
            if "hash" in props:
                raise ValueError(f"{self.name}: {kind}.hash is reserved")
        for edge in self.edges:
            _check_identifiers(edge.from_kind, edge.rel, edge.to_kind)
            if edge.to_kind not in self.kinds:
                raise ValueError(f"{self.name}: edge to unknown kind {edge.to_kind}")
            if bool(edge.display) != bool(edge.title) or (edge.display and edge.from_kind in self.kinds):
                raise ValueError(f"{self.name}: only entry points have a display, with a title: {edge}")
            if edge.identity and (
                edge.from_kind in self.kinds or not set(edge.identity) <= self.kinds[edge.to_kind].keys()
            ):
                raise ValueError(
                    f"{self.name}: the identity of an entry point is made of properties of its kind: {edge}"
                )
        if len(self._rels) != len(self.edges):
            raise ValueError(f"{self.name}: more than one edge between the same two kinds")
        if not self.entry_points:
            raise ValueError(f"{self.name}: no entry point")
        if not self.hashers.keys() <= self.kinds.keys():
            raise ValueError(f"{self.name}: hasher of an unknown kind")

    @property
    def entry_points(self) -> Tuple[Edge, ...]:
        return tuple(e for e in self.edges if e.from_kind not in self.kinds)

    @property
    def run_record(self) -> str:
        """Property of a source node telling which version was extracted from it"""
        return f"extracted_{self.name}"

    def rel(self, from_kind: str, to_kind: str) -> str:
        try:
            return self._rels[from_kind, to_kind]
        except KeyError:
            raise ValueError(f"{self.name}: no edge from {from_kind} to {to_kind}") from None

    def hash(
        self, kind: str, props: Mapping[str, PropValue], content: Content = b"", children: Sequence[Child] = ()
    ) -> str:
        hasher = self.hashers.get(kind)
        return hasher(props, content, children) if hasher else hash_v1(kind, props, content, children)

    def to_json(self) -> str:
        def is_set(_, value):
            return value is not None and value != () and value != {}

        return json.dumps(
            {
                "name": self.name,
                "version": self.version,
                "kinds": {
                    kind: {"props": {name: asdict(prop, filter=is_set) for name, prop in props.items()}}
                    for kind, props in self.kinds.items()
                },
                "edges": [
                    {"from": e.from_kind, "rel": e.rel, "to": e.to_kind}
                    | ({"display": e.display, "title": e.title} if e.display else {})
                    | ({"identity": list(e.identity)} if e.identity else {})
                    for e in self.edges
                ],
            },
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, text: str, hashers: Optional[Mapping[str, Hasher]] = None) -> "Manifest":
        """Raises ValueError if the document is not a valid manifest"""
        try:
            doc = json.loads(text)
            return cls(
                name=doc["name"],
                version=doc["version"],
                kinds={
                    kind: {
                        name: Prop(**{**prop, "refs": tuple(Ref(**ref) for ref in prop.get("refs", ()))})
                        for name, prop in spec["props"].items()
                    }
                    for kind, spec in doc["kinds"].items()
                },
                edges=tuple(
                    Edge(
                        edge["from"],
                        edge["rel"],
                        edge["to"],
                        edge.get("display"),
                        edge.get("title"),
                        tuple(edge.get("identity", ())),
                    )
                    for edge in doc["edges"]
                ),
                hashers=hashers or {},
            )
        except (AttributeError, KeyError, TypeError) as e:
            raise ValueError(f"Malformed manifest: {e!r}") from e


@frozen
class Item:
    """A node to store, and the edge name leading to it from its parent (or from the source)"""

    kind: str
    name: str
    props: Mapping[str, PropValue] = field(factory=dict)
    # hashed but not stored. Only for kinds that cannot have children: fsck could not check the others
    content: Content = b""
    # may be a generator: consumed once, and only when the previous siblings are done
    children: Iterable["Item"] = ()


class Unavailable(Exception):
    """Something the extraction needs can never be had: do not retry"""


def _lower(values: Tuple[str, ...]) -> Tuple[str, ...]:
    return tuple(value.lower() for value in values)


@frozen
class Select:
    """Which files an extractor wants: any of the paths, and any of the MIME types. An empty tuple accepts all

    Paths are globs, matched ignoring case like ``PurePath.match``: ``*.ini`` and ``config/SAM`` match the end
    of the path, ``/etc/*.conf`` the whole path. ``*`` stays inside one directory and ``**`` is not supported.
    """

    paths: Tuple[str, ...] = field(default=(), converter=_lower)
    mime_types: Tuple[str, ...] = field(default=(), converter=_lower)

    def __attrs_post_init__(self):
        if any("**" in p for p in self.paths):
            raise ValueError("** is not supported")

    def matches(self, path: PurePosixPath, mime_types: Iterable[str] = ()) -> bool:
        if self.mime_types and not any(m in self.mime_types for m in mime_types):
            return False
        if not self.paths:
            return True
        lower_path = PurePosixPath(str(path).lower())
        return any(lower_path.match(p) for p in self.paths)


class Source(Protocol):
    """The file being extracted"""

    @property
    def hash(self) -> str:
        ...

    @property
    def path(self) -> PurePosixPath:
        """Where the commit has it. The first in alphabetical order, if there are several"""

    def local_path(self) -> ContextManager[Path]:
        """Download the file, until the context exits"""


class Extractor(Protocol):
    @property
    def manifest(self) -> Manifest:
        ...

    @property
    def select(self) -> Select:
        ...

    def extract(self, src: Source) -> Iterable[Item]:
        """Yield the top-level items. Raises Unavailable if there will never be any"""


@runtime_checkable
class TreeExtractor(Protocol):
    """Reads several files of a commit together. What it yields is about the whole system, attached to its root Tree

    It has a manifest of its own, whose entry points are all on the Tree.
    """

    @property
    def manifest(self) -> Manifest:
        ...

    @property
    def select(self) -> Select:
        """By path only"""

    def extract_tree(self, files: Sequence[Source]) -> Iterable[Item]:
        """Yield the items from all the files it selects, sorted by path. A file at two paths is there twice"""


AnyExtractor = Union[Extractor, TreeExtractor]

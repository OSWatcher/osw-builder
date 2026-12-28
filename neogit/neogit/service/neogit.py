# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Contains main Neogit class"""
import logging
import os
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Mapping, Optional, Sequence

from neo4j import GraphDatabase, Transaction
from neomodel import db

from neogit.config import ObjectConfig, settings
from neogit.console import DEFAULT_ADAPTER, RichConsoleAdapter
from neogit.core.model import FSDirectoryNode
from neogit.diff import diff_trees
from neogit.init.render import InitSummary, build_init_summary
from neogit.merkle import NeoMerkleTreeBuilder
from neogit.model import FSDiffObject, FSSearchResult, FSSearchType
from neogit.model.neo import Branch as NeoBranch
from neogit.model.neo import Commit as NeoCommit
from neogit.object_storage import (
    ContainerAlreadyExists,
    LibcloudObjectStorage,
    ObjectDoesNotExistError,
    TSObjectStorage,
)
from neogit.resource import (
    ABSENT,
    FILESYSTEM,
    AnyExtractor,
    Checked,
    Item,
    Manifest,
    Report,
    extract_tree,
    fsck,
    installed_manifests,
    persist,
    recorded_version,
    register,
    stored_manifests,
)
from neogit.search import search_by_filename, search_by_path, search_by_sha1
from neogit.utils import setup_logging


def measure_time(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        start = datetime.now()
        res = method(self, *args, **kwargs)
        end = datetime.now()
        self._log.debug("%s execution time: %s", method.__name__, end - start)
        return res

    return wrapper


class Neogit:
    def __init__(
        self, object_driver_ts: Optional[TSObjectStorage] = None, gui_enabled: bool = False, debug: bool = False
    ):
        """Initializes a Neogit instance, connects to Neo4j DB and Object Storage"""
        setup_logging(debug)
        if object_driver_ts is None:
            obj_config = ObjectConfig.from_settings(settings)
            object_driver_ts = TSObjectStorage(LibcloudObjectStorage, obj_config)
        self._log = logging.getLogger(f"{self.__class__.__module__}.{self.__class__.__name__}")
        self._gui_enabled = gui_enabled
        # dynaconf settings are list, need to convert to tuple
        creds = tuple(settings.neo4j.creds) if settings.neo4j.creds is not None else None
        self._graph_driver = GraphDatabase.driver(settings.neo4j.url, auth=creds)
        db.set_connection(settings.neo4j.url_full)
        self.db = db
        self._object_driver_ts = object_driver_ts
        self._object_driver = self._object_driver_ts.instance

    def init(self) -> InitSummary:
        """Initialize a neogit repository by creating indexes and constraints, and storing the filesystem manifest"""
        register(self._graph_driver, FILESYSTEM)
        with self._graph_driver.session() as session:
            constraints = {
                "Blob": ["sha1sum"],
                "Tree": ["sha1sum"],
                "Commit": ["hash", "sha1sum"],
                "Branch": ["name"],
            }
            for label, unique_prop_list in constraints.items():
                for unique_prop in unique_prop_list:
                    self._log.debug("Graph: creating unique contraint on %s:%s", label, unique_prop)
                    session.run(
                        f"CREATE CONSTRAINT IF NOT EXISTS FOR (n:{label}) REQUIRE n.{unique_prop} IS UNIQUE"  # noqa: E231,E501
                    )
        # init object storage container
        container_name = settings.object.container_name
        try:
            self._log.debug("Object: creating container '%s'", container_name)
            self._object_driver.create_container(container_name)
        except ContainerAlreadyExists:
            pass
        return build_init_summary(settings)

    @measure_time
    def commit(
        self,
        name: str,
        root: Path,
        desc: Optional[str] = None,
        branch_name: Optional[str] = None,
        unique: bool = False,
        before: Optional[str] = None,
        date: Optional[datetime] = None,
        hashes: Optional[Mapping[str, str]] = None,
    ) -> str:
        """Compute the Merkle TreeNode for the root directory and insert a new commit in the database.

        Args:
            name: Commit name/identifier
            root: Root directory path to commit
            desc: Optional commit description
            branch_name: Branch to commit to (defaults to settings.branch)
            unique: If True, don't create duplicate commits with same name on branch
            before: Insert commit before this commit name (for history rewriting)
            date: Optional commit date. If None, uses datetime.now()
            hashes: SHA-1 of the files whose bytes are not in root, by path below it. There must be a placeholder at
                each path. If the object storage does not have the bytes either, extractors record the file as
                unavailable

        Returns:
            Commit hash of the created commit
        """
        branch_name = branch_name or settings.branch
        if not root.exists():
            raise ValueError(f"Root directory {root} does not exist")
        known = {root / path: sha1 for path, sha1 in (hashes or {}).items()}
        for placeholder in known:
            if not placeholder.is_file():
                raise ValueError(f"No placeholder at {placeholder}")
        with db.write_transaction as transaction_proxy:
            try:
                branch = NeoBranch.nodes.get(name=branch_name)
            except NeoBranch.DoesNotExist:
                # ensure branch is created
                branch = NeoBranch(name=branch_name)
                branch.save()
            else:
                if unique:
                    # check if that commit already exists in that branch
                    found = branch.commit_exists(name)
                    if found:
                        return found.hash

            # commit should be created
            trans: Transaction = transaction_proxy.db._active_transaction
            # check before exists
            if before:
                # check before exists
                before_commit = branch.commit_exists(before)
                if not before_commit:
                    raise ValueError(f"Commit {before} not found")

            # build merkle tree
            root_node = FSDirectoryNode(root)
            console = (
                RichConsoleAdapter(root=root, max_workers=settings.get("max_workers"))
                if self._gui_enabled
                else DEFAULT_ADAPTER
            )
            with (
                console,
                NeoMerkleTreeBuilder(
                    self._object_driver_ts, root_node, trans, console=console, hashes=known
                ) as builder,
            ):
                root_tree = builder.run()
            absent = [sha1 for sha1 in set(known.values()) if not self.has_object(sha1)]
            # the bytes of a file that another commit only knew by its hash
            trans.run(
                f"""
                MATCH (:Tree {{hash: $tree}})-[:HAS_CHILD_TREE|HAS_CHILD_BLOB*]->(b:Blob)
                WHERE b.{ABSENT} IS NOT NULL AND NOT b.hash IN $absent
                REMOVE b.{ABSENT}
                """,
                tree=root_tree.hash,
                absent=absent,
            )
            trans.run(f"UNWIND $absent AS hash MATCH (b:Blob {{hash: hash}}) SET b.{ABSENT} = 1", absent=absent)
            # what cannot be read is skipped: if the source is gone, that is everything after some point
            os.listdir(root)

            # create new commit
            new_commit = NeoCommit.from_name(name, root_tree, description=desc, date=date)
            # where should it be inserted ?
            if before:
                # save before's previous
                before_prev = before_commit.previous.single()
                if before_prev:
                    # connect new commit to before's previous
                    new_commit.previous.connect(before_prev)
                # connect before's previous to new commit
                before_commit.previous.replace(new_commit)
            else:
                # save current branch head
                branch_head = branch.tracks.single()
                # insert at the beginning
                branch.tracks.replace(new_commit)
                if branch_head:
                    # connect new commit to branch head
                    new_commit.previous.connect(branch_head)

            return new_commit.hash

    def create_branch(self, branch_name: str, commit_sha1: str):
        with db.write_transaction:
            try:
                branch = NeoBranch.nodes.get(name=branch_name)
            except NeoBranch.DoesNotExist:
                branch = NeoBranch(name=branch_name)
                commit = NeoCommit.nodes.get(hash=commit_sha1)
                branch.save()
                branch.tracks.replace(commit)
            else:
                raise ValueError(f"Branch {branch_name} already exists")

    def log(self, branch_name: Optional[str] = None) -> List[NeoCommit]:
        """Return a branch's commits, newest-first.

        Resolves ``branch_name`` (defaults to ``settings.branch``) and walks its
        HAS_PREVIOUS chain via ``Branch.iter_commits``. Raises ValueError if the
        branch does not exist in the database.
        """
        branch_name = branch_name or settings.branch
        try:
            branch = NeoBranch.nodes.get(name=branch_name)
        except NeoBranch.DoesNotExist:
            raise ValueError(f"No branch {branch_name!r} in the database") from None
        return list(branch.iter_commits())

    def diff(self, ref1: str, ref2: str, recursive: bool = True) -> Iterator[FSDiffObject]:
        """Diff two commits given by their SHA-1 hash.

        ref1 is the old/base commit, ref2 the new commit. Yields one
        FSDiffObject per changed path. Raises ValueError if a ref does not
        resolve to a commit that owns a filesystem. Because this is a
        generator, that ValueError is raised on first iteration, not on call.
        """
        with self._graph_driver.session() as session:
            old_tree = self._resolve_tree_hash(ref1)
            new_tree = self._resolve_tree_hash(ref2)
            yield from diff_trees(session, old_tree, new_tree, recursive=recursive)

    def _resolve_tree_hash(self, ref: str) -> str:
        try:
            commit = NeoCommit.nodes.get(hash=ref)
        except NeoCommit.DoesNotExist:
            raise ValueError(f"No commit with hash {ref!r}") from None
        tree = commit.filesystem.single()
        if tree is None:
            raise ValueError(f"Commit {ref!r} owns no filesystem tree")
        return tree.hash

    def extract(
        self,
        commit_hash: str,
        extractors: Sequence[AnyExtractor],
        force: bool = False,
        retry_unavailable: bool = False,
    ) -> Dict[str, Report]:
        """Run extractors on the files of a commit. See neogit.resource.extract_tree"""
        tree_hash = self._resolve_tree_hash(commit_hash)
        return extract_tree(
            self._graph_driver, self.download_object_as_stream, tree_hash, extractors, force, retry_unavailable
        )

    def is_attached(self, commit_hash: str, manifest: Manifest) -> bool:
        """Does the root Tree of a commit have this version of a resource? See attach"""
        tree_hash = self._resolve_tree_hash(commit_hash)
        return recorded_version(self._graph_driver, manifest, "Tree", tree_hash) == manifest.version

    def attach(self, commit_hash: str, manifest: Manifest, items: Iterable[Item]):
        """Store a resource that describes the whole filesystem of a commit, on its root Tree

        The items are not read if that Tree already has this version of the manifest.
        """
        # shortcut: two commits with the same files share their Tree, so facts that are not in its hash (file modes) are
        # the ones of the first commit. Attach to the Commit if that difference ever matters
        register(self._graph_driver, manifest)
        if not self.is_attached(commit_hash, manifest):
            persist(self._graph_driver, manifest, "Tree", self._resolve_tree_hash(commit_hash), items)

    def fsck(self, kind: Optional[str] = None, limit: Optional[int] = None) -> Iterator[Checked]:
        """Recompute the hash of the containers from the graph. See neogit.resource.fsck"""
        # the stored manifests have no hashers: the ones of the installed packages replace them
        known = [*stored_manifests(self._graph_driver), FILESYSTEM, *installed_manifests()]
        return fsck(self._graph_driver, {m.name: m for m in known}.values(), kind, limit)

    def has_object(self, obj_sha1: str) -> bool:
        """Are the bytes of this file in the object storage?"""
        try:
            self.get_object_size(obj_sha1)
        except ObjectDoesNotExistError:
            return False
        return True

    def get_object_size(self, obj_sha1: str) -> int:
        container_name = settings.object.container_name
        container = self._object_driver.get_container(container_name)
        obj = self._object_driver.get_object(container, obj_sha1)
        return obj.size

    def download_object_as_stream(self, obj_sha1: str, chunk_size: Optional[int] = None) -> Iterator[bytes]:
        container_name = settings.object.container_name
        container = self._object_driver.get_container(container_name)
        obj = self._object_driver.get_object(container, obj_sha1)
        yield from self._object_driver.download_object_as_stream(obj, chunk_size)

    def filesystem_search(
        self, os_sha1_list: Optional[List[str]], search_expr: str, search_type: FSSearchType
    ) -> Iterator[FSSearchResult]:
        with self._graph_driver.session() as session:
            if search_type == FSSearchType.Filename:
                yield from search_by_filename(session, os_sha1_list, search_expr)
            elif search_type == FSSearchType.Path:
                yield from search_by_path(session, os_sha1_list, search_expr)
            elif search_type == FSSearchType.SHA1:
                yield from search_by_sha1(session, os_sha1_list, search_expr)

# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Runs extractors on the files of a commit"""

import logging
from contextlib import contextmanager
from functools import partial
from itertools import groupby
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from attrs import define, field, frozen
from neo4j import Driver
from neo4j.exceptions import DriverError, Neo4jError

from neogit.object_storage import ObjectDoesNotExistError

from .filesystem import ABSENT, BLOB, TREE, iter_blobs
from .model import AnyExtractor, Item, Manifest, TreeExtractor, Unavailable
from .store import persist, record_complete, record_unavailable, recorded_version, register

logger = logging.getLogger(__name__)

Download = Callable[[str], Iterator[bytes]]


@frozen
class BlobSource:
    """A Source stored in the object storage"""

    hash: str
    path: PurePosixPath
    download: Download
    # committed by its hash
    absent: bool = False

    @contextmanager
    def local_path(self) -> Iterator[Path]:
        with NamedTemporaryFile(prefix="neogit-") as tmp_file:
            try:
                for chunk in self.download(self.hash):
                    tmp_file.write(chunk)
            except ObjectDoesNotExistError as e:
                if not self.absent:
                    raise
                raise Unavailable("only its hash is known") from e
            tmp_file.flush()
            yield Path(tmp_file.name)


@define
class Report:
    """What an extractor did with the blobs it selects, or with the tree, if it reads several files together"""

    extracted: int = 0
    # already recorded, by this commit or another one
    skipped: int = 0
    unavailable: int = 0
    # not recorded: the next run tries again
    failed: Dict[PurePosixPath, Exception] = field(factory=dict)
    # files without a MIME type, for an extractor that selects by it: nothing tells whether it wants them
    untyped: int = 0

    @property
    def complete(self) -> bool:
        """Nothing is left to extract from the tree"""
        return not self.failed and not self.untyped


# hash, run record and absence of the selected blobs, by path
Selected = Dict[PurePosixPath, Tuple[str, Optional[int], bool]]


def _by_mime_type(extractor: AnyExtractor) -> bool:
    return bool(extractor.select.mime_types)


def _check(extractor: AnyExtractor):
    name = extractor.manifest.name
    source = TREE if isinstance(extractor, TreeExtractor) else BLOB
    if any(e.from_kind != source for e in extractor.manifest.entry_points):
        raise ValueError(f"{name}: only a {source} can be extracted by this kind of extractor")
    if isinstance(extractor, TreeExtractor) and _by_mime_type(extractor):
        # shortcut: its record would also have to wait until every file has a type, do it when an extractor needs it
        raise ValueError(f"{name}: what is about a whole tree is selected by path only")


def _select(driver: Driver, tree_hash: str, extractors: Sequence[AnyExtractor]) -> Tuple[List[Selected], int]:
    """For each extractor, the blobs it selects. Then the number of files whose MIME type is needed, and not known

    Either all the extractors select by MIME type, or none.
    """
    selected: List[Selected] = [{} for _ in extractors]
    props = [*(e.manifest.run_record for e in extractors), ABSENT]
    with_mime_types = _by_mime_type(extractors[0])
    untyped = 0
    with driver.session() as session:
        for names, blob_hash, mime_types, (*records, mark) in iter_blobs(session, tree_hash, props, with_mime_types):
            path = PurePosixPath("/", *names)
            absent = mark is not None
            # nothing will ever tell the type of an absent file
            untyped += with_mime_types and not mime_types and not absent
            for extractor, record, blobs in zip(extractors, records, selected):
                if extractor.select.matches(path, mime_types):
                    blobs[path] = (blob_hash, record, absent)
    return selected, untyped


def extract_tree(
    driver: Driver,
    download: Download,
    tree_hash: str,
    extractors: Sequence[AnyExtractor],
    force: bool = False,
    retry_unavailable: bool = False,
) -> Dict[str, Report]:
    """Run each extractor on the blobs of a tree that it selects and that have no run record of its version

    A TreeExtractor gets all of them at once, when the tree itself has no run record of its version.

    Extractors that share a manifest share their run records: they must not select the same blobs.
    The ones that select by MIME type run last: another one finds these types.
    A blob that fails does not stop the others. A database error does.
    When nothing is left to extract, the tree gets a run record too: what a commit has can then be counted.

    Args:
        force: extract again what is recorded
        retry_unavailable: extract again what is recorded as unavailable

    Returns:
        The reports, by manifest name
    """
    for extractor in extractors:
        _check(extractor)
        register(driver, extractor.manifest)
    reports = {e.manifest.name: Report() for e in extractors}

    def is_done(manifest: Manifest, record: Optional[int]) -> bool:
        return not force and (record == manifest.version or (record == -manifest.version and not retry_unavailable))

    def run(manifest: Manifest, kind: str, node_hash: str, path: PurePosixPath, extract: Callable[[], Iterable[Item]]):
        report = reports[manifest.name]
        logger.info("%s: extracting %s", manifest.name, path)
        try:
            persist(driver, manifest, kind, node_hash, extract())
            report.extracted += 1
        except Unavailable as e:
            logger.warning("%s: %s is unavailable: %s", manifest.name, path, e)
            record_unavailable(driver, manifest, kind, node_hash)
            report.unavailable += 1
        except (DriverError, Neo4jError):
            raise
        except Exception as e:
            logger.exception("%s: failed to extract %s", manifest.name, path)
            report.failed[path] = e

    pending = []
    for extractor in extractors:
        manifest = extractor.manifest
        # before the walk, which takes most of the time of a TreeExtractor
        if isinstance(extractor, TreeExtractor) and is_done(
            manifest, recorded_version(driver, manifest, TREE, tree_hash)
        ):
            reports[manifest.name].skipped += 1
        else:
            pending.append(extractor)

    for _, members in groupby(sorted(pending, key=_by_mime_type), key=_by_mime_type):
        group = list(members)
        selected, untyped = _select(driver, tree_hash, group)
        for extractor, blobs in zip(group, selected):
            manifest = extractor.manifest
            reports[manifest.name].untyped += untyped
            # the order of the walk is not stable, what an extractor gets must be
            sources = [
                BlobSource(blob_hash, path, download, absent) for path, (blob_hash, _, absent) in sorted(blobs.items())
            ]
            if isinstance(extractor, TreeExtractor):
                run(manifest, TREE, tree_hash, PurePosixPath("/"), partial(extractor.extract_tree, sources))
                continue
            seen: Set[str] = set()
            for source in sources:
                if source.hash in seen:
                    continue
                seen.add(source.hash)
                if is_done(manifest, blobs[source.path][1]):
                    reports[manifest.name].skipped += 1
                else:
                    run(manifest, BLOB, source.hash, source.path, partial(extractor.extract, source))
    # after the loop: several extractors can share a manifest. A TreeExtractor already has the record of its tree
    for manifest in {e.manifest.name: e.manifest for e in extractors if not isinstance(e, TreeExtractor)}.values():
        if reports[manifest.name].complete:
            record_complete(driver, manifest, TREE, tree_hash)
    return reports

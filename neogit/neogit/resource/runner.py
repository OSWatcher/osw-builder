# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Runs extractors on the files of a commit"""

import logging
from contextlib import contextmanager
from itertools import groupby
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from attrs import define, field, frozen
from neo4j import Driver
from neo4j.exceptions import DriverError, Neo4jError

from .filesystem import BLOB, TREE, iter_blobs
from .model import Extractor, Unavailable
from .store import persist, record_complete, record_unavailable, register

logger = logging.getLogger(__name__)

Download = Callable[[str], Iterator[bytes]]


@frozen
class BlobSource:
    """A Source stored in the object storage"""

    hash: str
    path: PurePosixPath
    download: Download

    @contextmanager
    def local_path(self) -> Iterator[Path]:
        with NamedTemporaryFile(prefix="neogit-") as tmp_file:
            for chunk in self.download(self.hash):
                tmp_file.write(chunk)
            tmp_file.flush()
            yield Path(tmp_file.name)


@define
class Report:
    """What an extractor did with the blobs it selects"""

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


def _by_mime_type(extractor: Extractor) -> bool:
    return bool(extractor.select.mime_types)


def _select(
    driver: Driver, tree_hash: str, extractors: Sequence[Extractor]
) -> Tuple[List[Dict[str, Tuple[PurePosixPath, Optional[int]]]], int]:
    """For each extractor, the path and the run record of the blobs it selects, by blob hash

    Then the number of files whose MIME type is needed, and not known.

    Either all the extractors select by MIME type, or none.
    """
    selected: List[Dict[str, Tuple[PurePosixPath, Optional[int]]]] = [{} for _ in extractors]
    props = [e.manifest.run_record for e in extractors]
    with_mime_types = _by_mime_type(extractors[0])
    untyped = 0
    with driver.session() as session:
        for names, blob_hash, mime_types, records in iter_blobs(session, tree_hash, props, with_mime_types):
            path = PurePosixPath("/", *names)
            untyped += with_mime_types and not mime_types
            for extractor, record, blobs in zip(extractors, records, selected):
                if extractor.select.matches(path, mime_types):
                    # the order of the walk is not stable, the path given to the extractor must be
                    if blob_hash not in blobs or path < blobs[blob_hash][0]:
                        blobs[blob_hash] = (path, record)
    return selected, untyped


def extract_tree(
    driver: Driver,
    download: Download,
    tree_hash: str,
    extractors: Sequence[Extractor],
    force: bool = False,
    retry_unavailable: bool = False,
) -> Dict[str, Report]:
    """Run each extractor on the blobs of a tree that it selects and that have no run record of its version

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
        if any(e.from_kind != BLOB for e in extractor.manifest.entry_points):
            raise ValueError(f"{extractor.manifest.name}: only a {BLOB} can be extracted")
        register(driver, extractor.manifest)

    def selections():
        for _, group in groupby(sorted(extractors, key=_by_mime_type), key=_by_mime_type):
            group = list(group)
            selected, untyped = _select(driver, tree_hash, group)
            yield from ((extractor, blobs, untyped) for extractor, blobs in zip(group, selected))

    reports: Dict[str, Report] = {}
    for extractor, blobs, untyped in selections():
        manifest = extractor.manifest
        report = reports.setdefault(manifest.name, Report())
        report.untyped += untyped
        done = () if force else (manifest.version,) if retry_unavailable else (manifest.version, -manifest.version)
        for blob_hash, (path, record) in sorted(blobs.items(), key=lambda blob: blob[1][0]):
            if record in done:
                report.skipped += 1
                continue
            logger.info("%s: extracting %s", manifest.name, path)
            try:
                items = extractor.extract(BlobSource(blob_hash, path, download))
                persist(driver, manifest, BLOB, blob_hash, items)
                report.extracted += 1
            except Unavailable as e:
                logger.warning("%s: %s is unavailable: %s", manifest.name, path, e)
                record_unavailable(driver, manifest, BLOB, blob_hash)
                report.unavailable += 1
            except (DriverError, Neo4jError):
                raise
            except Exception as e:
                logger.exception("%s: failed to extract %s", manifest.name, path)
                report.failed[path] = e
    # after the loop: several extractors can share a manifest
    for manifest in {e.manifest.name: e.manifest for e in extractors}.values():
        if reports[manifest.name].complete:
            record_complete(driver, manifest, TREE, tree_hash)
    return reports

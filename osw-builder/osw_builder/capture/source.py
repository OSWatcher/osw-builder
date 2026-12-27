"""Capture sources. Each one is a context manager yielding a read-only directory: the root of a system."""

import hashlib
import logging
import shutil
import tarfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import ContextManager, Iterator
from urllib.parse import urlparse
from urllib.request import urlopen

from appdirs import user_cache_dir

from ..settings import ImageSource, get_local_source
from .guest_filesystem import LibguestFSMnt

Source = ContextManager[Path]

CACHE_DIR = Path(user_cache_dir("osw-builder"))


@contextmanager
def disk(path: Path) -> Iterator[Path]:
    """The filesystems of a disk: the one of a VM, or a disk image in any format QEMU reads"""
    with LibguestFSMnt(path, local=True, readonly=True) as mnt:
        yield Path(mnt)


@contextmanager
def rootfs(path: Path) -> Iterator[Path]:
    """A root filesystem: a directory is read in place, a tarball is extracted to a temporary one"""
    if path.is_dir():
        yield path
        return
    with TemporaryDirectory() as root:
        with tarfile.open(path) as tar:
            tar.extractall(root, filter=_extraction_filter)
        yield Path(root)


def _extraction_filter(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo:
    """Make a member extractable and readable without root. Neither change reaches the commit."""
    member = tarfile.tar_filter(member, dest)  # refuses to write outside dest
    member = member.replace(mode=member.mode | 0o700, deep=False)
    if member.isdev():
        # neogit reads device nodes and FIFOs as empty files
        member.type = tarfile.REGTYPE
    return member


def open_image(image: ImageSource) -> Source:
    """Download the image if it is a URL, and return the source that opens it"""
    path = fetch(image)
    return disk(path) if image.kind == "disk" else rootfs(path)


def fetch(image: ImageSource) -> Path:
    """Return the local path of an image. A download is verified, then kept in CACHE_DIR"""
    local = get_local_source(image.source)
    if local:
        if image.checksum:
            _verify(local, image.checksum)
        return local.resolve(strict=True)

    assert image.checksum  # see ImageSource
    digest = image.checksum.partition(":")[2]
    cached = CACHE_DIR / f"{digest[:16]}-{PurePosixPath(urlparse(image.source).path).name}"
    if cached.exists():
        logging.info("Using cached %s", cached)
        return cached
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    logging.info("Downloading %s to %s", image.source, cached)
    with TemporaryDirectory(dir=CACHE_DIR) as tmp:
        partial = Path(tmp) / cached.name
        with urlopen(image.source, timeout=60) as response, open(partial, "wb") as out:
            shutil.copyfileobj(response, out)
        _verify(partial, image.checksum)
        partial.rename(cached)
    return cached


def _verify(path: Path, checksum: str) -> None:
    algorithm, _, expected = checksum.partition(":")
    with open(path, "rb") as f:
        actual = hashlib.file_digest(f, algorithm).hexdigest()
    if actual != expected:
        raise RuntimeError(f"Checksum mismatch for {path.name}: expected {checksum}, got {algorithm}:{actual}")

"""Capture sources. Each one is a context manager yielding the root of a system, read-only, and its privileged files."""

import hashlib
import io
import logging
import shutil
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import BinaryIO, ContextManager, Dict, Iterable, Iterator, List, Mapping, Union
from urllib.parse import urlparse
from urllib.request import urlopen

from appdirs import user_cache_dir
from attrs import field, frozen
from neogit.resource import Item

from ..settings import ImageSource, get_local_source
from . import privileged
from .guest_filesystem import LibguestFSMnt


@frozen
class System:
    root: Path
    # may be a generator, that reads the root: consume it while the source is open
    privileged: Iterable[Item]
    # SHA-1 of the files that are empty in root because their bytes are not known, by path below it
    hashes: Mapping[str, str] = field(factory=dict)


Source = ContextManager[System]

CACHE_DIR = Path(user_cache_dir("osw-builder"))


@contextmanager
def disk(path: Path) -> Iterator[System]:
    """The filesystems of a disk: the one of a VM, or a disk image in any format QEMU reads"""
    with LibguestFSMnt(path, local=True, readonly=True) as mnt:
        yield System(Path(mnt), privileged.from_directory(Path(mnt)))


@contextmanager
def rootfs(path: Path) -> Iterator[System]:
    """A root filesystem: a directory is read in place, a tarball is extracted to a temporary one"""
    if path.is_dir():
        yield System(path, privileged.from_directory(path))
        return
    with TemporaryDirectory() as root:
        yield System(Path(root), _extract(path, Path(root)))


@contextmanager
def deb(path: Path) -> Iterator[System]:
    """A Debian binary package: the files it installs, and its control files in /DEBIAN like dpkg-deb --raw-extract"""
    members = _read_ar(path)
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        items = _extract(_find_tar(members, "data.tar"), root)
        control = root / "DEBIAN"
        control.mkdir()
        _extract(_find_tar(members, "control.tar"), control)
        yield System(root, items)


def _read_ar(path: Path) -> Dict[str, bytes]:
    """The files of an ar archive, in memory"""
    members = {}
    with open(path, "rb") as f:
        if f.read(8) != b"!<arch>\n":
            raise ValueError(f"{path} is not an ar archive")
        while header := f.read(60):
            if len(header) != 60 or not header.endswith(b"`\n"):
                raise ValueError(f"{path} is corrupt")
            size = int(header[48:58])
            # GNU ar ends the names with a slash
            members[header[:16].decode().rstrip().rstrip("/")] = f.read(size)
            f.seek(size % 2, io.SEEK_CUR)
    return members


def _find_tar(members: Dict[str, bytes], name: str) -> BinaryIO:
    member, content = next((member, content) for member, content in members.items() if member.startswith(name))
    if member.endswith(".zst"):
        # Ubuntu since 21.10. tarfile reads them since Python 3.14
        content = subprocess.run(["zstd", "-dc"], input=content, stdout=subprocess.PIPE, check=True).stdout
    return io.BytesIO(content)


def _extract(archive: Union[Path, BinaryIO], dest: Path) -> List[Item]:
    """Extract a tarball without root, and return the privileged files that its headers describe"""
    with tarfile.open(archive) if isinstance(archive, Path) else tarfile.open(fileobj=archive) as tar:
        tar.extractall(dest, filter=_extraction_filter)
        return privileged.from_tar(tar.getmembers())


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
    return {"disk": disk, "rootfs": rootfs, "deb": deb}[image.kind](fetch(image))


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
    with TemporaryDirectory(dir=CACHE_DIR) as tmp:
        partial = Path(tmp) / cached.name
        download(image.source, image.checksum, partial)
        partial.rename(cached)
    return cached


def download(url: str, checksum: str, dest: Path) -> None:
    logging.info("Downloading %s to %s", url, dest)
    with urlopen(url, timeout=60) as response, open(dest, "wb") as out:
        shutil.copyfileobj(response, out)
    _verify(dest, checksum)


def _verify(path: Path, checksum: str) -> None:
    algorithm, _, expected = checksum.partition(":")
    with open(path, "rb") as f:
        actual = hashlib.file_digest(f, algorithm).hexdigest()
    if actual != expected:
        raise RuntimeError(f"Checksum mismatch for {path.name}: expected {checksum}, got {algorithm}:{actual}")

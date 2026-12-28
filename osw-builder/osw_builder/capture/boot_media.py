"""The EFI files of installation media: what a computer runs first, without the rest of the medium"""

import logging
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any, Iterator, List, NamedTuple, Optional

import yaml

from .capture import capture_neogit, missing
from .remote import RemoteFile, download_directory, extract_iso
from .source import System

CATALOGUE = Path(__file__).parent.parent / "boot_media.yaml"


class Medium(NamedTuple):
    name: str
    released: datetime
    # an ISO, or the directory EFI of an installation tree
    url: str


def read_catalogue(document: Any) -> Iterator[tuple[str, List[Medium]]]:
    """The media of each branch, in the order of the file"""
    for branch, entry in document.items():
        media = []
        for source in entry["sources"]:
            for version, released in source["releases"].items():
                if not isinstance(released, date):
                    raise ValueError(f"{branch} {version}: {released!r} is not a date")
                midnight = datetime(released.year, released.month, released.day, tzinfo=timezone.utc)
                media.append(Medium(f"{entry['name']}-{version}", midnight, source["url"].format(version)))
        yield branch, media


def _is_efi(path: PurePosixPath) -> bool:
    return path.parts[0].lower() == "efi"


@contextmanager
def efi_files(url: str) -> Iterator[System]:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        if url.endswith(".iso"):
            extract_iso(RemoteFile(url).read, root, _is_efi)
        else:
            download_directory(url, root / "EFI")
        if not any(path.is_file() for path in root.rglob("*")):
            raise RuntimeError(f"{url} has no EFI files")
        yield System(root, ())


def capture_media(only: Optional[str] = None):
    """Commit the EFI files of each medium of the catalogue, or of the ones of a branch

    A run only captures what the branches do not have. A medium that cannot be had does not stop the others.
    """
    failed = []
    catalogue = dict(read_catalogue(yaml.safe_load(CATALOGUE.read_text())))
    for branch, media in catalogue.items() if only is None else [(only, catalogue[only])]:
        by_name = {medium.name: medium for medium in media}
        for name, before in missing(branch, list(by_name)):
            _, released, url = by_name[name]
            try:
                capture_neogit(
                    efi_files(url),
                    name,
                    branch_name=branch,
                    unique=True,
                    desc=f"EFI files of {url}",
                    before=before,
                    date=released,
                )
            except (OSError, RuntimeError, ValueError):
                logging.exception("%s was not captured", name)
                failed.append(name)
    if failed:
        raise RuntimeError(f"Not captured: {', '.join(failed)}")

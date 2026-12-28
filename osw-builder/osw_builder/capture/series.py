"""History of a cloud image: the system as it was in each quarter, from the dated builds that a distribution keeps"""

import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml
from neo4j.exceptions import DriverError, Neo4jError

from ..settings import settings
from .capture import capture_neogit, missing
from .remote import get, links
from .source import CACHE_DIR, disk, download

CATALOGUE = Path(__file__).parent.parent / "image_series.yaml"
# 20220420, 20140416.1 or 20230612-1409, in release-20220420/ or 20230612-1409/
_BUILD = re.compile(r"(?:release-)?(\d{8}(?:[.-]\d+)?)")


def _key(build: str) -> List[int]:
    return [int(number) for number in re.findall(r"\d+", build)]


def choose(builds: Iterable[str], first: Optional[str] = None, monthly: Optional[int] = None) -> List[str]:
    """The first build of each quarter, or of each month from a year on"""
    chosen: Dict[Tuple[int, str, int], str] = {}
    for build in sorted(builds, key=_key):
        if first and _key(build) < _key(first):
            continue
        year, month = int(build[:4]), int(build[4:6])
        period = ("month", month) if monthly and year >= monthly else ("quarter", (month - 1) // 3)
        chosen.setdefault((year, *period), build)
    return list(chosen.values())


def list_builds(series: Dict[str, Any]) -> Dict[str, str]:
    """The URL of the image of each chosen build"""
    directories = {
        match[1]: url for url in links(series["listing"]) if (match := _BUILD.fullmatch(PurePosixPath(url).name))
    }
    chosen = choose(directories, series.get("first"), series.get("monthly"))
    return {build: directories[build] + series["file"].format(build) for build in chosen}


def _checksum(url: str, checksums: str) -> str:
    """The checksum of a file, from the list next to it. SHA256SUMS gives a SHA-256"""
    directory, _, file = url.rpartition("/")
    for line in get(f"{directory}/{checksums}").text.splitlines():
        digest, _, name = line.partition(" ")
        if name.lstrip(" *") == file:
            return f"{checksums.removesuffix('SUMS').lower()}:{digest}"
    raise ValueError(f"No checksum for {url}")


def capture_series(only: Optional[str] = None, min_free: int = 0):
    """Commit the chosen builds of each image of the catalogue, or of one, on the branch cloud-builds/<image>

    A run only captures what the branches do not have. A build that fails does not stop the others, a database error or
    a full disk does. The images are not kept.

    Args:
        min_free: stop before a build when the disk of the downloads has less free space, in GB
    """
    failed = []
    catalogue = yaml.safe_load(CATALOGUE.read_text())
    descriptions = {entry["name"]: entry["description"] for entry in settings["images"]}
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for image in catalogue if only is None else [only]:
        series = catalogue[image]
        branch = f"cloud-builds/{image}"
        builds = {f"{image}-{build}": (build, url) for build, url in list_builds(series).items()}
        for name, before in missing(branch, list(builds)):
            free = shutil.disk_usage(CACHE_DIR).free // 10**9
            if free < min_free:
                raise SystemExit(f"Stopped before {name}: {free} GB free, less than {min_free}. Run it again to resume")
            build, url = builds[name]
            try:
                with TemporaryDirectory(dir=CACHE_DIR) as tmp:
                    path = Path(tmp, PurePosixPath(url).name)
                    download(url, _checksum(url, series["checksums"]), path)
                    capture_neogit(
                        disk(path),
                        name,
                        branch_name=branch,
                        unique=True,
                        desc=f"{descriptions[image]}, {url}",
                        before=before,
                        date=datetime.strptime(build[:8], "%Y%m%d").replace(tzinfo=timezone.utc),
                    )
            except (DriverError, Neo4jError):
                raise
            except Exception as e:
                # closing the image can fail after a signal, and hide it
                error: Optional[BaseException] = e
                while error := error and error.__context__:
                    if not isinstance(error, Exception):
                        raise error
                logging.exception("%s was not captured", name)
                failed.append(name)
    if failed:
        raise RuntimeError(f"Not captured: {', '.join(failed)}")

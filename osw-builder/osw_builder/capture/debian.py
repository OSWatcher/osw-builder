"""History of a Debian binary package, from https://snapshot.debian.org: every version Debian ever published."""

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, List, Optional, Tuple
from urllib.parse import quote
from urllib.request import urlopen

from ..settings import ImageSource
from .capture import capture_neogit, get_neogit
from .source import CACHE_DIR, open_image

SNAPSHOT = "https://snapshot.debian.org"
DEFAULT_ARCH = "amd64"
# seconds after each request: the service is shared, and has no use for our speed
PAUSE = 1


def version_key(version: str) -> Tuple[int, Any, Any]:
    """Sort key that orders versions like dpkg --compare-versions"""
    epoch, _, rest = version.rpartition(":")
    upstream, _, revision = rest.rpartition("-") if "-" in rest else (rest, "", "")

    def key(part: str) -> List[Tuple[List[int], int]]:
        # "~" sorts before the end of the string, which sorts before letters, then the other characters
        return [
            ([-1 if c == "~" else ord(c) if c.isalpha() else ord(c) + 256 for c in text] + [0], int(number or 0))
            for text, number in re.findall(r"(\D*)(\d*)", part)
        ]

    return int(epoch or 0), key(upstream), key(revision)


def list_versions(listing: Any) -> List[str]:
    """The versions in the answer of /mr/binary/<package>/, oldest first"""
    return sorted({entry["binary_version"] for entry in listing["result"]}, key=version_key)


def first_file(binfiles: Any, arch: str) -> Optional[Tuple[datetime, str]]:
    """When the first file of an architecture was seen, and its SHA-1, in the answer of .../binfiles?fileinfo=1"""
    seen = [
        (entry["first_seen"], file["hash"])
        for file in binfiles["result"]
        if file["architecture"] == arch
        for entry in binfiles["fileinfo"][file["hash"]]
    ]
    if not seen:
        return None
    first_seen, sha1 = min(seen)
    return datetime.strptime(first_seen, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc), sha1


def _get(path: str) -> Any:
    with urlopen(f"{SNAPSHOT}{path}", timeout=60) as response:
        answer = json.load(response)
    time.sleep(PAUSE)
    return answer


def _find_file(package: str, version: str, arch: str) -> Optional[Tuple[datetime, str]]:
    cached = CACHE_DIR / "snapshot.debian.org" / f"{package}_{quote(version, safe='')}.json"
    if cached.exists():
        found = first_file(json.loads(cached.read_text()), arch)
        # what is there never changes, but this architecture could have been built since
        if found:
            return found
    binfiles = _get(f"/mr/binary/{package}/{quote(version, safe='')}/binfiles?fileinfo=1")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_text(json.dumps(binfiles))
    return first_file(binfiles, arch)


def capture_history(
    package: str, arch: Optional[str] = None, branch_name: Optional[str] = None, since: Optional[datetime] = None
):
    """Commit each version of a package, in version order, on the branch debian-pkg/<package>[:<arch>]

    A run only captures the versions that the branch does not have, each one at its place.
    """
    # like dpkg, only name the architecture if it is not the usual one
    branch_name = branch_name or f"debian-pkg/{package}" + (f":{arch}" if arch and arch != DEFAULT_ARCH else "")
    arch = arch or DEFAULT_ARCH
    versions = list_versions(_get(f"/mr/binary/{quote(package, safe='')}/"))
    try:
        captured = {commit.name for commit in get_neogit().log(branch_name)}
    except ValueError:
        captured = set()  # no such branch yet
    for index, version in enumerate(versions):
        if version in captured:
            continue
        found = _find_file(package, version, arch)
        if found is None:
            logging.warning("%s %s was never built for %s: skipped", package, version, arch)
            continue
        first_seen, sha1 = found
        if since and first_seen < since:
            continue
        source = open_image(ImageSource("deb", f"{SNAPSHOT}/file/{sha1}", f"sha1:{sha1}"))
        capture_neogit(
            source,
            version,
            branch_name=branch_name,
            unique=True,
            desc=f"Debian package {package} {version} ({arch})",
            before=next((later for later in versions[index + 1 :] if later in captured), None),
            date=first_seen,
        )
        time.sleep(PAUSE)

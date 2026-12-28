"""History of a binary package: every version that Debian or Ubuntu ever published.

From https://snapshot.debian.org, or from the publishing history of https://launchpad.net.
"""

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote
from urllib.request import urlopen

from ..settings import ImageSource
from .capture import capture_neogit, missing
from .remote import get
from .source import CACHE_DIR, open_image

SNAPSHOT = "https://snapshot.debian.org"
LAUNCHPAD = "https://api.launchpad.net/devel/ubuntu/+archive/primary"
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


def first_publications(entries: Iterable[Any], arch: str) -> Dict[str, Tuple[datetime, str]]:
    """When each version was published for an architecture, and its entry, in the answers of getPublishedBinaries

    A version is first proposed to volunteers: this date only counts if it was never published for everyone.
    """
    first: Dict[str, Tuple[bool, str, str]] = {}
    for entry in entries:
        published = entry["date_published"]
        if published and entry["distro_arch_series_link"].endswith(f"/{arch}"):
            version = entry["binary_package_version"]
            found = (entry["pocket"] == "Proposed", published, entry["self_link"])
            first[version] = min(first.get(version, found), found)
    return {version: (datetime.fromisoformat(date), link) for version, (_, date, link) in first.items()}


def _ubuntu_publications(package: str, arch: str) -> Dict[str, Tuple[datetime, str]]:
    entries: List[Any] = []
    url = f"{LAUNCHPAD}?ws.op=getPublishedBinaries&exact_match=true&ws.size=300&binary_name={quote(package)}"
    while url:
        page = get(url).json()
        entries += page["entries"]
        url = page.get("next_collection_link")
    return first_publications(entries, arch)


def _ubuntu_file(publication: str) -> ImageSource:
    (file,) = get(f"{publication}?ws.op=binaryFileUrls&include_meta=true").json()
    return ImageSource("deb", file["url"], f"sha256:{file['sha256']}")


def capture_history(
    package: str,
    arch: Optional[str] = None,
    branch_name: Optional[str] = None,
    since: Optional[datetime] = None,
    ubuntu: bool = False,
):
    """Commit each version of a package, in version order, on the branch debian-pkg/<package>[:<arch>] or ubuntu-pkg/...

    A run only captures the versions that the branch does not have, each one at its place.
    """
    distribution = "Ubuntu" if ubuntu else "Debian"
    # like dpkg, only name the architecture if it is not the usual one
    suffix = f":{arch}" if arch and arch != DEFAULT_ARCH else ""
    branch_name = branch_name or f"{distribution.lower()}-pkg/{package}{suffix}"
    arch = arch or DEFAULT_ARCH
    if ubuntu:
        publications = _ubuntu_publications(package, arch)
        versions = sorted(publications, key=version_key)
    else:
        versions = list_versions(_get(f"/mr/binary/{quote(package, safe='')}/"))
    for version, before in missing(branch_name, versions):
        found = publications[version] if ubuntu else _find_file(package, version, arch)
        if found is None:
            logging.warning("%s %s was never built for %s: skipped", package, version, arch)
            continue
        first_seen, file = found
        if since and first_seen < since:
            continue
        image = _ubuntu_file(file) if ubuntu else ImageSource("deb", f"{SNAPSHOT}/file/{file}", f"sha1:{file}")
        capture_neogit(
            open_image(image),
            version,
            branch_name=branch_name,
            unique=True,
            desc=f"{distribution} package {package} {version} ({arch})",
            before=before,
            date=first_seen,
        )
        time.sleep(PAUSE)

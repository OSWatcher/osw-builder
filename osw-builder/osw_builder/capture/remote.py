"""Files read from a server without downloading the whole tree or the whole ISO that has them"""

import logging
import re
import struct
import time
from functools import lru_cache
from html import unescape
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterator, Optional, Tuple
from urllib.parse import unquote, urljoin, urlsplit

import requests

SECTOR = 2048
# the directories of an ISO are next to each other: read them together
BLOCK = 128 * 1024
# seconds after each request: the mirrors are shared
PAUSE = 0.5
RETRIES = (10, 60, 300)
# to connect: some addresses of a mirror can be dead, and then to wait for data
TIMEOUT = (5, 60)

_session = requests.Session()
_session.headers["User-Agent"] = "osw-builder"


def get(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    method: str = "GET",
    data: Optional[Dict[str, str]] = None,
    stream: bool = False,
) -> requests.Response:
    """Tries again after an outage, not after a refusal

    Args:
        data: a form to send
        stream: do not read the content. Close the response
    """
    for delay in (*RETRIES, None):
        try:
            response = _session.request(
                "POST" if data else method,
                url,
                headers=headers,
                data=data,
                timeout=TIMEOUT,
                allow_redirects=True,
                stream=stream,
            )
            if delay is None or response.status_code != 429 and response.status_code < 500:
                response.raise_for_status()
                time.sleep(PAUSE)
                return response
            problem = f"status {response.status_code}"
        except (requests.ConnectionError, requests.Timeout) as e:
            if delay is None:
                raise
            problem = str(e)
        logging.warning("%s: %s, trying again in %d s", url, problem, delay)
        time.sleep(delay)
    raise AssertionError


def _is_file_name(name: str) -> bool:
    """Whether it stays in its directory: the names come from the server"""
    return name not in ("", ".", "..") and "/" not in name


def links(url: str) -> Iterator[str]:
    """What a directory listing leads to, one level below it"""
    page = get(url)
    # after the redirections
    url = page.url
    for href in re.findall(r"""<a\s[^>]*href=["']([^"']+)["']""", page.text, re.IGNORECASE):
        target = urljoin(url, unescape(href)).split("?")[0].split("#")[0]
        name = unquote(target[len(url) :]) if target.startswith(url) else ""
        # MirrorCache (openSUSE) lists the mirrors of each file beside it
        if name and _is_file_name(name.removesuffix("/")) and not name.endswith(".mirrorlist"):
            yield target


def download_directory(url: str, dest: Path) -> None:
    """The files below a directory that the server lists"""
    dest.mkdir(parents=True, exist_ok=True)
    for target in dict.fromkeys(links(url)):
        name = unquote(PurePosixPath(urlsplit(target).path).name)
        if target.endswith("/"):
            download_directory(target, dest / name)
        else:
            (dest / name).write_bytes(get(target).content)


class RemoteFile:
    """Reads parts of a file, with range requests"""

    def __init__(self, url: str):
        self.url = url
        self._block = lru_cache(maxsize=None)(lambda index: self._request(index * BLOCK, BLOCK))

    def _request(self, offset: int, size: int) -> bytes:
        response = get(self.url, {"Range": f"bytes={offset}-{offset + size - 1}"})
        if response.status_code != 206:
            raise RuntimeError(f"{self.url}: the server ignores range requests")
        return response.content

    def read(self, offset: int, size: int) -> bytes:
        if size > BLOCK:
            return self._request(offset, size)
        first = offset // BLOCK
        data = b"".join(self._block(index) for index in range(first, (offset + size - 1) // BLOCK + 1))
        return data[offset - first * BLOCK :][:size]


Read = Callable[[int, int], bytes]


def _rock_ridge_name(fields: bytes) -> bytes:
    name, offset = b"", 0
    while offset + 4 <= len(fields) and fields[offset + 2] >= 4:
        size = fields[offset + 2]
        if fields[offset : offset + 2] == b"NM":
            name += fields[offset + 5 : offset + size]
        offset += size
    return name


def _iso_directory(read: Read, start: int, size: int) -> Iterator[Tuple[str, bool, int, int]]:
    """Name, whether it is a directory, first sector and size of the entries of an ISO 9660 directory"""
    data = read(start * SECTOR, size)
    offset = 0
    while offset < len(data):
        length = data[offset]
        if length == 0:
            # an entry does not cross sectors
            offset = (offset // SECTOR + 1) * SECTOR
            continue
        entry = data[offset : offset + length]
        offset += length
        (first,), (entry_size,) = struct.unpack_from("<I", entry, 2), struct.unpack_from("<I", entry, 10)
        name = entry[33 : 33 + entry[32]]
        if name in (b"\0", b"\1"):
            continue
        name = _rock_ridge_name(entry[33 + entry[32] + (entry[32] + 1) % 2 :]) or name.split(b";")[0]
        yield name.decode(errors="replace"), bool(entry[25] & 2), first, entry_size


def extract_iso(read: Read, dest: Path, wanted: Callable[[PurePosixPath], bool]) -> None:
    """The wanted files of an ISO 9660 image. Only the directories that `wanted` accepts are entered"""
    volume = read(16 * SECTOR, SECTOR)
    if volume[:6] != b"\1CD001":
        raise ValueError("This is not an ISO 9660 image")
    root = struct.unpack_from("<I", volume, 156 + 2) + struct.unpack_from("<I", volume, 156 + 10)
    pending = [(PurePosixPath(), *root)]
    while pending:
        parent, start, size = pending.pop()
        for name, is_directory, first, entry_size in _iso_directory(read, start, size):
            path = parent / name
            if not _is_file_name(name) or not wanted(path):
                continue
            if is_directory:
                pending.append((path, first, entry_size))
            else:
                (dest / path).parent.mkdir(parents=True, exist_ok=True)
                (dest / path).write_bytes(read(first * SECTOR, entry_size))

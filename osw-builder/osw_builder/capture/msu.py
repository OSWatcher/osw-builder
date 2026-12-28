"""Files of a Windows update package (.msu), rebuilt from the patches that it has

An update has the files of its components, by path: <component>/<file>, or as patches from the first version of the line
(<component>/f/<file>), back to it (r), or from nothing (n). They are in:

- a WIM file, for Windows 11 since 2024: a list, and one file with all the patches (.psf) of which only parts are
  downloaded;
- nested cabinets before, downloaded as a whole. The ones of Windows 11 have the same list and file of patches. In the
  older ones, many files are a patch from another file of the cabinet, that their list (_manifest_.cix.xml) names.
"""

import hashlib
import logging
import re
import shutil
import struct
import subprocess
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Callable, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Protocol, Set, Tuple
from xml.etree import ElementTree

from .remote import Read, RemoteFile
from .source import download

# each one is a separate program
TOOLS = {
    "cabextract": "https://www.cabextract.org.uk (package cabextract)",
    "wimlib-imagex": "https://wimlib.net (package wimtools)",
    "msdelta": "https://github.com/jlevere/msdelta (cargo install --git)",
}
CIX = "{urn:ContainerIndex}"
CIX_OF_CABINET = "_manifest_.cix.xml"
CIX_OF_STORE = "express.psf.cix.xml"
WIM = b"MSWIM\0\0\0"
WIM_HEADER = 208
WIM_ENTRY = 50
# cabinets next to the ones of the update: the tools that install it
NOT_THE_UPDATE = ("ssu-", "wsusscan", "desktopdeployment", "onepackage")

# the files of the components by path, in lower case and with slashes, and what reads each one
Members = Dict[str, Callable[[], bytes]]


class Package(NamedTuple):
    """Where the catalogue says that an update is"""

    url: str
    sha1: str
    size: int


class Versions(Protocol):
    """Other versions of the files, that the patches start from"""

    def exact(self, files: Mapping[str, str]) -> Mapping[str, bytes]:
        """The ones that can be had, by SHA-256. files: the name of each one"""
        ...

    def possible(self, name: str) -> Iterable[bytes]:
        """For the patches that do not tell what they start from: the first versions of a file, of any line"""
        ...


def _run(tool: str, *arguments: object) -> str:
    if not shutil.which(tool):
        raise RuntimeError(f"{tool} is not installed: see {TOOLS[tool]}")
    result = subprocess.run([tool, *map(str, arguments)], capture_output=True)
    if result.returncode:
        raise ValueError(f"{tool}: {result.stderr.decode(errors='replace').strip()[-500:]}")
    return result.stdout.decode(errors="replace")


def check_tools():
    """Fail before the first download, not after it"""
    for tool, where in TOOLS.items():
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} is not installed: see {where}")


def apply(patch: bytes, base: bytes) -> bytes:
    """The result of a patch. Raises ValueError if it is a patch of another base"""
    with TemporaryDirectory() as tmp:
        names = [Path(tmp, name) for name in ("base", "patch", "result")]
        names[0].write_bytes(base)
        names[1].write_bytes(patch)
        _run("msdelta", "apply", names[0], names[1], "-o", names[2])
        return names[2].read_bytes()


def starts_from(patch: bytes) -> Optional[str]:
    """SHA-256 of the file that a patch starts from. None if it does not tell: only the format of 2024 (PA31) does"""
    try:
        apply(patch, b"not this one")
    except ValueError as e:
        if found := re.search(r"source hash mismatch \(expected ([0-9a-f]{64})", str(e)):
            return found[1]
    return None


def _is_wanted(path: str, names: Set[str]) -> bool:
    return path.startswith("amd64_") and PurePosixPath(path).name in names


def _index(cix: Path) -> Iterator[Tuple[ElementTree.Element, str]]:
    for file in ElementTree.parse(cix).iter(f"{CIX}File"):
        yield file, file.attrib["name"].replace("\\", "/").lower()


# WIM


def _resource(data: bytes, offset: int) -> Tuple[int, int, int]:
    """Offset, stored size and flags of a part of a WIM file"""
    (size_and_flags, start) = struct.unpack_from("<QQ", data, offset)
    return start, size_and_flags & (1 << 56) - 1, size_and_flags >> 56


def list_wim(read: Read, tmp: Path) -> Dict[str, Tuple[int, int]]:
    """Offset and size of the files of a WIM file that are not compressed, from what describes them only"""
    header = read(0, WIM_HEADER)
    if not header.startswith(WIM):
        raise ValueError("This is not a WIM file")
    table_start, table_size, _ = _resource(header, 48)
    table = read(table_start, table_size)
    parts = [(0, header), (table_start, table)]
    for start, size, flags in [
        _resource(header, 72),
        *(_resource(table, entry) for entry in range(0, len(table) - WIM_ENTRY + 1, WIM_ENTRY)),
    ]:
        # the description of the image, or the directory
        if flags & 2 and size:
            parts.append((start, read(start, size)))
    # with holes instead of the files
    outline = tmp / "outline.wim"
    with open(outline, "wb") as f:
        for start, data in parts:
            f.seek(start)
            f.write(data)
    files = {}
    for entry in _run("wimlib-imagex", "dir", outline, "1", "--detailed").split("Full Path")[1:]:
        fields = dict(re.findall(r"^(Uncompressed size|Compressed size|Offset in WIM) *= (\d+) bytes", entry, re.M))
        path = re.match(r' *= "/(.+)"', entry)
        if path and fields.get("Uncompressed size") == fields.get("Compressed size"):
            files[path[1]] = int(fields["Offset in WIM"]), int(fields["Compressed size"])
    outline.unlink()
    return files


def _pair(names: Iterable[str]) -> Tuple[str, str]:
    """The list and the patches of the update itself: other pairs can come with it"""
    present = set(names)
    pairs = [
        (name, f"{name[:-4]}.psf")
        for name in present
        if re.fullmatch(r"windows[\d.]+-kb\d+-x64\.wim", name, re.I) and f"{name[:-4]}.psf" in present
    ]
    if len(pairs) != 1:
        raise ValueError(f"Not the package of a cumulative update: {sorted(present)}")
    return pairs[0]


def _wim_members(read: Read, names: Set[str], tmp: Path) -> Members:
    files = list_wim(read, tmp)
    list_name, patches = _pair(files)
    inner = tmp / "inner.wim"
    inner.write_bytes(read(*files[list_name]))
    _run("wimlib-imagex", "extract", inner, "1", f"/{CIX_OF_STORE}", f"--dest-dir={tmp}", "--no-acls")
    inner.unlink()
    return _patch_store(tmp / CIX_OF_STORE, read, files[patches][0], names)


def _reader(path: Path) -> Read:
    def read(offset: int, size: int) -> bytes:
        with open(path, "rb") as f:
            f.seek(offset)
            return f.read(size)

    return read


def _patch_store(cix: Path, read: Read, start: int, names: Set[str]) -> Members:
    members: Members = {}
    for file, path in _index(cix):
        source = file.find(f"{CIX}Delta/{CIX}Source")
        if source is not None and _is_wanted(path, names):
            where = start + int(source.attrib["offset"]), int(source.attrib["length"])
            members[path] = lambda where=where: read(*where)  # type: ignore[misc]
    return members


# Cabinets


def _unpack(cabinet: Path, dest: Path, patterns: Iterable[str]) -> List[Path]:
    """The files of a cabinet whose path matches one of the patterns"""
    dest.mkdir()
    _run("cabextract", "-q", "-L", "-d", dest, *(option for p in patterns for option in ("-F", p)), cabinet)
    return [path for path in dest.rglob("*") if path.is_file()]


def _cabinet_members(cabinet: Path, names: Set[str], tmp: Path) -> Members:
    """The members of a cabinet, and of the ones that it has. Each cabinet is deleted once it is read"""
    members: Members = {}
    root = Path(str(cabinet) + ".d")
    lists = [CIX_OF_CABINET, CIX_OF_STORE]
    for path in _unpack(cabinet, root, ["*.cab", "*.psf", *lists, *(f"*/{name}" for name in sorted(names))]):
        name = path.relative_to(root).as_posix()
        if name == CIX_OF_CABINET:
            members.update(_differential(cabinet, path, names))
        elif name == CIX_OF_STORE:
            # the patches are next to the cabinet
            members.update(_patch_store(path, _reader(cabinet.with_suffix(".psf")), 0, names))
        elif _is_wanted(name, names):
            members[name] = path.read_bytes
        # one in a directory is a file of a component
        elif name.endswith(".cab") and "/" not in name and not name.startswith(NOT_THE_UPDATE):
            members.update(_cabinet_members(path, names, tmp))
    cabinet.unlink()
    return members


def _differential(cabinet: Path, cix: Path, names: Set[str]) -> Members:
    """The files of a cabinet that has a list: each one is stored as it is, or as a patch from another one"""
    files = {file.attrib["id"]: (file, path) for file, path in _index(cix)}

    def source(file: ElementTree.Element) -> Mapping[str, str]:
        found = file.find(f"{CIX}Delta/{CIX}Source")
        assert found is not None
        return found.attrib

    def basis(file: ElementTree.Element) -> Optional[str]:
        found = file.find(f"{CIX}Delta/{CIX}Basis")
        return None if found is None else found.attrib["file"]

    wanted = [number for number, (_, path) in files.items() if _is_wanted(path, names)]
    if not wanted:
        return {}
    # and what they are made from, first
    needed: Dict[str, None] = {}
    for number in wanted:
        chain: List[str] = []
        next_one: Optional[str] = number
        while next_one is not None and next_one not in needed:
            if next_one in chain:
                raise ValueError(f"{cabinet.name}: {files[number][1]} is made from itself")
            chain.append(next_one)
            next_one = basis(files[next_one][0])
        needed.update(dict.fromkeys(reversed(chain)))
    stored = Path(str(cabinet) + ".stored")
    _unpack(cabinet, stored, {source(files[number][0])["name"].lower() for number in needed})
    built = Path(str(cabinet) + ".built")
    built.mkdir()
    for number in needed:
        file = files[number][0]
        data = (stored / source(file)["name"].lower()).read_bytes()
        if source(file)["type"] != "RAW":
            base = basis(file)
            data = apply(_without_crc(data), b"" if base is None else (built / base).read_bytes())
        expected = file.find(f"{CIX}Hash")
        if expected is not None and hashlib.sha256(data).hexdigest() != expected.attrib["value"].lower():
            raise ValueError(f"{cabinet.name}: {files[number][1]} was not rebuilt")
        (built / number).write_bytes(data)
    shutil.rmtree(stored)
    return {files[number][1]: (built / number).read_bytes for number in wanted}


# Both


def is_wim(url: str) -> bool:
    return RemoteFile(url).read(0, len(WIM)) == WIM


def download_size(package: Package) -> int:
    """What reading it downloads, without the patches, which are small"""
    if not is_wim(package.url):
        return package.size
    with TemporaryDirectory() as tmp:
        files = list_wim(RemoteFile(package.url).read, Path(tmp))
    return files[_pair(files)[0]][1]


def read_package(package: Package, wanted: Mapping[str, str], versions: Versions, tmp: Path) -> Dict[str, bytes]:
    """The wanted files that the package has

    Args:
        wanted: the name of each file, by SHA-256
        versions: what the patches start from
        tmp: where to work. Nothing is left there

    Returns:
        The content of the files, by SHA-256. It is verified: a file that is not rebuilt exactly is not there
    """
    names = set(wanted.values())
    found: Dict[str, bytes] = {}

    def keep(name: str, content: bytes) -> bool:
        digest = hashlib.sha256(content).hexdigest()
        if wanted.get(digest) == name:
            found[digest] = content
        return digest in found

    # what is not made from nothing: the name, the patch and what it starts from
    patches: List[Tuple[str, bytes, Optional[str]]] = []
    with TemporaryDirectory(dir=tmp) as work:
        if is_wim(package.url):
            members = _wim_members(RemoteFile(package.url).read, names, Path(work))
        else:
            cabinet = Path(work, "update.msu")
            download(package.url, f"sha1:{package.sha1}", cabinet)
            members = _cabinet_members(cabinet, names, Path(work))
        if not members:
            raise ValueError(f"{package.url} has none of the files that it should have: is it in another format?")
        for path, read in members.items():
            name, kind = PurePosixPath(path).name, PurePosixPath(path).parent.name
            if kind == "f":
                patch = _without_crc(read())
                patches.append((name, patch, starts_from(patch)))
            elif kind == "n":
                keep(name, apply(_without_crc(read()), b""))
            elif kind != "r":
                keep(name, read())
    exact = versions.exact({start: name for name, _, start in patches if start})
    for name, patch, start in patches:
        for base in versions.possible(name) if start is None else [exact[start]] if start in exact else []:
            try:
                if keep(name, apply(patch, base)):
                    break
            except ValueError as e:
                # it starts from another version
                logging.debug("%s: %s", name, e)
    return found


def _without_crc(patch: bytes) -> bytes:
    """Windows puts a CRC-32 before each patch"""
    return patch if patch.startswith(b"PA3") else patch[4:]

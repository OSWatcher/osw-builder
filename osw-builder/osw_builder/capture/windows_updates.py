"""Files of the cumulative updates of Windows: the same short list in each update, as Windows has it once installed

The index of Winbindex tells which file each update has, by hash. The bytes come from Microsoft: the symbol server, then
the packages of the Update Catalog.
"""

import gzip
import hashlib
import json
import logging
import re
import shutil
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple
from urllib.parse import quote

import requests
import yaml
from neo4j.exceptions import DriverError, Neo4jError

from .capture import capture_neogit, get_neogit, missing
from .msu import Package, check_tools, download_size, read_package
from .remote import RETRIES, get
from .series import choose
from .source import CACHE_DIR, System

CATALOGUE = Path(__file__).parent.parent / "windows_updates.yaml"
AMD64 = 0x8664
# each one with the lists of the catalogue that it has
SUBSETS = {
    "boot": ("boot",),
    "core": ("boot", "core"),
    "all": ("boot", "core", "all"),
    "secureboot": ("secureboot",),
}
STEPS = ("quarter", "month")
# any: the symbol server, then the packages for what it does not have
SOURCES = ("any", "packages")


class File(NamedTuple):
    path: str
    sha256: str
    # the index does not have it for one file in ten
    sha1: Optional[str]
    size: int
    # below the symbol server. None if it cannot be there: only programs are
    symbol: Optional[str]

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2].lower()


class Update(NamedTuple):
    name: str
    day: date
    title: str
    # the files that it has, by path
    files: Dict[str, File]


class Line(NamedTuple):
    # the files of the first version, by path. The index can have none
    first: Dict[str, File]
    # in the order of their versions
    updates: List[Update]


# The index


def read_paths(catalogue: Mapping[str, Any], subset: str) -> List[str]:
    return [path for name in SUBSETS[subset] for path in catalogue["files"][name]]


def _paths(entry: Mapping[str, Any]) -> Iterator[str]:
    """Where an update or a first version installs a file"""
    roots = {"windows": "Windows", "system32": "Windows/System32", "drivers": "Windows/System32/drivers"}
    for path in entry.get("sourcePaths", ()):
        yield path.replace("\\", "/")
    for assembly in entry.get("assemblies", {}).values():
        if assembly["assemblyIdentity"]["processorArchitecture"] == "amd64":
            for file in assembly["attributes"]:
                root, _, below = file.get("destinationPath", "").partition(")\\")
                if directory := roots.get(root.removeprefix("$(runtime.")):
                    yield f"{directory}/{below}{file['name']}".replace("\\", "/")


def read_line(index: Mapping[str, Mapping[str, Any]], versions: Sequence[str], paths: Sequence[str]) -> Line:
    """The first version of a line and its updates

    Args:
        index: the documents of the index, by file name in lower case
        versions: the names of the line in the index, from its first version
    """
    by_path = {path.lower(): path for path in paths}
    first: Dict[str, File] = {}
    updates: Dict[str, Tuple[Tuple[date, List[int]], str, Dict[str, File]]] = {}
    for name, document in index.items():
        for sha256, entry in document.items():
            info = entry.get("fileInfo") or {}
            if info.get("machineType", AMD64) != AMD64:
                continue
            address = None
            if "timestamp" in info and "virtualSize" in info:
                address = f"{name}/{info['timestamp']:08X}{info['virtualSize']:x}/{name}"
            for version in versions:
                for update, details in entry["windowsVersions"].get(version, {}).items():
                    files = {
                        by_path[path.lower()]: File(
                            by_path[path.lower()], sha256, info.get("sha1"), info.get("size", 0), address
                        )
                        for path in _paths(details)
                        if path.lower() in by_path
                    }
                    if update == "BASE":
                        # the later versions of a line are its first one with updates
                        if version == versions[0]:
                            first.update(files)
                        continue
                    about = details["updateInfo"]
                    build = [int(number) for number in about["releaseVersion"].split(".")[1:]]
                    order = date.fromisoformat(about["releaseDate"]), build
                    _, _, known = updates.setdefault(update, (order, about.get("heading", update), {}))
                    known.update(files)
    ordered = sorted(updates.items(), key=lambda item: item[1][0])
    return Line(first, [Update(name, order[0], title, files) for name, (order, title, files) in ordered])


def states(line: Line, whole: Optional[str] = None) -> Iterator[Tuple[Update, Dict[str, File]]]:
    """Each update with the files of the system that has it: one that the update does not have is in its last version

    The first version comes before every update, whatever the dates say: the index gives it the day when everyone could
    have this Windows, and new computers can have had it, and its updates, for months.

    Args:
        whole: a directory that updates replace as a whole: a file that they do not have was removed
    """
    state = line.first
    for update in line.updates:
        if whole and any(path.startswith(whole) for path in update.files):
            state = {path: file for path, file in state.items() if not path.startswith(whole)}
        state = {**state, **update.files}
        yield update, state


def select(
    line: Line,
    since: date,
    step: str,
    always: Sequence[str],
    extra: Sequence[str] = (),
    whole: Optional[str] = None,
) -> List[Tuple[Update, Dict[str, File]]]:
    """The first update of each period, the ones that change one of the files of `always`, and the ones of `extra`"""
    everything = list(states(line, whole))
    # the last one of a day has the others
    last = {f"{update.day:%Y%m%d}": update.name for update, _ in everything if update.day >= since}
    chosen = {last[day] for day in choose(last, monthly=since.year if step == "month" else None)}.union(extra)
    before = line.first
    for update, state in everything:
        if any(before.get(path) != state.get(path) for path in always):
            chosen.add(update.name)
        before = state
    return [(update, state) for update, state in everything if update.name in chosen and update.day >= since]


# The bytes


class CheckFree(NamedTuple):
    """Stops before a download when the disk has less free space, in GB"""

    minimum: int

    def __call__(self, what: str):
        free = shutil.disk_usage(CACHE_DIR).free // 10**9
        if free < self.minimum:
            raise SystemExit(f"Stopped before {what}: {free} GB free, less than {self.minimum}. Run it again to resume")


@lru_cache(maxsize=None)
def find_package(catalogue: str, name: str) -> Optional[Package]:
    """The package of an update for x86-64. The catalogue drops the ones that a later security update replaces"""
    for delay in (*RETRIES, None):
        page = get(f"{catalogue}Search.aspx?q={quote(name)}").text
        if numbers := dict.fromkeys(re.findall(r"""id=["']([0-9a-f-]{36})_link""", page)):
            break
        # in every language
        if "noResultText" in page:
            return None
        # it sometimes answers with a page that has neither
        if delay is None:
            raise ValueError(f"The catalogue did not answer about {name}")
        time.sleep(delay)
    asked = [{"size": 0, "languages": "", "uidInfo": number, "updateID": number} for number in numbers]
    dialog = get(f"{catalogue}DownloadDialog.aspx", data={"updateIDs": json.dumps(asked)}).text
    found = re.search(rf"https?://[^'\"]+-{name}-x64_([0-9a-f]{{40}})\.msu", dialog, re.I)
    if not found:
        return None
    size = int(get(found[0], method="HEAD").headers["Content-Length"])
    return Package(found[0], found[1].lower(), size)


class Bytes:
    """Gets the files of a line, once each, in a directory where they are named by their SHA-256

    With `dry`, nothing is downloaded: it only asks the servers what they have.
    """

    def __init__(
        self,
        catalogue: Mapping[str, Any],
        lines: Iterable[Line],
        directory: Path,
        source: str,
        bases: Optional[Path],
        check_free: CheckFree,
        dry: bool,
    ):
        self.catalogue = catalogue
        self.directory = directory
        self.source = source
        # the given first versions, by SHA-256
        self.given: Dict[str, Path] = {}
        for path in sorted(bases.rglob("*")) if bases else ():
            if path.is_file():
                self.given[hashlib.sha256(path.read_bytes()).hexdigest()] = path
        self.check_free = check_free
        self.dry = dry
        # the files of every line by SHA-256, the updates that have each one, and the first versions by name
        self.files: Dict[str, File] = {}
        self.holders: Dict[str, Dict[str, date]] = {}
        self.first: Dict[str, List[File]] = {}
        self.line_of: Dict[str, int] = {}
        for number, line in enumerate(lines):
            for file in line.first.values():
                self.files[file.sha256] = file
                self.first.setdefault(file.name, []).append(file)
            for update in line.updates:
                self.line_of[update.name] = number
                for file in update.files.values():
                    self.files[file.sha256] = file
                    self.holders.setdefault(file.sha256, {})[update.name] = update.day
        # where each file was found, by SHA-256, and the size of what was read to find some of them
        self.found: Dict[str, str] = {}
        self.packages: Dict[str, int] = {}
        self.not_on_symbols: Set[str] = set()
        # files and lines: the patches of a line all start from its first version
        self.not_rebuilt: Set[Tuple[str, int]] = set()

    def path(self, file: File) -> Path:
        return self.directory / file.sha256

    def get(self, update: Update, files: Sequence[File]):
        """Look for the files of the system that has this update"""
        self._get(update, files, update.day >= self.catalogue["packages_since"])

    def _get(self, update: Update, files: Sequence[File], in_packages: bool, reading: Sequence[str] = ()):
        wanted = [file for file in files if file.sha256 not in self.found and not self._from_given(file)]
        if self.source != "packages":
            wanted = [file for file in wanted if not self._from_symbols(file)]
        if in_packages:
            self._from_packages(update, wanted, reading)

    def _from_given(self, file: File) -> bool:
        if file.sha256 not in self.given:
            return False
        if not self.dry:
            shutil.copyfile(self.given[file.sha256], self.path(file))
        self.found[file.sha256] = "bases"
        return True

    def _from_symbols(self, file: File) -> bool:
        if file.symbol is None or file.sha256 in self.not_on_symbols:
            return False
        self.check_free(file.path)
        try:
            # some of its machines refuse HEAD: a dry run closes the answer before its content
            response = get(self.catalogue["symbols"] + file.symbol, stream=self.dry)
        except requests.HTTPError as e:
            if e.response.status_code != 404:
                raise
            self.not_on_symbols.add(file.sha256)
            return False
        # the same address can have another copy, with another signature
        if self.dry:
            response.close()
            is_same = int(response.headers.get("Content-Length", 0)) == file.size
        else:
            is_same = hashlib.sha256(response.content).hexdigest() == file.sha256
        if not is_same:
            self.not_on_symbols.add(file.sha256)
            return False
        if not self.dry:
            self.path(file).write_bytes(response.content)
        self.found[file.sha256] = "symbols"
        return True

    def _from_packages(self, update: Update, files: Sequence[File], reading: Sequence[str]):
        """From this update or, when the catalogue does not have it any more, from another one that has the same file"""
        wanted = {file.sha256: file for file in files}
        tried = set(reading)
        while wanted:
            holders: Dict[str, List[str]] = {}
            for sha256 in wanted:
                for name in self.holders.get(sha256, {}):
                    if name not in tried and (sha256, self.line_of[name]) not in self.not_rebuilt:
                        holders.setdefault(name, []).append(sha256)
            if not holders:
                return
            name = min(
                holders,
                key=lambda name: (
                    -len(holders[name]),
                    name != update.name,
                    abs(self.holders[holders[name][0]][name] - update.day),
                ),
            )
            tried.add(name)
            package = find_package(self.catalogue["catalogue"], name)
            if package is None:
                continue
            asked = [wanted[sha256] for sha256 in holders[name]]
            self._read(update, name, package, asked, [*reading, name])
            for file in asked:
                if file.sha256 in self.found:
                    del wanted[file.sha256]
                else:
                    self.not_rebuilt.add((file.sha256, self.line_of[name]))
                    logging.warning("%s has %s, but not the version that its patch starts from", name, file.path)

    def _read(self, update: Update, name: str, package: Package, files: Sequence[File], reading: Sequence[str]):
        self.check_free(name)
        if self.dry:
            if name not in self.packages:
                self.packages[name] = download_size(package)
            self.found.update({file.sha256: name for file in files})
            return
        logging.info("Reading %s for %d files", package.url, len(files))
        wanted = {file.sha256: file.name for file in files}
        for sha256, content in read_package(package, wanted, _Versions(self, update, reading), self.directory).items():
            (self.directory / sha256).write_bytes(content)
            self.found[sha256] = name


class _Versions:
    """See msu.Versions: the given files, then like any other file"""

    def __init__(self, got: Bytes, update: Update, reading: Sequence[str]):
        self.got = got
        self.update = update
        # the packages that need them: a checkpoint can be needed, and its patches start from the first version
        self.reading = reading

    def exact(self, files: Mapping[str, str]) -> Dict[str, bytes]:
        contents = {sha256: self.got.given[sha256].read_bytes() for sha256 in files if sha256 in self.got.given}
        others = [self.got.files[sha256] for sha256 in files if sha256 in self.got.files and sha256 not in contents]
        self.got._get(self.update, others, True, self.reading)
        return contents | {
            file.sha256: self.got.path(file).read_bytes() for file in others if file.sha256 in self.got.found
        }

    def possible(self, name: str) -> Iterator[bytes]:
        yield from (path.read_bytes() for path in self.got.given.values() if path.name.lower() == name)
        for file in self.got.first.get(name, ()):
            self.got._get(self.update, [file], False)
            if file.sha256 in self.got.found:
                yield self.got.path(file).read_bytes()


# The commits


@contextmanager
def _system(files: Mapping[str, File], content: Callable[[File], Path]) -> Iterator[System]:
    with TemporaryDirectory(dir=CACHE_DIR) as tmp:
        root = Path(tmp)
        hashes = {}
        for path, file in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            source = content(file)
            if source.exists():
                target.hardlink_to(source)
            elif file.sha1:
                target.touch()
                hashes[path] = file.sha1
            # otherwise nothing can stand for it: the description tells that it is left out
        yield System(root, (), hashes)


def _describe(line: str, update: Update, files: Mapping[str, File], got: Bytes) -> str:
    absent = {path: file for path, file in sorted(files.items()) if not got.path(file).exists()}
    by_hash = [path for path, file in absent.items() if file.sha1 and not _is_stored(file)]
    left_out = [f"{path} (SHA-256 {file.sha256})" for path, file in absent.items() if not file.sha1]
    text = f"{len(files) - len(left_out)} files of {line} with {update.title}. Not the whole system."
    if by_hash:
        text += f" Known by their hash only: {', '.join(by_hash)}."
    if left_out:
        text += f" Left out, their SHA-1 is not known: {', '.join(left_out)}."
    return text


def _is_stored(file: File) -> bool:
    return file.sha1 is not None and get_neogit().has_object(file.sha1)


def _load_index(catalogue: Mapping[str, Any], paths: Sequence[str]) -> Dict[str, Any]:
    names = dict.fromkeys(Path(path).name.lower() for path in paths)
    return {name: json.loads(gzip.decompress(get(catalogue["index"].format(name)).content)) for name in names}


def capture_updates(
    only: Optional[str] = None,
    subset: str = "all",
    step: str = "quarter",
    since: Optional[datetime] = None,
    source: str = "any",
    bases: Optional[str] = None,
    min_free: int = 0,
    dry_run: bool = False,
):
    """Commit the chosen updates of each line of the catalogue, or of one, on the branch windows-updates/<build>

    The newest first. A run only captures what the branches do not have. An update that fails does not stop the others,
    a database error or a full disk does. No package is kept.

    Args:
        subset: files to capture: boot, core, all, or secureboot, which is not in all. Another branch if it is not all
        step: the first update of each quarter, or of each month
        since: instead of the one of the catalogue
        source: any (the symbol server, then the packages) or packages
        bases: directory with the first versions of the files that the symbol server does not have, with their names
        min_free: stop before a download when the disk has less free space, in GB
        dry_run: only print what would be captured, and where it comes from
    """
    for value, allowed in ((subset, SUBSETS), (step, STEPS), (source, SOURCES)):
        if value not in allowed:
            raise ValueError(f"{value!r} is not one of {', '.join(allowed)}")
    if bases is not None and not Path(bases).is_dir():
        raise ValueError(f"{bases} is not a directory")
    check_tools()
    catalogue = yaml.safe_load(CATALOGUE.read_text())
    paths = read_paths(catalogue, subset)
    index = _load_index(catalogue, paths)
    lines = {
        build: read_line(index, [str(version) for version in entry["versions"]], paths)
        for build, entry in catalogue["lines"].items()
    }
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    failed = []
    for build in lines if only is None else [only]:
        branch = f"windows-updates/{build}" + ("" if subset == "all" else f":{subset}")
        start = since.date() if since else catalogue["since"]
        chosen = {
            update.name: (update, state)
            for update, state in select(
                lines[build], start, step, catalogue["always"], catalogue["extra"], catalogue["whole"]
            )
        }
        with TemporaryDirectory(dir=CACHE_DIR) as tmp:
            got = Bytes(
                catalogue,
                # its own first versions are tried before the ones of the others
                [lines[build], *(line for other, line in lines.items() if other != build)],
                Path(tmp),
                source,
                None if bases is None else Path(bases),
                CheckFree(min_free),
                dry_run,
            )
            if dry_run:
                _print_plan(branch, list(chosen.values()), got)
                continue
            # every update of the line: the branch can have some that are not chosen any more
            names = [update.name for update in lines[build].updates]
            absent = {name for name, _ in missing(branch, names)}
            for position, name in reversed(list(enumerate(names))):
                if name not in absent or name not in chosen:
                    continue
                update, state = chosen[name]
                try:
                    got.get(update, [file for file in state.values() if not _is_stored(file)])
                    capture_neogit(
                        _system(state, got.path),
                        name,
                        branch_name=branch,
                        unique=True,
                        desc=_describe(catalogue["lines"][build]["name"], update, state, got),
                        before=next((later for later in names[position + 1 :] if later not in absent), None),
                        date=datetime(update.day.year, update.day.month, update.day.day, tzinfo=timezone.utc),
                    )
                    absent.remove(name)
                except (DriverError, Neo4jError):
                    raise
                except Exception:
                    logging.exception("%s was not captured", name)
                    failed.append(f"{branch} {name}")
    if failed:
        raise RuntimeError(f"Not captured: {', '.join(failed)}")


def _print_plan(branch: str, chosen: Sequence[Tuple[Update, Dict[str, File]]], got: Bytes):
    """What a run on an empty branch would do. It asks the servers about each file, twice per second"""
    seen: Set[str] = set()
    total = {"symbols": [0, 0], "bases": [0, 0], "packages": [0, 0], "hash only": [0, 0], "left out": [0, 0]}
    print(f"{branch}: {len(chosen)} commits", flush=True)
    for update, state in reversed(chosen):
        got.get(update, list(state.values()))
        new = {file.sha256: file for file in state.values() if file.sha256 not in seen}
        seen.update(new)
        counts = {source: [0, 0] for source in total}
        for file in new.values():
            origin = got.found.get(file.sha256)
            if origin:
                source = origin if origin in total else "packages"
            else:
                source = "hash only" if file.sha1 else "left out"
            for count in (counts[source], total[source]):
                count[0] += 1
                count[1] += file.size
        packages = sorted({got.found[sha256] for sha256 in new if sha256 in got.found} - total.keys())
        details = ", ".join(
            f"{source} {count} ({size / 1e6:.1f} MB)" for source, (count, size) in counts.items() if count
        )
        print(
            f"  {update.name} {update.day} {len(state)} files, new: {details or 'none'} {' '.join(packages)}".rstrip(),
            flush=True,
        )
    details = ", ".join(f"{source} {count} ({size / 1e9:.2f} GB)" for source, (count, size) in total.items())
    print(f"{branch}: {len(chosen)} commits, {len(seen)} files: {details}")
    read = sum(got.packages.values())
    print(f"{branch}: {len(got.packages)} packages to read, {read / 1e9:.1f} GB", flush=True)

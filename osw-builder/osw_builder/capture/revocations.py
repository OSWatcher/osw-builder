"""History of what Secure Boot refuses: one branch per list, that has the whole list in each commit"""

import re
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Dict, Iterator, List, NamedTuple

from .capture import capture_neogit, missing
from .source import System

# The updates of the variable dbx, as the UEFI Forum published them: it only serves the last ones
DBX_REPOSITORY = "https://github.com/fwupd/dbx-firmware"
# The same list with names and reasons
INFORMATION_REPOSITORY = "https://github.com/microsoft/secureboot_objects"
INFORMATION_DIRECTORY = "PreSignedObjects/DBX"
SHIM_REPOSITORY = "https://github.com/rhboot/shim"
SBAT_LEVELS = "SbatLevel_Variable.txt"


class State(NamedTuple):
    """A list, from a day on"""

    name: str
    date: datetime
    description: str
    # by name
    files: Dict[str, bytes]


def _day(digits: str) -> datetime:
    return datetime.strptime(digits[:8], "%Y%m%d").replace(tzinfo=timezone.utc)


def dbx_states(updates: Dict[str, bytes], added: Dict[str, datetime]) -> List[State]:
    """From DBXUpdate-<day>.<architecture>.bin and DBXUpdateSVN-<day>-<key>.x64.bin, which change on different days

    Since the end of 2024, this is the day of the build, one to three months before anyone can have the list. The day
    when fwupd added the file is then the date: at most some days too late.
    """
    states: Dict[str, State] = {}
    files: Dict[str, bytes] = {}
    found = [
        (match, name) for name in updates if (match := re.fullmatch(r"DBXUpdate(SVN)?-(\d{8})[.-](.+)\.bin", name))
    ]
    for match, name in sorted(found, key=lambda item: item[0][2]):
        svn, day, target = match.groups()
        target = f"svn_{target.removesuffix('.x64')}" if svn else target
        files = {**files, f"dbxupdate_{target}.bin": updates[name]}
        date = added[name] if day > "2024" else _day(day)
        states[day] = State(f"dbx-{day}", date, "UEFI revocation list (dbx)", files)
    return list(states.values())


def sbat_states(text: str) -> List[State]:
    """The values that the variable SbatLevel had, in the text that explains them

    The ones that shim did not deliver never revoked anything. Two have the same day: the second one is complete.
    """
    states: Dict[str, State] = {}
    levels = re.compile(r"^sbat,1,(\d{10})\n(?:[a-z][\w.-]*,\d+\n?)*", re.MULTILINE)
    matches = list(levels.finditer(text))
    for index, match in enumerate(matches):
        after = text[match.end() : matches[index + 1].start() if index + 1 < len(matches) else None]
        if re.search(r"shim\s+did\s+not\s+deliver", after):
            continue
        before = text[matches[index - 1].end() if index else 0 : match.start()]
        # what this one is for is the last paragraph that is not a list
        reasons = [" ".join(part.split()) for part in before.split("\n\n") if part.strip()]
        name = f"sbat-{match[1]}"
        states[name] = State(name, _day(match[1]), " ".join(reasons[-2:])[:500], {"SbatLevel.csv": match[0].encode()})
    return list(states.values())


def _git(repository: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repository), *args], check=True, stdout=subprocess.PIPE).stdout


def _files(repository: Path, commit: str, directory: str = "") -> List[str]:
    names = _git(repository, "ls-tree", "--name-only", commit, *([f"{directory}/"] if directory else []))
    return names.decode().splitlines()


def _added(repository: Path) -> Dict[str, datetime]:
    """When each file was committed first"""
    dates: Dict[str, datetime] = {}
    # not the date of the committer, that a rebase changes
    log = _git(repository, "log", "--reverse", "--no-renames", "--diff-filter=A", "--name-only", "--format=date %aI")
    for line in log.decode().splitlines():
        if line.startswith("date "):
            date = datetime.fromisoformat(line.removeprefix("date "))
        elif line:
            dates.setdefault(line, date)
    return dates


def newest_information(names: List[str]) -> str:
    """Of dbx_info_msft_latest.json and dbx_info_msft_<month>_<day>_<year>.json"""

    def key(name: str) -> List[int]:
        month, day, year = (int(number) for number in re.findall(r"\d+", name))
        return [year, month, day]

    return next((name for name in names if name.endswith("_latest.json")), None) or max(names, key=key)


def information_states(repository: Path) -> List[State]:
    """Each version of the list in the repository of Microsoft"""
    states: List[State] = []
    log = _git(repository, "log", "--first-parent", "--reverse", "--format=%H %aI %s", "--", INFORMATION_DIRECTORY)
    for line in log.decode().splitlines():
        commit, date, subject = line.split(" ", 2)
        names = [
            name
            for name in _files(repository, commit, INFORMATION_DIRECTORY)
            if re.search(r"/dbx_info_msft_\w+\.json$", name)
        ]
        if not names:
            # it was a table before 2025
            continue
        content = {"dbx_info_msft.json": _git(repository, "show", f"{commit}:{newest_information(names)}")}
        if not states or states[-1].files != content:
            states.append(State(f"{date[:10]}-{commit[:7]}", datetime.fromisoformat(date), subject, content))
    return states


@contextmanager
def _clone(url: str) -> Iterator[Path]:
    with TemporaryDirectory() as tmp:
        subprocess.run(["git", "clone", "--quiet", "--bare", "--filter=blob:none", url, tmp], check=True)
        yield Path(tmp)


@contextmanager
def _directory(files: Dict[str, bytes]) -> Iterator[System]:
    with TemporaryDirectory() as tmp:
        for name, content in files.items():
            Path(tmp, name).write_bytes(content)
        yield System(Path(tmp), ())


def _capture(branch: str, states: List[State]):
    by_name = {state.name: state for state in states}
    for name, before in missing(branch, list(by_name)):
        _, date, description, files = by_name[name]
        capture_neogit(
            _directory(files), name, branch_name=branch, unique=True, desc=description, before=before, date=date
        )


def capture_revocations():
    """Commit each state of the lists. A run only captures the ones that the branches do not have"""
    with _clone(DBX_REPOSITORY) as repository:
        updates = {
            name: _git(repository, "show", f"HEAD:{name}")
            for name in _files(repository, "HEAD")
            if name.startswith("DBXUpdate") and name.endswith(".bin")
        }
        _capture("revocations/uefi-dbx", dbx_states(updates, _added(repository)))
    with _clone(INFORMATION_REPOSITORY) as repository:
        _capture("revocations/microsoft-dbx", information_states(repository))
    with _clone(SHIM_REPOSITORY) as repository:
        text = _git(repository, "show", f"HEAD:{SBAT_LEVELS}").decode()
        _capture("revocations/shim-sbat", sbat_states(text))

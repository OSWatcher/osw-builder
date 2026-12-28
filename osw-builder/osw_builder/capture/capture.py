import logging
from datetime import datetime
from functools import lru_cache
from typing import Iterator, Optional, Sequence, Tuple

from neogit.service import Neogit

from ..settings import settings
from .privileged import PRIVILEGED
from .source import Source


@lru_cache
def get_neogit(debug: bool = False) -> Neogit:
    """One instance per process: each one opens connections, and a package history makes hundreds of commits"""
    neo = Neogit(debug=debug)
    neo.init()
    return neo


def missing(branch_name: str, names: Sequence[str]) -> Iterator[Tuple[str, Optional[str]]]:
    """The commits that a branch does not have, among the ones it must have in this order

    One without its privileged files is among them: the capture stopped in between, and doing it again adds them. Each
    comes with the commit to insert it before, None to add it at the end.
    """
    neo = get_neogit()
    try:
        captured = {commit.name: commit.hash for commit in neo.log(branch_name)}
    except ValueError:
        captured = {}  # no such branch yet
    for index, name in enumerate(names):
        if name not in captured or not neo.is_attached(captured[name], PRIVILEGED):
            yield name, next((later for later in names[index + 1 :] if later in captured), None)


def capture_neogit(
    source: Source,
    name: str,
    branch_name: Optional[str] = None,
    unique: bool = False,
    debug: bool = False,
    desc: Optional[str] = None,
    before: Optional[str] = None,
    date: Optional[datetime] = None,
) -> Optional[str]:
    """Commit the system yielded by a source to Neogit, with its privileged files.

    Args:
        source: The source, only opened if there is something to commit
        name: Commit name
        branch_name: Optional branch name for the commit
        unique: If True, prevent duplicate commits with same name
        debug: Enable debug logging
        desc: Optional commit description
        before: Optional commit name to insert this commit before
        date: Optional timezone-aware datetime for the commit. Must have tzinfo set.
              If None, neogit will use datetime.now(timezone.utc).

    Returns:
        Commit hash if successful, None if skipped
    """
    if settings.skip_neogit:
        logging.info("Skipping Neogit capture on %s (skip_neogit flag is enabled)", name)
        return None

    with source as system:
        logging.debug("Source directory: %s", system.root)
        neo = get_neogit(debug)
        logging.info("Running Neogit capture on %s", name)
        commit = neo.commit(
            name,
            system.root,
            branch_name=branch_name,
            unique=unique,
            desc=desc,
            before=before,
            date=date,
            hashes=system.hashes,
        )
        # shortcut: a commit found by its name (unique) is assumed to come from the same source, compare the trees if a
        # name is ever built twice
        neo.attach(commit, PRIVILEGED, system.privileged)
        return commit


def create_branch(branch_name: str, commit_hash: str):
    if settings.skip_neogit:
        logging.info("Skipping branch creation for %s (skip_neogit flag is enabled)", branch_name)
        return
    get_neogit().create_branch(branch_name, commit_hash)

import logging
from datetime import datetime
from typing import Optional

from neogit.service import Neogit

from ..settings import settings
from .source import Source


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
    """Commit the directory yielded by a source to Neogit.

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

    with source as root:
        logging.debug("Source directory: %s", root)
        # ensure init
        neo = Neogit(debug=debug)
        neo.init()
        logging.info("Running Neogit capture on %s", name)
        return neo.commit(name, root, branch_name=branch_name, unique=unique, desc=desc, before=before, date=date)


def create_branch(branch_name: str, commit_hash: str):
    if settings.skip_neogit:
        logging.info("Skipping branch creation for %s (skip_neogit flag is enabled)", branch_name)
        return
    neo = Neogit()
    neo.create_branch(branch_name, commit_hash)

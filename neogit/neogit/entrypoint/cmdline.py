# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Neogit

Usage:
  neogit [options] init
  neogit [options] commit <name> [branch <branch>] [--unique] [--before=<commit>]
  neogit [options] branch <name> <commit>
  neogit [options] diff <ref1> <ref2>
  neogit [options] log [<branch>]
  neogit [options] fsck [--kind=<kind>] [--limit=<count>]

Options:
  -h --help             Show this screen.
  --version             Show version.
  -r ROOT --root=ROOT   Specify repo root directory
  -g --gui              Toggle the console interface
  -d --debug            Toogle debug output
  --kind=<kind>         Check only this kind of node (Tree, WinRegKey, ...)
  --limit=<count>       Check at most this number of nodes of each kind
"""

import logging
import sys
from collections import Counter
from functools import wraps
from importlib.metadata import version
from pathlib import Path
from typing import Iterable

from docopt import docopt
from rich.console import Console

from neogit.config import ObjectConfig, settings
from neogit.diff.render import render_diff_line
from neogit.init.render import render_init_summary
from neogit.log.render import render_log_tree
from neogit.object_storage import LibcloudObjectStorage, TSObjectStorage
from neogit.resource import Checked
from neogit.service import Neogit
from neogit.utils import setup_logging


def post_mortem(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        try:
            return f(*args, **kwargs)
        except Exception:
            logging.exception("Post Mortem: An unhandled exception occurred.")
            import ipdb  # type: ignore

            _, _, tb = sys.exc_info()
            ipdb.post_mortem(tb)
            sys.exit(1)

    return wrapper


def report_fsck(results: Iterable[Checked]) -> int:
    """Print the mismatches and a summary, and return the exit status"""
    checked: Counter = Counter()
    mismatches: Counter = Counter()
    unknown: Counter = Counter()
    for result in results:
        if result.expected is None:
            unknown[result.kind] += 1
            continue
        checked[result.kind] += 1
        if result.mismatch:
            mismatches[result.kind] += 1
            print(f"{result.kind} {result.hash}: expected {result.expected}")
    for kind, count in checked.items():
        print(f"{kind}: {count} checked, {mismatches[kind]} mismatches")
    for kind, count in unknown.items():
        print(f"{kind}: {count} skipped, the package that hashes them is not installed")
    if not checked and not unknown:
        print("Nothing to check in this database")
    return 1 if mismatches else 0


@post_mortem
def handle_cmdline():
    args = docopt(__doc__, version=f"neogit {version('neogit')}")
    # handle root
    root_repo: Path = Path.cwd()
    if args["--root"]:
        root_repo = Path(args["--root"])
    gui_enabled = args["--gui"]
    setup_logging(args["--debug"], basic_config=True)
    # init TSObjectStorage and inject dependency
    obj_config = ObjectConfig.from_settings(settings)
    tsobj = TSObjectStorage(LibcloudObjectStorage, obj_config)
    git = Neogit(tsobj, gui_enabled, args["--debug"])
    if args["init"]:
        console = Console()
        console.print(render_init_summary(git.init()))
        return
    if args["commit"]:
        commit_name = args["<name>"]
        branch_name = args["<branch>"]
        unique = args.get("--unique", False)
        before = args.get("--before", None)
        return git.commit(commit_name, root_repo, branch_name=branch_name, unique=unique, before=before)
    if args["branch"]:
        branch_name = args["<name>"]
        commit_hash = args["<commit>"]
        return git.create_branch(branch_name, commit_hash)
    if args["diff"]:
        ref1 = args["<ref1>"]
        ref2 = args["<ref2>"]
        console = Console()
        for diff_obj in git.diff(ref1, ref2):
            # Show file-level changes only; directory entries are noise — their
            # changed files are emitted separately by the recursive diff.
            if diff_obj.is_dir:
                continue
            console.print(render_diff_line(diff_obj))
        return
    if args["log"]:
        branch_name = args["<branch>"]
        console = Console()
        # Pass the raw branch_name to the service (it applies its own default for
        # library callers); resolve to settings.branch only for the display label.
        console.print(render_log_tree(branch_name or settings.branch, git.log(branch_name)))
        return
    if args["fsck"]:
        limit = int(args["--limit"]) if args["--limit"] else None
        sys.exit(report_fsck(git.fsck(args["--kind"], limit)))

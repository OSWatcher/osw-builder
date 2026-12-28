from pathlib import PurePosixPath
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from neogit.resource import Report

from plugins.__main__ import runner
from plugins.plugins import EXTRACTORS


def run(*args, reports=None):
    """The result of the command, and how Neogit.extract was called"""
    with patch("plugins.__main__.Neogit") as neogit:
        neogit.return_value.extract.return_value = reports or {}
        result = CliRunner().invoke(runner, args)
    return result, neogit.return_value.extract.call_args


def test_all_extractors_but_strings_run_by_default():
    result, call = run("extract", "commit")
    assert result.exit_code == 0
    commit, extractors, force, retry_unavailable = call.args
    assert commit == "commit"
    assert [e.manifest.name for e in extractors] == [e.manifest.name for e in EXTRACTORS]
    assert "strings" not in [e.manifest.name for e in extractors]
    assert not force and not retry_unavailable


def test_some_extractors_and_the_flags():
    _, call = run("extract", "--force", "--retry-unavailable", "commit", "SYSCALLS", "filetype")
    _, extractors, force, retry_unavailable = call.args
    assert [e.manifest.name for e in extractors] == ["filetype", "syscalls"]
    assert force and retry_unavailable


def test_strings_run_when_named():
    _, call = run("extract", "commit", "strings")
    assert [e.manifest.name for e in call.args[1]] == ["strings"]


def test_unknown_extractor_is_an_error():
    result, call = run("extract", "commit", "registry")
    assert result.exit_code != 0
    assert call is None


@pytest.mark.parametrize("failed, exit_code", [({}, 0), ({PurePosixPath("/a"): OSError("disk full")}, 1)])
def test_a_failed_file_fails_the_command(failed, exit_code):
    result, _ = run("extract", "commit", reports={"winreg": Report(1, 2, 3, failed), "filetype": Report()})
    assert result.exit_code == exit_code
    assert f"winreg: 1 extracted, 2 already done, 3 unavailable, {len(failed)} failed" in result.output


def test_files_without_a_type_are_told():
    result, _ = run("extract", "commit", "elf", reports={"elf": Report(untyped=12)})
    assert result.exit_code == 0
    assert "12 files have no MIME type" in result.output

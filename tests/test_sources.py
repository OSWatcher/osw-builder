"""Capture sources: which one an image gets, and what they yield. No VM, no network."""

import hashlib
import io
import tarfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from osw_builder import __main__ as cli
from osw_builder.capture import open_image, source
from osw_builder.settings import ImageSource

ARGS = {
    "--var": [],
    "--destroy": False,
    "--network": False,
    "--skip-neogit": False,
    "--branch": "main",
    "--updates": "true",
    "--search-updates": "true",
    "--idle": "true",
}


def test_cloud_image_is_committed_once_without_a_vm():
    with (
        patch.object(cli, "vagrant") as vagrant,
        patch.object(cli, "build_image_with_inheritance") as build,
        patch.object(cli, "open_image", side_effect=lambda image: image),
        patch.object(cli, "capture_neogit", return_value="hash") as capture,
        patch.object(cli, "create_branch") as create_branch,
    ):
        cli.capture_os("debian-12", ARGS)

    assert not vagrant.mock_calls and not build.mock_calls
    capture.assert_called_once()
    image, name = capture.call_args.args
    assert (image.kind, name) == ("disk", "debian-12")
    assert capture.call_args.kwargs["branch_name"] == "main"
    assert capture.call_args.kwargs["date"].isoformat() == "2023-06-01T00:00:00+00:00"
    create_branch.assert_called_once_with("debian-12", "hash")


def test_iso_image_is_still_built_as_a_vm():
    class Built(Exception):
        pass

    with (
        patch.object(cli.vagrant, "box_exists", return_value=False),
        patch.object(cli, "build_image_with_inheritance", side_effect=Built) as build,
        patch.object(cli, "open_image") as open_image,
        pytest.raises(Built),
    ):
        cli.capture_os("ubuntu-22.04", ARGS)

    name, entry, config, _packer_args = build.call_args.args
    assert name == entry["name"] == "ubuntu-22.04"
    assert config.build_config.template == "ubuntu.pkr.hcl"
    open_image.assert_not_called()


@pytest.fixture
def download(tmp_path):
    """An image on a fake server, and an empty cache"""
    content = b"image"
    server = MagicMock(side_effect=lambda *_args, **_kwargs: io.BytesIO(content))
    with patch.object(source, "urlopen", server), patch.object(source, "CACHE_DIR", tmp_path / "cache"):
        yield server, "sha512:" + hashlib.sha512(content).hexdigest()


def test_image_is_downloaded_once(download):
    server, checksum = download
    image = ImageSource("disk", "https://example.com/a/image.qcow2?x=1", checksum)
    path = source.fetch(image)
    assert path.name.endswith("-image.qcow2")
    assert path.read_bytes() == b"image"
    assert source.fetch(image) == path
    server.assert_called_once()


def test_corrupt_download_is_not_cached(download):
    image = ImageSource("disk", "https://example.com/image.qcow2", "sha1:" + "0" * 40)
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        source.fetch(image)
    assert list(source.CACHE_DIR.iterdir()) == []


def test_local_file_is_checked(tmp_path):
    path = tmp_path / "image.raw"
    path.write_bytes(b"image")
    assert source.fetch(ImageSource("disk", str(path), "sha1:" + hashlib.sha1(b"image").hexdigest())) == path
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        source.fetch(ImageSource("disk", str(path), "sha1:" + "0" * 40))


def test_rootfs_directory_is_read_in_place(tmp_path):
    with open_image(ImageSource("rootfs", str(tmp_path))) as root:
        assert root == tmp_path


def make_tar(path: Path, *members: tuple[str, dict]) -> str:
    with tarfile.open(path, "w:gz") as tar:
        for name, attributes in members:
            member = tarfile.TarInfo(name)
            content = attributes.pop("content", b"")
            member.size = len(content)
            for key, value in attributes.items():
                setattr(member, key, value)
            tar.addfile(member, io.BytesIO(content))
    return str(path)


def test_rootfs_tarball_is_extracted_without_root(tmp_path):
    tarball = make_tar(
        tmp_path / "rootfs.tar.gz",
        ("etc", {"type": tarfile.DIRTYPE, "mode": 0o555}),
        ("etc/shadow", {"content": b"root:*:", "mode": 0}),
        ("etc/mtab", {"type": tarfile.SYMTYPE, "linkname": "/proc/mounts"}),
        ("dev/null", {"type": tarfile.CHRTYPE, "devmajor": 1, "devminor": 3}),
    )
    with open_image(ImageSource("rootfs", tarball)) as root:
        assert (root / "etc/shadow").read_bytes() == b"root:*:"
        assert (root / "etc/mtab").readlink() == Path("/proc/mounts")
        assert (root / "dev/null").read_bytes() == b""
    assert not root.exists()


def test_rootfs_tarball_cannot_write_outside(tmp_path):
    tarball = make_tar(tmp_path / "rootfs.tar", ("../escaped", {"content": b"x"}))
    with pytest.raises(tarfile.OutsideDestinationError), open_image(ImageSource("rootfs", tarball)):
        pass

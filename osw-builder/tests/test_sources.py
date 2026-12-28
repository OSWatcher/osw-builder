"""Capture sources: which one an image gets, and what they yield. No VM, no network."""

import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
from importlib.metadata import entry_points
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from neogit.resource import Item

from osw_builder import __main__ as cli
from osw_builder.capture import open_image, privileged, source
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
    ):
        cli.capture_os("debian-12", ARGS)

    assert not vagrant.mock_calls and not build.mock_calls
    capture.assert_called_once()
    image, name = capture.call_args.args
    assert (image.kind, name) == ("disk", "debian-12")
    assert capture.call_args.kwargs["branch_name"] == "main"
    assert capture.call_args.kwargs["date"].isoformat() == "2023-06-01T00:00:00+00:00"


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
    with open_image(ImageSource("rootfs", str(tmp_path))) as system:
        assert system.root == tmp_path


# cap_net_raw=ep, as stored by ping in Debian 12
CAP_NET_RAW = bytes.fromhex("0100000200200000000000000000000000000000")


def privileged_file(path, mode, uid=0, gid=0, **caps):
    return Item("PrivilegedFile", path, {"mode": mode, "uid": uid, "gid": gid, **caps})


def with_capability(xattr):
    """The attribute of a tar member that holds a file capability"""
    return {"SCHILY.xattr.security.capability": xattr.decode("utf-8", "surrogateescape")}


def make_tar(path: Path, *members: tuple[str, dict]) -> str:
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for name, attributes in members:
            member = tarfile.TarInfo(name)
            content = attributes.get("content", b"")
            member.size = len(content)
            for key in attributes.keys() - {"content"}:
                setattr(member, key, attributes[key])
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
    with open_image(ImageSource("rootfs", tarball)) as system:
        root = system.root
        assert list(system.privileged) == []
        assert (root / "etc/shadow").read_bytes() == b"root:*:"
        assert (root / "etc/mtab").readlink() == Path("/proc/mounts")
        assert (root / "dev/null").read_bytes() == b""
    assert not root.exists()


def test_rootfs_tarball_cannot_write_outside(tmp_path):
    tarball = make_tar(tmp_path / "rootfs.tar", ("../escaped", {"content": b"x"}))
    with pytest.raises(tarfile.OutsideDestinationError), open_image(ImageSource("rootfs", tarball)):
        pass


PRIVILEGED_MEMBERS = (
    ("./usr/bin", {"type": tarfile.DIRTYPE, "mode": 0o2755}),
    ("./usr/bin/sudo", {"content": b"sudo", "mode": 0o4755}),
    ("./usr/bin/sudoedit", {"type": tarfile.LNKTYPE, "linkname": "./usr/bin/sudo"}),
    ("./usr/bin/wall", {"content": b"wall", "mode": 0o2755, "uid": 1, "gid": 5}),
    ("./usr/bin/ping", {"content": b"ping", "mode": 0o755, "pax_headers": with_capability(CAP_NET_RAW)}),
    # revision 3, with bytes that are not UTF-8
    (
        "./usr/bin/newuidmap",
        {"content": b"", "mode": 0o755, "pax_headers": with_capability(b"\1\0\0\3\x80\xff" + bytes(18))},
    ),
    ("./usr/bin/ls", {"content": b"ls", "mode": 0o755}),
    ("./usr/bin/fixed", {"content": b"", "mode": 0o4755}),
    ("./usr/bin/fixed", {"content": b"", "mode": 0o755}),
)
PRIVILEGED = [
    privileged_file("/usr/bin/sudo", "4755"),
    privileged_file("/usr/bin/sudoedit", "4755"),
    privileged_file("/usr/bin/wall", "2755", 1, 5),
    privileged_file("/usr/bin/ping", "0755", caps="cap_net_raw=ep"),
    privileged_file(
        "/usr/bin/newuidmap",
        "0755",
        caps="cap_setuid,cap_setpcap,cap_linux_immutable,cap_net_bind_service,cap_net_broadcast,cap_net_admin,"
        "cap_net_raw,cap_ipc_lock,cap_ipc_owner=ep",
    ),
]


def test_tarball_reports_the_privileged_files_of_its_headers(tmp_path):
    tarball = make_tar(tmp_path / "rootfs.tar.gz", *PRIVILEGED_MEMBERS)
    with open_image(ImageSource("rootfs", tarball)) as system:
        assert (system.root / "usr/bin/sudoedit").read_bytes() == b"sudo"
        assert list(system.privileged) == PRIVILEGED


def test_directory_reports_its_privileged_files(tmp_path):
    for name, mode in [("su", 0o4755), ("ping", 0o755), ("ls", 0o755)]:
        (tmp_path / name).touch()
        (tmp_path / name).chmod(mode)
    (tmp_path / "link").symlink_to("su")
    getxattr = os.getxattr

    # only root can set this attribute
    def fake_getxattr(path, name, **kwargs):
        if path == str(tmp_path / "ping"):
            return CAP_NET_RAW
        return getxattr(path, name, **kwargs)

    owner = os.getuid(), (tmp_path / "su").stat().st_gid
    with patch.object(os, "getxattr", fake_getxattr), open_image(ImageSource("rootfs", str(tmp_path))) as system:
        assert list(system.privileged) == [
            privileged_file("/ping", "0755", *owner, caps="cap_net_raw=ep"),
            privileged_file("/su", "4755", *owner),
        ]


def test_a_directory_that_disappears_has_no_list_of_privileged_files(tmp_path):
    """Each file that cannot be read is skipped. When the disk is gone, that is all of them"""
    root = tmp_path / "root"
    root.mkdir()
    (root / "file").touch()

    def walk(top, **_):
        shutil.rmtree(top)
        yield str(top), [], ["file"]

    with patch.object(privileged.os, "walk", walk), pytest.raises(FileNotFoundError):
        list(privileged.from_directory(root))


@pytest.mark.parametrize(
    "xattr, text",
    [
        # permitted only, revision 1
        ("0000000100040000" + "00000000", "cap_net_bind_service=p"),
        # permitted and inheritable differ, one bit is in the second word
        ("0100000200200000" + "0010000080000000" + "00000000", "cap_net_admin=ei cap_net_raw,cap_bpf=ep"),
        ("0100000300200000" + "00000000" * 3 + "e8030000", "cap_net_raw=ep [rootid=1000]"),
        # unknown to our table
        ("0000000200000000" + "00000000" + "00800000" + "00000000", "cap_47=p"),
    ],
)
def test_capabilities_text(xattr, text):
    assert privileged.capabilities_text(bytes.fromhex(xattr)) == text


def make_deb(path: Path, *members: tuple[str, bytes]) -> str:
    with open(path, "wb") as deb:
        deb.write(b"!<arch>\n")
        for name, content in members:
            deb.write(f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(content):<10}`\n".encode())
            deb.write(content + b"\n" * (len(content) % 2))
    return str(path)


def test_deb_yields_its_files_and_its_control_files(tmp_path):
    data = Path(make_tar(tmp_path / "data", *PRIVILEGED_MEMBERS)).read_bytes()
    control = Path(
        make_tar(tmp_path / "control", ("./control", {"content": b"Package: x"}), ("./postinst", {"mode": 0o755}))
    ).read_bytes()
    # an odd size is padded
    deb = make_deb(tmp_path / "x.deb", ("debian-binary", b"2.0"), ("control.tar.gz", control), ("data.tar.gz/", data))
    with open_image(ImageSource("deb", deb)) as system:
        assert (system.root / "DEBIAN/control").read_bytes() == b"Package: x"
        assert (system.root / "DEBIAN/postinst").exists()
        assert (system.root / "usr/bin/ls").read_bytes() == b"ls"
        assert list(system.privileged) == PRIVILEGED


@pytest.mark.skipif(not shutil.which("zstd"), reason="needs zstd")
def test_deb_of_a_recent_ubuntu(tmp_path):
    tar = Path(make_tar(tmp_path / "data", ("./usr/bin/ls", {"content": b"ls"}))).read_bytes()
    data = subprocess.run(["zstd", "-c"], input=gzip.decompress(tar), stdout=subprocess.PIPE, check=True).stdout
    deb = make_deb(tmp_path / "x.deb", ("control.tar.zst", data), ("data.tar.zst", data))
    with open_image(ImageSource("deb", deb)) as system:
        assert (system.root / "usr/bin/ls").read_bytes() == b"ls"


@pytest.mark.parametrize("content", [b"PK", b"!<arch>\nshort"])
def test_not_a_deb(tmp_path, content):
    (tmp_path / "x.deb").write_bytes(content)
    with pytest.raises(ValueError), open_image(ImageSource("deb", str(tmp_path / "x.deb"))):
        pass


def test_privileged_manifest_is_the_normative_one():
    """The read side relies on it: it must stay equal to docs/adr/manifests in OSWatcher/oswatcher"""
    assert json.loads(privileged.PRIVILEGED.to_json()) == {
        "name": "privileged",
        "version": 1,
        "kinds": {
            "PrivilegedFile": {
                "props": {
                    "mode": {"type": "string"},
                    "uid": {"type": "int"},
                    "gid": {"type": "int"},
                    "caps": {"type": "string"},
                }
            }
        },
        "edges": [
            {
                "from": "Tree",
                "rel": "HAS_PRIVILEGED_FILE",
                "to": "PrivilegedFile",
                "display": "table",
                "title": "Privileged files",
            }
        ],
    }
    (entry_point,) = entry_points(group="neogit.manifests", name="osw-builder")
    assert entry_point.load() == (privileged.PRIVILEGED,)

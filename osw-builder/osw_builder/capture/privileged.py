"""Files that give privileges to whoever runs them: setuid, setgid or file capabilities.

The mode, the owner and the extended attributes of a file are in no hash of the filesystem. A capture source reports
these files, and they are stored as a resource of the root Tree.
"""

import errno
import logging
import os
import struct
from itertools import groupby
from pathlib import Path, PurePosixPath
from stat import S_IMODE, S_ISGID, S_ISREG, S_ISUID
from tarfile import TarInfo
from typing import Dict, Iterable, Iterator, List, Optional

from attrs import evolve
from neogit.resource import Edge, Item, Manifest, Prop

logger = logging.getLogger(__name__)

PRIVILEGED = Manifest(
    name="privileged",
    version=1,
    kinds={
        "PrivilegedFile": {"mode": Prop("string"), "uid": Prop("int"), "gid": Prop("int"), "caps": Prop("string")},
    },
    edges=(Edge("Tree", "HAS_PRIVILEGED_FILE", "PrivilegedFile", display="table", title="Privileged files"),),
)

# published to neogit in the entry point group neogit.manifests
MANIFESTS = (PRIVILEGED,)

XATTR = "security.capability"
# how GNU tar, libarchive and Docker store an extended attribute
_PAX_HEADER = f"SCHILY.xattr.{XATTR}"

# include/uapi/linux/capability.h, by bit
_CAPABILITIES = """
chown dac_override dac_read_search fowner fsetid kill setgid setuid setpcap linux_immutable net_bind_service
net_broadcast net_admin net_raw ipc_lock ipc_owner sys_module sys_rawio sys_chroot sys_ptrace sys_pacct sys_admin
sys_boot sys_nice sys_resource sys_time sys_tty_config mknod lease audit_write audit_control setfcap mac_override
mac_admin syslog wake_alarm block_suspend audit_read perfmon bpf checkpoint_restore
""".split()


def capabilities_text(xattr: bytes) -> str:
    """The text form of a security.capability attribute, like getcap: cap_net_admin,cap_net_raw=ep"""
    (magic,) = struct.unpack_from("<I", xattr)
    revision, effective = magic >> 24, magic & 1
    # pairs of 32 bits, permitted then inheritable. Revision 1 has one, the others two
    pairs = list(struct.iter_unpack("<II", xattr[4 : 12 if revision == 1 else 20]))
    permitted = sum(pair[0] << 32 * i for i, pair in enumerate(pairs))
    inheritable = sum(pair[1] << 32 * i for i, pair in enumerate(pairs))

    def flags(bit: int) -> str:
        i, p = inheritable >> bit & 1, permitted >> bit & 1
        return "e" * (effective and i | p) + "i" * i + "p" * p

    bits = sorted((bit for bit in range(64) if flags(bit)), key=flags)
    text = " ".join(
        ",".join(f"cap_{_CAPABILITIES[bit] if bit < len(_CAPABILITIES) else bit}" for bit in group) + f"={flag}"
        for flag, group in groupby(bits, key=flags)
    )
    # revision 3: only valid in the user namespace of this root
    rootid = struct.unpack_from("<I", xattr, 20)[0] if revision == 3 else 0
    return f"{text} [rootid={rootid}]" if rootid else text


def _item(path: str, mode: int, uid: int, gid: int, xattr: Optional[bytes]) -> Optional[Item]:
    if not xattr and not mode & (S_ISUID | S_ISGID):
        return None
    props = {"mode": f"{S_IMODE(mode):04o}", "uid": uid, "gid": gid}
    if xattr:
        props["caps"] = capabilities_text(xattr)
    return Item("PrivilegedFile", path, props)


def _read_xattr(path: str) -> Optional[bytes]:
    try:
        return os.getxattr(path, XATTR, follow_symlinks=False)
    except OSError as e:
        if e.errno in (errno.ENODATA, errno.ENOTSUP):
            return None
        raise


def from_directory(root: Path) -> Iterator[Item]:
    """The privileged files below a directory that has the metadata of the system, such as a mounted disk"""

    def skip(error: OSError):
        # neogit also skips what it cannot read
        logger.warning("SKIP privileges: %s", error)

    prefix = len(str(root).rstrip("/"))
    for directory, subdirectories, files in os.walk(root, onerror=skip):
        subdirectories.sort()
        for name in sorted(files):
            path = os.path.join(directory, name)
            try:
                stat = os.lstat(path)
                xattr = _read_xattr(path) if S_ISREG(stat.st_mode) else None
            except OSError as e:
                skip(e)
                continue
            if S_ISREG(stat.st_mode):
                item = _item(path[prefix:], stat.st_mode, stat.st_uid, stat.st_gid, xattr)
                if item:
                    yield item
    # what was skipped is not one file, but all of them, if the disk is not there any more
    os.listdir(root)


def from_tar(members: Iterable[TarInfo]) -> List[Item]:
    """The privileged files of an archive, from its headers: extracting it without root loses the metadata"""
    items: Dict[str, Item] = {}
    for member in members:
        path = str(PurePosixPath("/", member.name))
        item = None
        if member.isreg():
            header = member.pax_headers.get(_PAX_HEADER)
            # tarfile decodes the headers that way
            xattr = header.encode("utf-8", "surrogateescape") if header else None
            item = _item(path, member.mode, member.uid, member.gid, xattr)
        elif member.islnk():
            target = items.get(str(PurePosixPath("/", member.linkname)))
            item = evolve(target, name=path) if target else None
        # the last entry of a path wins
        items.pop(path, None)
        if item:
            items[path] = item
    return list(items.values())

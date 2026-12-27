"""kmod, polkit, dbus and systemd, on files of distributions (see data/linux/SOURCES) and on small invalid ones"""

from pathlib import PurePosixPath

import pytest
from neogit.resource import Unavailable

from plugins.linux_config import numbered, parse_unit
from plugins.plugins.dbus import DbusExtractor
from plugins.plugins.kmod import KmodExtractor, parse_aliases
from plugins.plugins.polkit import PolkitExtractor
from plugins.plugins.systemd import SystemdExtractor
from tests.golden import DATA, FileSource, extract_lines

LINUX = DATA / "linux"
FILES = [
    (KmodExtractor(), "/usr/lib/modules/7.0.0-48-generic/modules.alias"),
    (KmodExtractor(), "/etc/modprobe.d/blacklist-rare-network.conf"),
    (KmodExtractor(), "/etc/modprobe.d/isapnp"),
    (PolkitExtractor(), "/usr/share/polkit-1/actions/com.ubuntu.apport.policy"),
    (PolkitExtractor(), "/usr/share/PolicyKit/policy/org.freedesktop.hal.dockstation.policy"),
    (DbusExtractor(), "/usr/share/dbus-1/system-services/org.freedesktop.hostname1.service"),
    (DbusExtractor(), "/etc/dbus-1/system.d/hal.conf"),
    (SystemdExtractor(), "/usr/lib/systemd/system/cloud-init-hotplugd.service"),
    (DbusExtractor(), "/etc/dbus-1/system.conf"),
]


def tree(items):
    """name -> children of a container, or properties of a leaf"""
    return {item.name: item.props or tree(item.children) for item in items}


def extract(extractor, path, folder=LINUX):
    path = PurePosixPath(path)
    return tree(extractor.extract(FileSource(folder / path.name, path)))


def extract_text(tmp_path, extractor, path, text):
    (tmp_path / PurePosixPath(path).name).write_bytes(text if isinstance(text, bytes) else text.encode())
    return extract(extractor, path, tmp_path)


@pytest.mark.parametrize("extractor, path", FILES, ids=[path.rpartition("/")[2] for _, path in FILES])
def test_selected_deterministic_and_allowed_by_the_manifest(extractor, path):
    assert extractor.select.matches(PurePosixPath(path))
    file = LINUX / PurePosixPath(path).name
    lines = extract_lines(extractor, file, path)
    assert lines and lines == extract_lines(extractor, file, path)


@pytest.mark.parametrize(
    "extractor, path",
    [
        (KmodExtractor(), "/lib/modules/6.1/modules.alias.bin"),
        (PolkitExtractor(), "/usr/share/polkit-1/rules.d/50-default.rules"),
        # the session bus
        (DbusExtractor(), "/usr/share/dbus-1/services/org.freedesktop.portal.Desktop.service"),
        (DbusExtractor(), "/usr/share/dbus-1/session.conf"),
        (SystemdExtractor(), "/usr/lib/systemd/user/dbus.service"),
        (SystemdExtractor(), "/etc/systemd/system/ssh.service.d/override.conf"),
    ],
)
def test_not_selected(extractor, path):
    assert not extractor.select.matches(PurePosixPath(path))


def test_module_aliases():
    classes = extract(*FILES[0])
    assert classes["net-pf"] == {
        "net-pf-21": {"alias": "net-pf-21", "module": "rds"},
        # one alias, three modules
        "net-pf-40": {"alias": "net-pf-40", "module": "hv_sock"},
        "net-pf-40#2": {"alias": "net-pf-40", "module": "vmw_vsock_vmci_transport"},
        "net-pf-40#3": {"alias": "net-pf-40", "module": "vsock_loopback"},
    }
    assert set(classes["other"]) == {"ipt_LOG", "iso9660"}
    assert {"crypto", "devname", "dmi", "fs", "nfs-layouttype", "pci", "rtnl", "tty-ldisc", "virtio", "xfrm"} < set(
        classes
    )


def test_alias_order_does_not_matter():
    lines = (LINUX / "modules.alias").read_text().splitlines()
    assert tree(parse_aliases("\n".join(lines))) == tree(parse_aliases("\n".join(reversed(lines))))


def test_modprobe_rules_of_distributions():
    rules = extract(*FILES[1])
    assert len(rules) == 8
    assert rules["alias net-pf-21"] == {"command": "alias", "target": "net-pf-21", "args": "off"}
    # no extension before 2009
    assert extract(*FILES[2])["alias pnp:dPNP0700"]["args"] == "floppy"


def test_modprobe_syntax(tmp_path):
    text = """\
# blacklist commented \\
blacklist continued_comment
blacklist  pcspkr   # noisy
install dccp /bin/true
options snd slots=a
options snd slots=a
options snd \\
index=1
softdep a pre: b
install
\x00\xff what is this
"""
    rules = extract_text(tmp_path, KmodExtractor(), "/etc/modprobe.d/a.conf", text)
    assert {name: rule["args"] for name, rule in rules.items()} == {
        "blacklist pcspkr": "",
        "install dccp": "/bin/true",
        "options snd": "slots=a",
        "options snd#2": "index=1",
        "softdep a": "pre: b",
    }
    assert extract_text(tmp_path, KmodExtractor(), "/etc/modprobe.d/a.conf.dpkg-old", text) == {}


def test_polkit_actions():
    actions = extract(*FILES[3])
    assert actions["com.ubuntu.apport.root-info"] == {
        "action": "com.ubuntu.apport.root-info",
        "allow_any": "auth_admin",
        "allow_inactive": "auth_admin",
        "allow_active": "auth_admin",
        "exec_path": "/usr/share/apport/root_info_wrapper",
        "vendor": "Apport",
    }
    assert len(actions) == 2
    assert extract(*FILES[4]) == {
        "org.freedesktop.hal.dockstation.undock": {
            "action": "org.freedesktop.hal.dockstation.undock",
            "allow_inactive": "no",
            "allow_active": "yes",
        }
    }


def test_dbus_service():
    assert extract(*FILES[5]) == {
        "org.freedesktop.hostname1": {
            "bus_name": "org.freedesktop.hostname1",
            "exec": "/bin/false",
            "user": "root",
            "systemd_service": "dbus-org.freedesktop.hostname1.service",
        }
    }


def test_dbus_policy():
    policies = extract(*FILES[6])
    assert list(policies) == ["user=haldaemon", "user=root", "default", "at_console=true", "user=0"]
    rule = "allow receive_interface=org.freedesktop.Hal.Manager receive_sender=org.freedesktop.Hal"
    # the file has two default policies
    assert policies["default"][rule] == {
        "rule": rule,
        "position": 2,
        "effect": "allow",
        "receive_sender": "org.freedesktop.Hal",
    }
    # the second one denies what the first one allows
    volume = "send_interface=org.freedesktop.Hal.Device.Volume"
    assert policies["default"][f"allow {volume}"]["position"] < policies["default"][f"deny {volume}"]["position"]
    assert policies["user=root"]["allow own=org.freedesktop.Hal"]["own"] == "org.freedesktop.Hal"


def test_dbus_main_configuration():
    policies = extract(*FILES[8])
    assert list(policies) == ["default"]
    rules = policies["default"]
    assert (rules["deny own=*"]["position"], rules["allow user=*"]["position"]) == (2, 3)
    assert sorted(rule["position"] for rule in rules.values()) == list(range(10))


def test_a_repeated_dbus_rule_has_its_last_position(tmp_path):
    text = "<busconfig><policy user='a'><allow own='b'/><deny own='b'/><allow own='b'/></policy></busconfig>"
    rules = extract_text(tmp_path, DbusExtractor(), DBUS_PATH, text)["user=a"]
    assert {name: rule["position"] for name, rule in rules.items()} == {"allow own=b": 2, "deny own=b": 1}


def test_unit():
    sections = extract(*FILES[7])
    assert list(sections) == ["Unit", "Service"]
    assert sections["Unit"]["After"] == {"key": "After", "value": "cloud-init-hotplugd.socket"}
    assert sections["Unit"]["After#2"] == {"key": "After", "value": "cloud-init.target"}
    command = sections["Service"]["ExecStart"]["value"]
    assert command.startswith("/bin/bash -c 'read args <&3;") and command.endswith("exit 0'")
    assert "\\" not in command


def test_unit_syntax():
    text = """\
ignored=before any section
[Service]
 ExecStart = /bin/a \\
# a comment in the middle
   ; another
   --b=c
ExecStart=
Escaped=ends with \\\\
no assignment
[X-Empty]
[Service]
User=root \\"""
    assert parse_unit(text) == {
        "Service": [
            ("ExecStart", "/bin/a  --b=c"),
            ("ExecStart", ""),
            ("Escaped", "ends with \\\\"),
            ("User", "root"),
        ],
        "X-Empty": [],
    }


def test_numbered_names_are_unique():
    assert list(numbered(["a", "a#2", "a", "b", "a"])) == ["a", "a#2", "a#3", "b", "a#4"]


BOMB = """<!DOCTYPE {0} [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><{0}>&b;</{0}>"""
POLKIT_PATH = "/usr/share/polkit-1/actions/a.policy"
DBUS_PATH = "/etc/dbus-1/system.d/a.conf"


@pytest.mark.parametrize(
    "extractor, path, text",
    [
        (PolkitExtractor(), POLKIT_PATH, "<policyconfig><action id='a'>"),
        (PolkitExtractor(), POLKIT_PATH, "<policyconfig><action/></policyconfig>"),
        (PolkitExtractor(), POLKIT_PATH, "<html/>"),
        (PolkitExtractor(), POLKIT_PATH, BOMB.format("policyconfig")),
        (PolkitExtractor(), POLKIT_PATH, "<?xml version='1.0' encoding='nope'?><policyconfig/>"),
        (DbusExtractor(), DBUS_PATH, "<busconfig><policy></busconfig>"),
        (DbusExtractor(), DBUS_PATH, "<busconfig><policy/></busconfig>"),
        (DbusExtractor(), DBUS_PATH, BOMB.format("busconfig")),
        # a symlink is stored as its target
        (DbusExtractor(), DBUS_PATH, "/usr/share/dbus-1/system.d/b.conf"),
        (DbusExtractor(), "/usr/share/dbus-1/system-services/a.service", b"\xff\x00[D-BUS Service]\nName=a\n"),
        (DbusExtractor(), "/usr/share/dbus-1/system-services/a.service", "[D-BUS Service]\nExec=/bin/a\n"),
        (SystemdExtractor(), "/etc/systemd/system/a.service", "[Unit]\nAfter=b\n[Service\nExecStart=/bin/a\n"),
    ],
)
def test_malformed_files_are_unavailable(tmp_path, extractor, path, text):
    with pytest.raises(Unavailable):
        extract_text(tmp_path, extractor, path, text)


def test_a_masked_or_linked_unit_has_no_section(tmp_path):
    for text in ("", "/dev/null", "/lib/systemd/system/ssh.service"):
        assert extract_text(tmp_path, SystemdExtractor(), "/etc/systemd/system/a.service", text) == {}

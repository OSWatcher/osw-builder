"""What describes a whole Linux system: autoload, services and bus, then sudo. On small made-up systems"""

from pathlib import PurePosixPath

import pytest

from plugins.plugins.autoload import AutoloadExtractor
from plugins.plugins.bus import BusExtractor
from plugins.plugins.services import ServicesExtractor
from plugins.plugins.sudo import SudoExtractor, parse_sudoers
from tests.golden import FileSource


@pytest.fixture
def extract(tmp_path):
    """The properties of each row, by name. The files are given by path, and all of them must be selected"""

    def run(extractor, files):
        sources = []
        for path, text in sorted(files.items()):
            assert extractor.select.matches(PurePosixPath(path)), path
            file = tmp_path / path[1:]
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
            sources.append(FileSource(file, PurePosixPath(path)))
        items = list(extractor.extract_tree(sources))
        for item in items:
            specs = extractor.manifest.kinds[item.kind]
            assert all(specs[name].accepts(value) for name, value in item.props.items())
        rows = {item.name: dict(item.props) for item in items}
        assert len(rows) == len(items)
        return rows

    return run


KERNEL = "/usr/lib/modules/6.8.0-31-generic"


def kernel(aliases="", modules=(), builtin=(), modinfo=None, folder=KERNEL):
    files = {
        f"{folder}/modules.alias": aliases,
        f"{folder}/modules.dep": "".join(f"kernel/{name}.ko.zst: kernel/other.ko.zst\n" for name in modules),
        f"{folder}/modules.builtin": "".join(f"kernel/{name}.ko\n" for name in builtin),
    }
    return files if modinfo is None else {**files, f"{folder}/modules.builtin.modinfo": "\0".join(modinfo) + "\0"}


def states(rows):
    return {name: row["state"] for name, row in rows.items()}


def test_autoload_has_a_row_per_trigger_and_module(extract):
    aliases = """\
# Aliases extracted from modules themselves.
alias net-pf-33 rxrpc
alias net-pf-24 pppox
alias net-pf-24-proto-0 pppoe
alias net-pf-40 vsock_loopback
alias net-pf-40 hv-sock
alias fs-nfs nfs
alias fs-nfs4 nfs
alias pci:v00008086d* e1000
alias iso9660 isofs
"""
    rows = extract(AutoloadExtractor(), kernel(aliases))
    assert rows["net-pf rxrpc"] == {
        "trigger": "net-pf",
        "module": "rxrpc",
        "state": "loadable",
        "reach": "socket",
        "aliases": "net-pf-33",
    }
    assert rows["fs nfs"]["aliases"] == "fs-nfs fs-nfs4"
    assert rows["fs nfs"]["reach"] == "mount"
    # not the ones of a device, nor the other names of a module
    assert sorted(rows) == [
        "fs nfs",
        "net-pf hv_sock",
        "net-pf pppoe",
        "net-pf pppox",
        "net-pf rxrpc",
        "net-pf vsock_loopback",
    ]


def test_a_renamed_module_is_the_same_row(extract):
    before = extract(AutoloadExtractor(), kernel("alias net-pf-33 af-rxrpc\n"))
    after = extract(AutoloadExtractor(), kernel("alias net-pf-33 rxrpc\n"))
    assert before["net-pf rxrpc"] == {**after["net-pf rxrpc"], "module": "af_rxrpc"}


def test_modprobe_can_block_a_module(extract):
    aliases = "".join(
        f"alias {alias} {module}\n"
        for alias, module in (
            ("net-pf-9", "x25"),
            ("net-pf-3", "ax25"),
            ("net-pf-21", "rds"),
            ("net-pf-30", "tipc"),
            ("net-pf-2-proto-132", "sctp"),
            ("net-pf-10-proto-132", "sctp"),
            ("nf-logger-2-0", "nf_log_syslog"),
            ("fs-ufs", "ufs"),
            ("fs-hfs", "hfs"),
        )
    )
    rules = """\
alias net-pf-9 off
install net-pf-3 /bin/true
install rds /bin/false
blacklist tipc
alias net-pf-2-proto-132 off
blacklist nf-log-syslog
install ufs /sbin/modprobe --ignore-install ufs
options hfs a=1
"""
    rows = extract(AutoloadExtractor(), {**kernel(aliases), "/etc/modprobe.d/a.conf": rules})
    assert states(rows) == {
        "net-pf x25": "blocked",
        "net-pf ax25": "blocked",
        "net-pf rds": "blocked",
        "net-pf tipc": "blocked",
        # the other alias still loads it
        "net-pf sctp": "loadable",
        "nf-logger nf_log_syslog": "blocked",
        "fs ufs": "loadable",
        "fs hfs": "loadable",
    }
    assert rows["net-pf x25"]["blocked_by"] == "alias net-pf-9 (/etc/modprobe.d/a.conf)"
    assert "blocked_by" not in rows["net-pf sctp"]


def test_a_file_of_etc_replaces_the_one_of_the_distribution(extract):
    files = kernel("alias net-pf-9 x25\nalias net-pf-21 rds\n")
    files["/usr/lib/modprobe.d/a.conf"] = "blacklist x25\n"
    files["/usr/lib/modprobe.d/b.conf"] = "blacklist rds\n"
    # a symlink to nothing
    files["/etc/modprobe.d/a.conf"] = "/dev/null"
    assert states(extract(AutoloadExtractor(), files)) == {"net-pf x25": "loadable", "net-pf rds": "blocked"}


def test_a_distribution_can_add_an_alias(extract):
    files = kernel("alias char-major-10-1 psaux\n", modules=("drivers/pf", "drivers/psaux", "drivers/new"))
    files["/lib/modprobe.d/a.conf"] = (
        "alias block-major-47 pf\nalias block-major-45 not-in-this-kernel\nalias char-major-10-* new\n"
    )
    assert states(extract(AutoloadExtractor(), files)) == {
        "block-major pf": "loadable",
        "char-major psaux": "blocked",
        "char-major new": "loadable",
    }


def test_af_alg_loads_a_module_by_its_name(extract):
    files = kernel("alias net-pf-38 af_alg\n", modules=("crypto/af_alg", "crypto/algif_aead", "crypto/algif_hash"))
    # the kernel does not ask modprobe to look at the blacklist for a name
    files["/etc/modprobe.d/a.conf"] = "blacklist algif_hash\ninstall algif_aead /bin/false\n"
    rows = extract(AutoloadExtractor(), files)
    assert states(rows) == {
        "net-pf af_alg": "loadable",
        "algif algif_aead": "blocked",
        "algif algif_hash": "loadable",
    }
    assert rows["algif algif_aead"]["aliases"] == "algif-aead"
    assert {row["reach"] for row in rows.values()} == {"socket"}


def test_nothing_blocks_what_is_built_in(extract):
    builtin = ("crypto/af_alg", "crypto/algif_hash", "net/unix/unix", "lib/other")
    modinfo = ("af_alg.alias=net-pf-38", "af_alg.license=GPL", "algif_hash.license=GPL", "ext4.alias=fs-ext4")
    files = {**kernel(builtin=builtin, modinfo=modinfo), "/etc/modprobe.d/a.conf": "install af_alg /bin/false\n"}
    rows = extract(AutoloadExtractor(), files)
    assert states(rows) == dict.fromkeys(("net-pf af_alg", "algif algif_hash", "fs ext4"), "builtin")
    # an old kernel only has the names
    rows = extract(AutoloadExtractor(), kernel(builtin=builtin, folder="/lib/modules/3.10.0"))
    assert states(rows) == dict.fromkeys(("net-pf af_alg", "algif algif_hash", "net-pf unix"), "builtin")


def test_the_newest_kernel_is_the_one_that_counts(extract):
    files = {}
    for version, module in (("5.9.0-9", "old"), ("5.10.0-10", "new"), ("5.10.0-9", "older")):
        files |= kernel(f"alias net-pf-1 {module}\n", folder=f"/lib/modules/{version}")
    # what an uninstalled kernel leaves
    files["/lib/modules/6.1.0-1/modules.builtin"] = "kernel/net/unix/unix.ko\n"
    assert list(extract(AutoloadExtractor(), files)) == ["net-pf new"]


def test_a_system_without_a_kernel_or_a_bus_has_no_row(extract):
    assert extract(AutoloadExtractor(), {"/etc/modprobe.d/a.conf": "blacklist a\n"}) == {}
    activation = "[D-BUS Service]\nName=org.a\nUser=root\n"
    assert extract(BusExtractor(), {"/usr/share/dbus-1/system-services/org.a.service": activation}) == {}


UNITS = "/usr/lib/systemd/system"


def test_services_leaves_out_what_is_not_one(extract):
    unit = "[Service]\nExecStart=/bin/a\n"
    files = {
        f"{UNITS}/a.service": unit,
        f"{UNITS}/masked.service": unit,
        "/etc/systemd/system/masked.service": "/dev/null",
        f"{UNITS}/empty.service": "",
        f"{UNITS}/dbus-org.a.service": "a.service",
        "/etc/systemd/system/alias.service": "/lib/systemd/system/a.service",
        # enabled by a link to itself
        "/etc/systemd/system/b.service": f"{UNITS}/b.service",
        f"{UNITS}/b.service": unit,
        f"{UNITS}/elsewhere.service": "../../dracut/elsewhere.service",
        f"{UNITS}/broken.service": "[Service\nUser=a\n",
        f"{UNITS}/template@.service": unit,
    }
    assert extract(ServicesExtractor(), files) == {
        name: {"service": name, "user": "root"} for name in ("a.service", "b.service", "template@.service")
    }


def test_a_service_has_the_directives_of_its_drop_ins(extract):
    files = {
        f"{UNITS}/foo-bar.service": """\
[Service]
User=foo
ProtectSystem=true
PrivateTmp=1
ReadOnlyDirectories=/a
CapabilityBoundingSet=CAP_A
CapabilityBoundingSet=CAP_B CAP_C
SystemCallFilter=@a
NoNewPrivileges=yes
[Install]
Alias=other.service
""",
        # by name, whatever the folder is
        f"{UNITS}/foo-bar.service.d/20.conf": "[Service]\nProtectSystem=strict\nSystemCallFilter=\n",
        "/etc/systemd/system/foo-bar.service.d/10.conf": "[Service]\nProtectSystem=full\nReadOnlyPaths=/b\n",
        # the same name: the one of /etc, then the one of the most specific folder
        f"{UNITS}/foo-bar.service.d/10.conf": "[Service]\nUser=wrong\n",
        f"{UNITS}/foo-.service.d/10.conf": "[Service]\nUser=wrong\n",
        f"{UNITS}/foo-.service.d/30.conf": "[Service]\nPrivateTmp=\n",
        f"{UNITS}/service.d/40.conf": "[Service]\nUMask=0077\n[Unit]\nProtectHome=yes\n",
        f"{UNITS}/foo.service.d/50.conf": "[Service]\nUser=wrong\n",
    }
    assert extract(ServicesExtractor(), files) == {
        "foo-bar.service": {
            "service": "foo-bar.service",
            "user": "foo",
            "ProtectSystem": "strict",
            "ReadOnlyPaths": "/a /b",
            "CapabilityBoundingSet": "CAP_A CAP_B CAP_C",
            "NoNewPrivileges": "yes",
            "UMask": "0077",
        }
    }


def test_who_runs_a_service(extract):
    users = {"": "root", "User=0": "root", "DynamicUser=yes": "dynamic", "User=a\nDynamicUser=yes": "a"}
    files = {f"{UNITS}/{i}.service": f"[Service]\n{text}\n" for i, text in enumerate(users)}
    assert [row["user"] for row in extract(ServicesExtractor(), files).values()] == list(users.values())


BUS = "/usr/share/dbus-1"
MAIN = """\
<busconfig>
  <include ignore_missing="yes">/etc/dbus-1/system.conf</include>
  <policy context="default">
    <allow user="*"/><deny own="*"/><deny send_type="method_call"/>
    <allow send_type="signal"/><allow receive_type="method_call"/>
    <allow send_destination="org.freedesktop.DBus"/>
  </policy>
  <includedir>system.d</includedir>
  <includedir>/etc/dbus-1/system.d</includedir>
</busconfig>
"""


def policy(name, rules="", owner="user='root'"):
    return f"""<busconfig><policy {owner}><allow own="{name}"/><allow send_destination="{name}"/></policy>
        <policy context="default">{rules}</policy></busconfig>"""


@pytest.mark.parametrize(
    "rules, expected",
    [
        ("", "none"),
        ("<allow send_destination='org.a'/>", "all"),
        ("<allow send_destination='org.a' send_type='method_call'/>", "all"),
        ("<allow send_destination='org.a' send_interface='org.a.Get'/>", "some"),
        ("<allow send_destination='org.a'/><deny send_destination='org.a' send_member='Set'/>", "some"),
        ("<allow send_destination='org.a' send_member='Get'/><deny send_destination='org.a'/>", "none"),
        ("<deny send_destination='org.a' send_member='Set'/>", "none"),
        ("<allow send_destination_prefix='org'/>", "all"),
        ("<allow send_interface='org.a'/>", "some"),
        # about something else
        ("<allow send_interface='org.other'/>", "none"),
        ("<allow send_destination='org.a.b'/>", "none"),
        ("<allow send_destination='org.a' send_type='signal'/>", "none"),
        ("<allow receive_sender='org.a'/>", "none"),
        ("<allow send_destination='org.a'/><deny eavesdrop='true' send_destination='org.a'/>", "all"),
    ],
)
def test_who_can_call_a_bus_name(extract, rules, expected):
    files = {f"{BUS}/system.conf": MAIN, f"{BUS}/system.d/org.a.conf": policy("org.a", rules)}
    assert extract(BusExtractor(), files) == {
        "org.a": {"bus_name": "org.a", "user": "root", "activatable": 0, "any_user": expected}
    }


def test_the_policies_of_all_the_files_are_one(extract):
    everyone = "<allow send_destination='org.a'/>"
    nobody = "<deny send_destination='org.a'/>"
    files = {
        f"{BUS}/system.conf": MAIN,
        # before the rules of the main file
        "/etc/dbus-1/system.conf": policy("org.b", "<allow send_destination='org.b'/>"),
        f"{BUS}/system.d/z.conf": policy("org.a", everyone),
        "/etc/dbus-1/system.d/a.conf": policy("org.a", nobody, "group='lp'"),
        # not read
        "/etc/dbus-1/system-local.conf": policy("org.c"),
        f"{BUS}/system.d/link.conf": "../z.conf",
    }
    rows = extract(BusExtractor(), files)
    assert {name: row["any_user"] for name, row in rows.items()} == {"org.a": "none", "org.b": "none"}
    assert rows["org.a"]["user"] == "group lp, root"
    # a mandatory policy is read last, wherever it is
    files[f"{BUS}/system.d/a.conf"] = f"<busconfig><policy context='mandatory'>{everyone}</policy></busconfig>"
    assert extract(BusExtractor(), files)["org.a"]["any_user"] == "all"
    # the rules about a user, or about who is at the console, are not for any user
    for context in ("user='bob'", "group='adm'", "at_console='true'"):
        files[f"{BUS}/system.d/a.conf"] = f"<busconfig><policy {context}>{everyone}</policy></busconfig>"
        assert extract(BusExtractor(), files)["org.a"]["any_user"] == "none"


def test_who_runs_what_the_bus_starts(extract):
    def service(name, more=""):
        return f"[D-BUS Service]\nName={name}\nExec=/bin/false\nUser=root\n{more}"

    files = {
        f"{BUS}/system.conf": MAIN,
        f"{BUS}/system.d/a.conf": policy("org.alone"),
        f"{BUS}/system-services/org.alone.service": service("org.alone"),
        f"{BUS}/system-services/org.unit.service": service("org.unit", "SystemdService=dbus-org.unit.service"),
        f"{BUS}/system-services/org.off.service": service("org.off", "SystemdService=dbus-org.off.service"),
        f"{BUS}/system-services/broken.service": "../elsewhere",
        "/etc/systemd/system/dbus-org.unit.service": f"{UNITS}/unit.service",
        f"{UNITS}/unit.service": "[Service]\nUser=unit\n",
        # not enabled
        f"{UNITS}/off.service": "[Service]\nUser=off\n[Install]\nAlias=dbus-org.off.service\n",
    }
    rows = extract(BusExtractor(), files)
    assert {name: row["user"] for name, row in rows.items()} == {
        "org.alone": "root",
        "org.unit": "unit",
        "org.off": "off",
    }
    assert {row["activatable"] for row in rows.values()} == {1}


def test_sudo_rules():
    text = """\
# User_Alias	ADMINS = a, b
User_Alias ADMINS = a, b
#includedir /etc/sudoers.d
@includedir /etc/sudoers.d
root	ALL=(ALL:ALL) ALL
ALL   ALL=(ALL) ALL   # WARNING! Only use this together with 'Defaults targetpw'!
debian ALL = NOPASSWD: ALL
%wheel, #1000 host = (www, db : web) /bin/a, NOPASSWD: /bin/b -x, \\
    PASSWD: /bin/c
not a rule
"""
    rules = {item.name: dict(item.props) for item in parse_sudoers(text)}
    everything = {"host": "ALL", "command": "ALL"}
    assert rules == {
        "root ALL=(ALL:ALL) ALL": {"who": "root", "runas": "ALL:ALL", "nopasswd": 0, **everything},
        "ALL ALL=(ALL) ALL": {"who": "ALL", "runas": "ALL", "nopasswd": 0, **everything},
        "debian ALL=(root) NOPASSWD: ALL": {"who": "debian", "runas": "root", "nopasswd": 1, **everything},
        **{
            f"%wheel,#1000 host=(www,db:web) {'NOPASSWD: ' * nopasswd}{command}": {
                "who": "%wheel,#1000",
                "host": "host",
                "runas": "www,db:web",
                "nopasswd": nopasswd,
                "command": command,
            }
            for command, nopasswd in (("/bin/a", 0), ("/bin/b -x", 1), ("/bin/c", 0))
        },
    }


def test_sudo_defaults():
    text = """\
Defaults targetpw   # ask for the password of root
Defaults    !visiblepw, env_keep += "A, B"
Defaults:root secure_path = /bin
Defaults!/usr/sbin/visudo env_reset
"""
    assert [(item.kind, item.name, dict(item.props)) for item in parse_sudoers(text)] == [
        ("SudoDefault", f"Defaults{scope} {setting}", {**({"scope": scope} if scope else {}), "setting": setting})
        for scope, setting in (
            ("", "targetpw"),
            ("", "!visiblepw"),
            ("", 'env_keep+="A, B"'),
            (":root", "secure_path=/bin"),
            ("!/usr/sbin/visudo", "env_reset"),
        )
    ]


@pytest.mark.parametrize("name, count", [("90-cloud", 1), ("a.rpmsave", 0), ("a~", 0)])
def test_sudo_ignores_backups(tmp_path, name, count):
    (tmp_path / name).write_text("a ALL=(ALL) ALL\n")
    path = PurePosixPath("/etc/sudoers.d", name)
    assert SudoExtractor().select.matches(path)
    assert len(list(SudoExtractor().extract(FileSource(tmp_path / name, path)))) == count

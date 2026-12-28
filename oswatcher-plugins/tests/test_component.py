"""Manifests of components, written here: no file of Microsoft"""

import shutil
import subprocess
from pathlib import PurePosixPath

import pytest
from neogit.resource import Node, Unavailable, rows

from plugins.plugins.component import ComponentExtractor
from tests.golden import FileSource, extract_lines

PATH = "/Windows/WinSxS/Manifests/amd64_toy_0123456789abcdef_10.0.1.2_none_0123456789abcdef.manifest"
SDDL = "O:BAG:BAD:(A;;GA;;;BA)"


def hash_of(digest, algorithm="sha256"):
    return f"""
    <asmv2:hash xmlns:asmv2="urn:schemas-microsoft-com:asm.v2" xmlns:dsig="http://www.w3.org/2000/09/xmldsig#">
      <dsig:Transforms><dsig:Transform Algorithm="urn:schemas-microsoft-com:HashTransforms.Identity"/></dsig:Transforms>
      <dsig:DigestMethod Algorithm="http://www.w3.org/2000/09/xmldsig#{algorithm}" />
      <dsig:DigestValue>{digest}</dsig:DigestValue>
    </asmv2:hash>"""


def assembly(content="", name="Toy", architecture="amd64", version="10.0.1.2"):
    return f"""<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v3" manifestVersion="1.0">
  <assemblyIdentity name="{name}" version="{version}" processorArchitecture="{architecture}" language="neutral"
    buildType="release" publicKeyToken="0123456789abcdef" versionScope="nonSxS" />
  {content}
</assembly>""".encode()


def registry(*keys):
    return f"<registryKeys>{''.join(keys)}</registryKeys>"


def key(name, values="", attributes=""):
    return f'<registryKey keyName="{name}" {attributes}>{values}</registryKey>'


def value(name, data, kind="REG_SZ", attributes=""):
    return f'<registryValue name="{name}" valueType="{kind}" value="{data}" {attributes} />'


@pytest.fixture
def extract(tmp_path):
    def run(data, path=PATH):
        file = tmp_path / "file"
        file.write_bytes(data)
        extractor = ComponentExtractor()
        # what neogit checks when it stores the items
        extract_lines(extractor, file, path)
        (component,) = extractor.extract(FileSource(file, PurePosixPath(path)))
        return component.props, list(component.children)

    return run


@pytest.fixture
def dictionary(tmp_path, monkeypatch):
    file = tmp_path / "dictionary"
    monkeypatch.setattr("plugins.plugins.component.settings", {"MANIFEST_DICTIONARY": str(file)})
    return file


def names(children, kind):
    return [child.name for child in children if child.kind == kind]


@pytest.mark.parametrize(
    "path, selected",
    [
        (PATH, True),
        ("/WINDOWS/winsxs/manifests/x86_Toy.Manifest", True),
        ("/Windows/WinSxS/Backup/amd64_toy.manifest", False),
        ("/Windows/WinSxS/Manifests/amd64_toy.cat", False),
    ],
)
def test_selection(path, selected):
    assert ComponentExtractor.select.matches(PurePosixPath(path)) is selected


def test_component_without_anything(extract):
    props, children = extract(assembly("<dependency><dependentAssembly /></dependency><deployment />"))
    assert props == {
        "name": "Toy",
        "version": "10.0.1.2",
        "architecture": "amd64",
        "language": "neutral",
        "public_key_token": "0123456789abcdef",
        "version_scope": "nonSxS",
    }
    assert children == []


def test_files(extract):
    _, children = extract(
        assembly(
            rf"""
            <file name="toy.dll" destinationPath="$(runtime.system32)\" sourceName="other.dll" importPath="$(build.x)\">
              <link destination="$(runtime.windows)\Boot\EFI\toy.dll" />
              <securityDescriptor name="FILE_SDDL" />{hash_of("AAEC")}
            </file>
            <file name="store.log" destinationPath="$(runtime.programFiles)\\Toy" destinationName="toy.log">
              {hash_of("/w==", "sha384")}
            </file>
            <file name="only-in-winsxs.dll">{hash_of("/w==")}</file>
            """
        )
    )
    digest = {"digest": "000102", "algorithm": "sha256"}
    assert {child.name: child.props for child in children} == {
        "/Windows/System32/toy.dll": {
            "name": "toy.dll",
            "path": "/Windows/System32/toy.dll",
            "descriptor": "FILE_SDDL",
            **digest,
        },
        "/Windows/Boot/EFI/toy.dll": {
            "name": "toy.dll",
            "path": "/Windows/Boot/EFI/toy.dll",
            "descriptor": "FILE_SDDL",
            **digest,
        },
        "/Program Files/Toy/toy.log": {
            "name": "store.log",
            "path": "/Program Files/Toy/toy.log",
            "digest": "ff",
            "algorithm": "sha384",
        },
        "only-in-winsxs.dll": {"name": "only-in-winsxs.dll", "digest": "ff", "algorithm": "sha256"},
    }


@pytest.mark.parametrize(
    "architecture, declared, path",
    [
        ("amd64", r"$(runtime.system32)\Drivers\\", "/Windows/System32/Drivers/toy"),
        ("msil", r"$(runtime.system32)", "/Windows/System32/toy"),
        ("wow64", r"$(Runtime.System32)\en-US", "/Windows/SysWOW64/en-US/toy"),
        ("x86", r"$(runtime.programFiles)\Toy", "/Program Files (x86)/Toy/toy"),
        ("x86", r"$(runtime.windows)\Fonts", "/Windows/Fonts/toy"),
        ("x86", r"$(runtime.system32)\DriverStore\Toy", "/Windows/System32/DriverStore/Toy/toy"),
        ("amd64", r"$(runtime.bootDrive)\sources", "/sources/toy"),
        ("amd64", r"$(runtime.new)\Toy", "$(runtime.new)/Toy/toy"),
    ],
)
def test_path_on_a_64_bit_system(extract, architecture, declared, path):
    _, (file,) = extract(assembly(f'<file name="toy" destinationPath="{declared}" />', architecture=architecture))
    assert file.props["path"] == path


def test_registry(extract):
    _, children = extract(
        assembly(
            registry(
                key(
                    r"HKEY_LOCAL_MACHINE\Toy",
                    value("", "Toy")
                    + value("Start", "0x00000004", "REG_DWORD", 'owner="true"')
                    + value("Empty", "")
                    + '<securityDescriptor name="KEY_SDDL" />',
                    'owner="false"',
                ),
                # twice the same key
                key(r"HKEY_LOCAL_MACHINE\Toy", value("Start", "a" * 300)),
            )
        )
    )
    first, second = children
    assert (first.kind, first.name) == ("ComponentKey", r"HKEY_LOCAL_MACHINE\Toy")
    assert first.props == {"key": r"HKEY_LOCAL_MACHINE\Toy", "owner": 0, "descriptor": "KEY_SDDL"}
    assert (second.name, second.props) == (r"HKEY_LOCAL_MACHINE\Toy#2", {"key": r"HKEY_LOCAL_MACHINE\Toy"})


def test_registry_values(extract):
    data = value("", "Toy") + value("Start", "0x4", "REG_DWORD", 'owner="true"') + value("Empty", "")
    _, (item,) = extract(assembly(registry(key("HKEY_LOCAL_MACHINE\\Toy", data))))
    assert {child.name: child.props for child in item.children} == {
        "(default)": {"type": "REG_SZ", "value": "Toy"},
        "Start": {"name": "Start", "type": "REG_DWORD", "value": "0x4", "owner": 1},
        "Empty": {"name": "Empty", "type": "REG_SZ", "value": ""},
    }


def test_descriptors(extract):
    definition = f'<securityDescriptorDefinition name="FILE_SDDL" sddl="{SDDL}" operationHint="replace" />'
    path = "security", "accessControl", "securityDescriptorDefinitions"
    start, end = "".join(f"<{tag}>" for tag in path), "".join(f"</{tag}>" for tag in reversed(path))
    _, (item,) = extract(assembly(f"<trustInfo>{start}{definition}{end}</trustInfo>"))
    assert (item.kind, item.name) == ("ComponentDescriptor", "FILE_SDDL")
    assert item.props == {"name": "FILE_SDDL", "sddl": SDDL}


def test_manifest_of_windows_xp(extract):
    """The first version of the format, here with a prefix for its namespace"""
    props, (file,) = extract(
        b"\xef\xbb\xbf"
        b"""<v1:assembly xmlns:v1="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
          <v1:assemblyIdentity type="win32" name="Toy.Controls" version="6.0.0.0" processorArchitecture="x86" />
          <v1:file name="toy.dll" hash="00FF" hashalg="SHA1"><v1:windowClass>ToyButton</v1:windowClass></v1:file>
        </v1:assembly>"""
    )
    assert props == {"name": "Toy.Controls", "version": "6.0.0.0", "architecture": "x86", "type": "win32"}
    assert (file.name, file.props) == ("toy.dll", {"name": "toy.dll", "digest": "00ff", "algorithm": "sha1"})


def stored(tmp_path, data):
    """The nodes, by kind"""
    file = tmp_path / "stored"
    file.write_bytes(data)
    items = ComponentExtractor().extract(FileSource(file, PurePosixPath(PATH)))
    nodes = {}
    for row in rows(ComponentExtractor.manifest, "Blob", "", items):
        if isinstance(row, Node):
            nodes.setdefault(row.kind, set()).add(row.hash)
    return nodes


def test_what_is_one_node(tmp_path):
    def nodes(content=registry(key("A", value("Start", "4"))), **identity):
        return stored(tmp_path, assembly(content, **identity))

    toy = nodes()
    assert nodes() == toy
    # another version of the component, with the same content
    update = nodes(version="10.0.1.3")
    assert update["ComponentKey"] == toy["ComponentKey"]
    assert update["Component"].isdisjoint(toy["Component"])
    # nothing in it, but it is another component
    assert nodes("", name="Other")["Component"].isdisjoint(nodes("")["Component"])
    # the same value of another key, and the end of a long one, that is not stored
    long = [nodes(registry(key("A", value("Start", "4" * 300 + end))))["ComponentValue"] for end in "12"]
    other = nodes(registry(key("B", value("Start", "4"))))["ComponentValue"]
    assert len(set.union(toy["ComponentValue"], other, *long)) == 4


@pytest.mark.parametrize(
    "data",
    [
        assembly()[:-5],
        b"",
        b"<toy />",
        b'<assembly xmlns="urn:schemas-microsoft-com:asm.v3" />',
        b'<!DOCTYPE a [<!ENTITY e "e">]>' + assembly().partition(b"?>")[2],
    ],
    ids=["truncated", "empty", "not an assembly", "no identity", "entity"],
)
def test_malformed(extract, data):
    with pytest.raises(Unavailable):
        extract(data)


# Compressed manifests. An error is not Unavailable: the file must stay to do, and the commit partly analyzed


@pytest.fixture
def stub(tmp_path, monkeypatch, dictionary):
    """In place of msdelta: what is after the header, after the dictionary"""
    program = tmp_path / "bin" / "msdelta"
    program.parent.mkdir()
    program.write_text('#!/bin/sh\n[ "$1" = apply ] && cat "$2" && tail -c +5 "$3"\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent), prepend=":")
    return dictionary


def test_compressed(extract, stub):
    data = assembly('<file name="toy.dll" />')
    stub.write_bytes(data[:100])
    props, children = extract(b"DCM\x01" + data[100:])
    assert props["name"] == "Toy"
    assert names(children, "ComponentFile") == ["toy.dll"]


def test_wrong_dictionary(extract, stub):
    data = assembly()
    stub.write_bytes(data[1:100])
    with pytest.raises(ValueError, match="wrong dictionary"):
        extract(b"DCM\x01" + data[100:])


def test_missing_dictionary(extract, stub):
    with pytest.raises(ValueError, match="msdelta: .*dictionary"):
        extract(b"DCM\x01")


def test_no_dictionary_in_the_settings(extract, monkeypatch):
    monkeypatch.setattr("plugins.plugins.component.settings", {})
    with pytest.raises(RuntimeError, match="GPLUGINS_MANIFEST_DICTIONARY"):
        extract(b"DCM\x01")


def test_no_msdelta(extract, dictionary, monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(FileNotFoundError, match="msdelta not found"):
        extract(b"DCM\x01")


@pytest.mark.skipif(not shutil.which("msdelta"), reason="msdelta is not installed")
def test_real_delta(tmp_path, extract, dictionary):
    data = assembly('<file name="toy.dll" />')
    dictionary.write_bytes(assembly(name="Dictionary"))
    (tmp_path / "xml").write_bytes(data)
    subprocess.run(
        ["msdelta", "create", "--dcm", dictionary, tmp_path / "xml", "-o", tmp_path / "packed"],
        check=True,
    )
    props, children = extract((tmp_path / "packed").read_bytes())
    assert props["name"] == "Toy"
    assert names(children, "ComponentFile") == ["toy.dll"]

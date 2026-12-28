"""Extraction, run records and fsck on a real Neo4j"""
from hashlib import sha1
from pathlib import PurePosixPath

import pytest
from attrs import evolve

from neogit.resource import (
    FILESYSTEM,
    Edge,
    Item,
    Manifest,
    Prop,
    Select,
    Unavailable,
    register,
    store,
    stored_manifests,
)
from neogit.service import Neogit
from neogit.testing.corpus import build_corpus, export_cypher, load_cypher
from neogit.testing.ini import IniExtractor


@pytest.fixture
def neogit(clean_neo4j_db, fake_ts_object_storage):
    return Neogit(fake_ts_object_storage)


@pytest.fixture
def release(neogit, tmp_path):
    """A commit with two ini files, and another file with the content of the first one"""
    neogit.init()
    (tmp_path / "a.ini").write_text("[a]\nk = 1\n")
    (tmp_path / "b.INI").write_text("[b]\nk = 2\n")
    (tmp_path / "copy-of-a.ini").write_text("[a]\nk = 1\n")
    (tmp_path / "other").write_text("not selected")
    return neogit.commit("release", tmp_path)


class Spy(IniExtractor):
    """Records what it extracts, under any version"""

    def __init__(self, version: int = 1, error=None):
        self.manifest = evolve(IniExtractor.manifest, version=version)
        self.error = error
        self.paths = []

    def extract(self, src):
        self.paths.append(str(src.path))
        for item in super().extract(src):
            yield evolve(item, name=f"v{self.manifest.version}", children=self.sections(item.children))

    def sections(self, sections):
        yield from sections
        if self.error is not None:
            raise self.error


def query(neogit, text):
    with neogit._graph_driver.session() as session:
        return [tuple(record) for record in session.run(text)]


def records(neogit):
    return sorted(query(neogit, "MATCH (b:Blob) WHERE b.extracted_ini IS NOT NULL RETURN b.extracted_ini"))


def entry_points(neogit):
    return sorted(query(neogit, "MATCH (:Blob)-[r:HAS_INI]->(:IniFile) RETURN r.name"))


def test_init_stores_the_filesystem_manifest_once(neogit):
    neogit.init()
    neogit.init()
    assert stored_manifests(neogit._graph_driver) == [FILESYSTEM]


def test_manifest_is_updated(neogit):
    for version in (1, 2):
        register(neogit._graph_driver, Spy(version).manifest)
    assert [m.version for m in stored_manifests(neogit._graph_driver)] == [2]


def test_extraction(neogit, release):
    spy = Spy()
    report = neogit.extract(release, [spy])["ini"]
    # one blob is at two paths
    assert spy.paths == ["/a.ini", "/b.INI"]
    assert (report.extracted, report.skipped, report.unavailable, report.failed) == (2, 0, 0, {})
    assert (
        sorted(
            query(
                neogit,
                """
            MATCH (:Tree)-[file:HAS_CHILD_BLOB]->(:Blob {extracted_ini: 1})-[:HAS_INI]->(:IniFile)
                -[section:HAS_SECTION]->(:IniSection)-[key:HAS_KEY]->(k:IniKey)
            RETURN file.name, section.name, key.name, k.value
            """,
            )
        )
        == [("a.ini", "a", "k", "1"), ("b.INI", "b", "k", "2"), ("copy-of-a.ini", "a", "k", "1")]
    )


def test_recorded_blobs_are_skipped(neogit, release, tmp_path):
    neogit.extract(release, [Spy()])
    before = export_cypher(neogit._graph_driver)
    spy = Spy()
    assert neogit.extract(release, [spy])["ini"].skipped == 2
    assert spy.paths == []
    assert export_cypher(neogit._graph_driver) == before
    # a commit that shares a blob with the first one
    (tmp_path / "b.INI").write_text("[b]\nk = 3\n")
    assert neogit.extract(neogit.commit("update", tmp_path), [spy])["ini"].skipped == 1
    assert spy.paths == ["/b.INI"]


def test_forced_extraction_changes_nothing(neogit, release):
    neogit.extract(release, [Spy()])
    before = export_cypher(neogit._graph_driver)
    assert neogit.extract(release, [Spy()], force=True)["ini"].extracted == 2
    assert export_cypher(neogit._graph_driver) == before


def test_version_bump_extracts_the_stale_blobs(neogit, release, tmp_path):
    neogit.extract(release, [Spy()])
    (tmp_path / "b.INI").unlink()
    update = neogit.commit("update", tmp_path)
    spy = Spy(version=2)
    neogit.extract(update, [spy])
    assert spy.paths == ["/a.ini"]
    neogit.extract(release, [spy])
    assert spy.paths == ["/a.ini", "/b.INI"]
    assert records(neogit) == [(2,), (2,)]
    # the entry points of the previous version are gone
    assert entry_points(neogit) == [("v2",), ("v2",)]


def complete(neogit):
    """The run records of the roots, by commit"""
    return dict(query(neogit, "MATCH (c:Commit)-[:OWNS_FILESYSTEM]->(t:Tree) RETURN c.name, t.extracted_ini"))


def test_commit_is_complete_when_nothing_is_left_to_extract(neogit, release, tmp_path):
    neogit.extract(release, [Spy(error=OSError("disk full"))])
    assert complete(neogit) == {"release": None}
    neogit.extract(release, [Spy()])
    assert complete(neogit) == {"release": 1}
    # shares a file with the first commit, and nobody looked at the other one
    (tmp_path / "b.INI").write_text("[b]\nk = 3\n")
    update = neogit.commit("update", tmp_path)
    assert complete(neogit) == {"release": 1, "update": None}
    # what can never be had is not left to extract
    neogit.extract(update, [Spy(version=2, error=Unavailable())])
    assert complete(neogit) == {"release": 1, "update": 2}


def test_commit_without_mime_types_is_not_complete(neogit, release):
    by_type = Spy()
    by_type.select = Select(paths=("*.ini",), mime_types=("text/x-ini",))
    report = neogit.extract(release, [by_type])["ini"]
    assert (report.extracted, report.untyped) == (0, 4)
    assert complete(neogit) == {"release": None}
    # the same types, but for every file
    types = Mime()
    types.select = Select()
    assert neogit.extract(release, [by_type, types])["ini"].untyped == 0
    assert complete(neogit) == {"release": 1}


def test_file_known_by_its_hash_only(neogit, tmp_path):
    neogit.init()
    (tmp_path / "a.ini").write_text("[a]\nk = 1\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.ini").write_text("[b]\nk = 2\n")
    whole = neogit._resolve_tree_hash(neogit.commit("whole", tmp_path, branch_name="whole"))
    known = sha1(b"[b]\nk = 2\n").hexdigest()
    neogit._object_driver.delete_object(
        neogit._object_driver.get_object(neogit._object_driver.get_container("objects"), known)
    )

    (tmp_path / "sub" / "b.ini").write_text("")
    commit = neogit.commit("by hash", tmp_path, hashes={"sub/b.ini": known})
    # the tree is the one of the real files, and the placeholder is not stored
    assert neogit._resolve_tree_hash(commit) == whole
    assert not neogit.has_object(known) and not neogit.has_object(sha1(b"").hexdigest())
    by_type = Spy()
    by_type.select = Select(mime_types=("text/x-ini",))

    class ReadMime(Mime):
        select = Select()

        def extract(self, src):
            with src.local_path():
                yield from super().extract(src)

    types = ReadMime()
    reports = neogit.extract(commit, [by_type, types])
    # nothing is left to extract
    assert (reports["ini"].extracted, reports["ini"].untyped, reports["ini"].failed) == (1, 0, {})
    assert (reports["mime"].extracted, reports["mime"].unavailable) == (1, 1)
    assert complete(neogit) == {"whole": 1, "by hash": 1}

    # a commit that has the bytes
    (tmp_path / "sub" / "b.ini").write_text("[b]\nk = 2\n")
    (tmp_path / "c").touch()
    commit = neogit.commit("later", tmp_path)
    assert query(neogit, "MATCH (b:Blob) WHERE b.absent IS NOT NULL RETURN b.hash") == []
    assert neogit.extract(commit, [Spy()], retry_unavailable=True)["ini"].extracted == 1


def test_missing_bytes_of_a_file_that_was_committed_with_them(neogit, release):
    known = sha1(b"[b]\nk = 2\n").hexdigest()
    neogit._object_driver.delete_object(
        neogit._object_driver.get_object(neogit._object_driver.get_container("objects"), known)
    )
    # a failure to try again, such as the wrong storage
    assert list(neogit.extract(release, [Spy()])["ini"].failed) == [PurePosixPath("/b.INI")]


def test_hash_without_a_placeholder(neogit, tmp_path):
    with pytest.raises(ValueError, match="No placeholder"):
        neogit.commit("by hash", tmp_path, hashes={"a": "0" * 40})


def test_unavailable_is_recorded(neogit, release):
    report = neogit.extract(release, [Spy(error=Unavailable("no PDB"))])["ini"]
    assert (report.extracted, report.unavailable, report.failed) == (0, 2, {})
    assert records(neogit) == [(-1,), (-1,)]
    assert entry_points(neogit) == []

    assert neogit.extract(release, [Spy()])["ini"].skipped == 2
    assert neogit.extract(release, [Spy()], retry_unavailable=True)["ini"].extracted == 2
    assert records(neogit) == [(1,), (1,)]
    # only the unavailable ones are tried again
    assert neogit.extract(release, [Spy()], retry_unavailable=True)["ini"].skipped == 2


def test_version_bump_retries_the_unavailable_blobs(neogit, release):
    neogit.extract(release, [Spy(error=Unavailable())])
    assert neogit.extract(release, [Spy(version=2)])["ini"].extracted == 2


def test_interrupted_extraction_is_not_visible(neogit, release, monkeypatch):
    # write every row as soon as it is ready
    monkeypatch.setattr(store, "BATCH_SIZE", 1)
    report = neogit.extract(release, [Spy(error=OSError("disk full"))])["ini"]
    assert list(report.failed) == [PurePosixPath("/a.ini"), PurePosixPath("/b.INI")]
    assert query(neogit, "MATCH (n:IniSection) RETURN count(n)") == [(2,)]
    assert entry_points(neogit) == []
    assert records(neogit) == []

    assert neogit.extract(release, [Spy()])["ini"].extracted == 2
    assert entry_points(neogit) == [("v1",), ("v1",)]


def test_select_by_mime_type(neogit, release):
    query(
        neogit,
        "MATCH (:Tree)-[{name: 'b.INI'}]->(b:Blob) MERGE (m:MimeType {mime: 'text/x-ini'}) "
        "MERGE (b)-[:HAS_MIME_TYPE]->(m)",
    )
    spy = Spy()
    spy.select = Select(mime_types=("text/x-ini",))
    neogit.extract(release, [spy])
    assert spy.paths == ["/b.INI"]


class Mime:
    """Finds the MIME type of the ini files"""

    manifest = Manifest(
        "mime", 1, {"MimeType": {"mime": Prop("string")}}, edges=(Edge("Blob", "HAS_MIME_TYPE", "MimeType"),)
    )
    select = IniExtractor.select

    def extract(self, src):
        yield Item("MimeType", "mime", {"mime": "text/x-ini"})


def test_select_by_a_mime_type_found_in_the_same_run(neogit, release):
    spy = Spy()
    spy.select = Select(mime_types=("text/x-ini",))
    reports = neogit.extract(release, [spy, Mime()])
    assert reports["mime"].extracted == reports["ini"].extracted == 2


def test_unknown_commit_is_an_error(neogit, release):
    with pytest.raises(ValueError):
        neogit.extract("0" * 40, [Spy()])


def mismatches(neogit, **kwargs):
    return [result.kind for result in neogit.fsck(**kwargs) if result.mismatch]


def test_corpus_is_deterministic_and_loadable(neogit):
    commits = build_corpus(neogit)
    assert len(commits) == 5
    script = export_cypher(neogit._graph_driver)
    query(neogit, "MATCH (n) DETACH DELETE n")
    assert build_corpus(neogit) == commits
    assert export_cypher(neogit._graph_driver) == script

    query(neogit, "MATCH (n) DETACH DELETE n")
    for _ in range(2):
        load_cypher(neogit._graph_driver, script)
        assert export_cypher(neogit._graph_driver) == script
    assert {result.kind for result in neogit.fsck()} == {"Tree", "IniFile", "IniSection"}
    assert mismatches(neogit) == []


@pytest.mark.parametrize(
    "tampering, kind",
    [
        ("MATCH (:Tree)-[r:HAS_CHILD_BLOB {name: 'hostname'}]->() SET r.name = 'h0stname'", "Tree"),
        ("MATCH (:IniSection)-[r:HAS_KEY {name: 'theme'}]->() DELETE r", "IniSection"),
        ("MATCH (:IniSection)-[r:HAS_KEY {name: 'theme'}]->() REMOVE r.name", "IniSection"),
        ("MATCH (:IniFile)-[r:HAS_SECTION {name: 'ui'}]->(s) SET s.hash = 'tampered'", "IniFile"),
    ],
)
def test_fsck_finds_a_tampered_container(neogit, tampering, kind):
    build_corpus(neogit)
    query(neogit, tampering)
    assert kind in mismatches(neogit)
    assert kind in mismatches(neogit, kind=kind)


def test_fsck_limit(neogit):
    build_corpus(neogit)
    assert len(list(neogit.fsck(kind="Tree", limit=3))) == 3


def test_fsck_of_a_leaf_is_an_error(neogit):
    neogit.init()
    with pytest.raises(ValueError, match="Blob is not a container"):
        list(neogit.fsck(kind="Blob"))


def test_fsck_uses_the_hashers_of_the_installed_packages(neogit, monkeypatch):
    def hasher(props, content, children):
        return f"{props['value']}{''.join(sorted(c.name + c.props['value'] for c in children))}"

    ini = IniExtractor.manifest
    kinds = {**ini.kinds, "IniSection": ini.kinds["IniKey"]}
    manifest = Manifest("legacy", 1, kinds, ini.edges, hashers={"IniSection": hasher})
    section = Item("IniSection", "s", {"value": "v"}, children=[Item("IniKey", name, {"value": "1"}) for name in "ab"])
    neogit.init()
    query(neogit, "CREATE (:Blob {hash: 'blob'})")
    register(neogit._graph_driver, manifest)
    store.persist(neogit._graph_driver, manifest, "Blob", "blob", [Item("IniFile", "f", children=[section])])
    query(neogit, "CREATE (:IniSection {hash: 'x', value: 'y'})")

    assert [r.expected for r in neogit.fsck(kind="IniSection")] == [None, None]
    monkeypatch.setattr("neogit.service.neogit.installed_manifests", lambda: [manifest])
    assert {(r.hash, r.expected) for r in neogit.fsck(kind="IniSection")} == {("va1b1", "va1b1"), ("x", "y")}


class Total:
    """Reads all the ini files together"""

    select = Select(paths=("*.ini",))

    def __init__(self, version=1, error=None):
        self.manifest = Manifest(
            "total", version, {"Total": {"files": Prop("string")}}, (Edge("Tree", "HAS_TOTAL", "Total"),)
        )
        self.error = error
        self.calls = 0

    def extract_tree(self, files):
        self.calls += 1
        yield Item("Total", "total", {"files": " ".join(str(file.path) for file in files)})
        if self.error is not None:
            raise self.error


TOTALS = """
MATCH (c:Commit)-[:OWNS_FILESYSTEM]->(t:Tree) OPTIONAL MATCH (t)-[:HAS_TOTAL]->(n:Total)
RETURN c.name, t.extracted_total, n.files
"""


def test_a_tree_extractor_reads_all_its_files_once(neogit, release, tmp_path):
    # with another one, that has its own records
    total, spy = Total(), Spy()
    reports = neogit.extract(release, [total, spy])
    assert (reports["total"].extracted, reports["ini"].extracted) == (1, 2)
    # a file at two paths is there twice
    assert query(neogit, TOTALS) == [("release", 1, "/a.ini /b.INI /copy-of-a.ini")]
    assert query(neogit, "MATCH (b:Blob) WHERE b.extracted_total IS NOT NULL RETURN b") == []
    # another commit with the same tree
    same = neogit.commit("same", tmp_path)
    assert neogit.extract(same, [total])["total"].skipped == 1
    assert total.calls == 1
    neogit.extract(same, [Total(version=2)])
    assert {record for _, record, _ in query(neogit, TOTALS)} == {2}


def test_a_tree_extractor_that_fails_leaves_the_commit_incomplete(neogit, release):
    report = neogit.extract(release, [Total(error=OSError("disk full"))])["total"]
    assert list(report.failed) == [PurePosixPath("/")] and not report.complete
    assert query(neogit, TOTALS) == [("release", None, None)]
    # what can never be had is recorded, and is not the version that the readers count
    unavailable = Total(error=Unavailable())
    neogit.extract(release, [unavailable])
    neogit.extract(release, [unavailable])
    assert query(neogit, TOTALS) == [("release", -1, None)]
    assert unavailable.calls == 1
    neogit.extract(release, [Total()], retry_unavailable=True)
    assert query(neogit, TOTALS)[0][1] == 1


def test_an_extractor_reads_what_its_manifest_says(neogit, release):
    on_blob, by_type = Total(), Total()
    on_blob.manifest = Spy().manifest
    by_type.select = Select(mime_types=("text/plain",))
    for extractor in (on_blob, by_type):
        with pytest.raises(ValueError):
            neogit.extract(release, [extractor])


def test_attach_stores_a_resource_of_the_root_tree_once(neogit, tmp_path):
    manifest = Manifest(
        "owners", 1, {"Owner": {"uid": Prop("int")}}, (Edge("Tree", "HAS_OWNER", "Owner", "table", "Owners"),)
    )
    neogit.init()
    (tmp_path / "file").touch()
    first, second = neogit.commit("first", tmp_path), neogit.commit("second", tmp_path)
    assert not neogit.is_attached(first, manifest)
    neogit.attach(first, manifest, [Item("Owner", "/file", {"uid": 1})])
    # the same files: same Tree
    neogit.attach(second, manifest, iter(lambda: pytest.fail("the items are read"), None))
    found = "MATCH (:Commit)-[:OWNS_FILESYSTEM]->(t:Tree)-[r:HAS_OWNER]->(o:Owner) RETURN DISTINCT r.name, o.uid"
    assert query(neogit, found) == [("/file", 1)]
    assert neogit.is_attached(first, manifest) and neogit.is_attached(second, manifest)
    # a new version replaces them
    assert not neogit.is_attached(first, evolve(manifest, version=2))
    neogit.attach(second, evolve(manifest, version=2), [Item("Owner", "/file", {"uid": 2})])
    assert query(neogit, found) == [("/file", 2)]
    assert mismatches(neogit) == []


def test_fsck_checks_what_a_previous_version_stored(neogit, tmp_path):
    def boxes(version, prop):
        edges = (Edge("Tree", "HAS_BOX", "Box", "tree", "Boxes"), Edge("Box", "HAS_TOY", "Toy"))
        return Manifest("boxes", version, {"Box": {prop: Prop("int")}, "Toy": {}}, edges)

    neogit.init()
    (tmp_path / "file").touch()
    commit = neogit.commit("commit", tmp_path)
    for version, prop in ((1, "size"), (2, "width")):
        items = [Item("Box", "box", {prop: 1}, children=[Item("Toy", "toy")])]
        neogit.attach(commit, boxes(version, prop), items)
    assert query(neogit, "MATCH (b:Box) RETURN count(b)") == [(2,)]
    assert mismatches(neogit) == []
    query(neogit, "MATCH (b:Box {size: 1}) SET b.size = 2")
    assert mismatches(neogit) == ["Box"]

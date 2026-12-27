# Embed neogit as a library

Neogit's CLI is a thin shell over a Python API you can call directly. This is how downstream projects build on top of the same graph.

## Install

Add neogit to your `pyproject.toml`:

```toml
[tool.poetry.dependencies]
neogit = "^0.14.0"
```

If you want to try it before editing `pyproject.toml`, install it directly:

```bash
pip install neogit
```

## Take a snapshot from Python

```python
from pathlib import Path
from neogit.service import Neogit

git = Neogit()
git.init()                                            # idempotent
commit_hash = git.commit("snapshot-1", Path("/path/to/capture"))
```

`Neogit()` reads its Neo4j and object-storage settings from the same configuration system as the CLI — environment variables prefixed with `NEOGIT_` and TOML files under `neogit/config/`. See [Reference / Configuration](../reference/configuration.md).

## Work with the graph directly

The Neo4j models are [neomodel](https://neomodel.readthedocs.io/) `StructuredNode` classes:

```python
from neogit.model.neo import Commit, Branch

master = Branch.nodes.get(name="master")
head = master.tracks.single()
for c in Commit.nodes.all():
    print(c.hash, c.name)
```

You can run arbitrary Cypher via the service helper. It retries deadlocked
transactions with exponential backoff, and (unlike `neomodel.db.cypher_query`)
its `params` argument is **required** — pass an empty dict for parameter-less
queries:

```python
from neogit.service.neogit import cypher_query_with_backoff

rows, _ = cypher_query_with_backoff(
    "MATCH (b:Blob) RETURN b.sha1sum AS hash LIMIT 5",
    {},
)

# Parameterised:
rows, _ = cypher_query_with_backoff(
    "MATCH (c:Commit {name: $name}) RETURN c",
    {"name": "snap-1"},
)
```

## Attach your own nodes

An *extractor* turns a file into a tree of items (the sections and keys of an INI file, the keys and values of a registry hive). It declares the kinds of nodes it yields in a manifest, and has no database access:

```python
from neogit.resource import Edge, Item, Manifest, Prop, Select


class HostsExtractor:
    manifest = Manifest(
        name="hosts",
        version=1,
        kinds={"HostsFile": {}, "HostsEntry": {"address": Prop("string")}},
        edges=(
            Edge("Blob", "HAS_HOSTS", "HostsFile", display="tree", title="Hosts"),
            Edge("HostsFile", "HAS_ENTRY", "HostsEntry"),
        ),
    )
    select = Select(paths=("/etc/hosts", "/Windows/System32/drivers/etc/hosts"))

    def extract(self, src):
        with src.local_path() as path:
            lines = [line.split() for line in path.read_text().splitlines() if line.strip()]
        yield Item("HostsFile", "hosts", children=[Item("HostsEntry", name, {"address": ip}) for ip, name in lines])


report = git.extract(commit_hash, [HostsExtractor()])["hosts"]
print(report.extracted, report.skipped, report.unavailable, report.failed)
```

neogit hashes the items, stores them, and records the version on each blob, so a file shared by several commits is extracted once. Increase `version` to extract again.

- `children` can be a generator. It is read as the rows are written, so a huge tree does not have to fit in memory.
- Raise `neogit.resource.Unavailable` when the extraction can never work. The blob is not tried again, unless you pass `retry_unavailable=True`. After any other exception it is in `report.failed`, and the next run tries it again.
- Kinds are hashed with SHA-256. To use another function, set `Manifest.hashers`, and publish your manifests in the `neogit.manifests` entry point group, so that `neogit fsck` can find it:

```toml
[tool.poetry.plugins."neogit.manifests"]
my-package = "my_package.manifests:MANIFESTS"   # an iterable of Manifest
```

## Reuse the test fixtures

If your library uses neogit, you can reuse its pytest fixtures:

```python
# conftest.py
from neogit.testing.fixtures import *  # noqa: F401, F403
```

This gives you `neogit`, `neogit_init`, `clean_neo4j_db`, parameterized object-storage fixtures, and more. See `neogit/testing/fixtures.py` for the full list.

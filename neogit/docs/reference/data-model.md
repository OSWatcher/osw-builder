# Data model reference

All persistent state lives in two places: a Neo4j graph (structure and metadata) and an object store (file bytes, addressed by SHA-1).

## Graph nodes

| Label | Module | Key properties | Purpose |
|---|---|---|---|
| `Branch` | `neogit.model.neo` | `name` | Named pointer to a commit |
| `Commit` | `neogit.model.neo` | `hash`, `sha1sum`, `name`, `date`, `description` | A snapshot |
| `Tree` | `neogit.model.merkle` | `hash`, `sha1sum` | A directory in the Merkle tree |
| `Blob` | `neogit.model.merkle` | `hash`, `sha1sum` | A file content reference |
| `Manifest` | `neogit.resource` | `name`, `version`, `json` | Describes the kinds of nodes and relationships of a resource |

`hash` is the Merkle hash of the node; `sha1sum` is the SHA-1 of the content (for `Blob`) or of the canonical serialization (for `Tree` / `Commit`).

## Relationships

```
Branch --[TRACKS_COMMIT]--> Commit
Commit --[HAS_PREVIOUS]--> Commit          (commit history)
Commit --[OWNS_FILESYSTEM]--> Tree         (the root directory)
Tree   --[HAS_CHILD_TREE {name}]--> Tree   (subdirectories)
Tree   --[HAS_CHILD_BLOB {name}]--> Blob   (files)
```

Edge properties (`name`) carry the path component, so the same `Tree` or `Blob` can appear under different names in different parents — that's the whole point of content addressing.

## Extracted resources

An extractor attaches its nodes below a `Blob`, or below the root `Tree` of a commit if it reads several files (`TreeExtractor`), as `Neogit.attach` does. Their labels, properties and relationship types are in its `Manifest`; the relationships all have a `name`. An entry point (a relationship from a kind of another manifest) without `display` and `title` is an attribute of the node, not a resource to browse. neogit stores the `filesystem` manifest itself, which describes `Tree` and `Blob`.

`extracted_<manifest name>`, on the `Blob` or the `Tree`, tells what was extracted: the version of the manifest, or its opposite (`-1`) if that version found out that it cannot extract this file. Without the property, the file was not extracted yet.

On the root `Tree` of a commit, the same property tells that this version of the extractor has nothing left to extract from the files of the commit. Without it, or with an older version, some files can have nothing attached because nobody looked at them: do not count.

`absent`, on a `Blob`, tells that it was committed by its hash (`Neogit.commit(hashes=...)`), and that its bytes are in no storage. Every extractor records it as unavailable. A commit that has the bytes removes the property; extract it with `retry_unavailable`.

Kinds use `hash v1` unless their manifest has its own function:

```
sha256("v1\0" kind "\0" canonical_json(props) "\0" content "\0"
       for each child sorted by (kind, name): kind "\0" name "\0" child_hash "\n")
```

## Object storage layout

The object store contains one entry per unique `Blob` SHA-1. Keys are the hex SHA-1; values are the raw file bytes. Identical files across commits, branches, or snapshots deduplicate automatically.

## Example Cypher queries

Latest commit on `master`:

```cypher
MATCH (b:Branch {name: "master"})-[:TRACKS_COMMIT]->(c:Commit)
RETURN c
```

Full file tree of a commit:

```cypher
MATCH (c:Commit {name: "snap-1"})-[:OWNS_FILESYSTEM]->(root:Tree)
MATCH path = (root)-[:HAS_CHILD_TREE|HAS_CHILD_BLOB*]->(n)
RETURN path
```

History walk:

```cypher
MATCH (b:Branch {name: "master"})-[:TRACKS_COMMIT]->(head:Commit)
MATCH path = (head)-[:HAS_PREVIOUS*]->(ancestor)
RETURN ancestor.name, ancestor.date
ORDER BY ancestor.date DESC
```

# osw-builder

[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![CI](https://github.com/OSWatcher/osw-builder/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/OSWatcher/osw-builder/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-blue.svg)](https://oswatcher.github.io/osw-builder/)

The Python side of [OSWatcher](https://github.com/OSWatcher/oswatcher): it captures operating system releases into a
queryable Neo4j graph. Three packages, each in its own directory:

| Package | What it does |
|---|---|
| [osw-builder](osw-builder) | Captures the filesystem of an OS from an installer ISO, a cloud image or a root filesystem |
| [neogit](neogit) | Stores filesystems as content-addressed Merkle trees in Neo4j, and diffs them. Also on [PyPI](https://pypi.org/project/neogit/) |
| [oswatcher-plugins](oswatcher-plugins) | Extracts the registry, debug symbols, syscalls and MIME types from the captured files |

```bash
git clone --recurse-submodules https://github.com/OSWatcher/osw-builder.git
cd osw-builder/osw-builder
poetry install    # installs the two others too
```

It needs [system dependencies](osw-builder/docs/source/how-to/install-system-deps.md). neogit and oswatcher-plugins
can be installed alone, without them, from their own directory.

## License

[Apache 2.0](LICENSE)

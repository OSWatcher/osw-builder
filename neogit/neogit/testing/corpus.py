# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""A tiny deterministic corpus, for the tests of everything that reads the graph

Usage: python -m neogit.testing.corpus <output.cypher>

Writes the corpus to the configured database, which must be empty, and exports it as a Cypher script.
"""

import json
import shutil
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, DefaultDict, Dict, List, Mapping, Tuple

from neo4j import Driver
from neo4j.time import DateTime

from neogit.object_storage import FakeObjectStorage, TSObjectStorage
from neogit.service import Neogit
from neogit.testing.ini import IniExtractor

SHARED_INI = """\
; never changes, and stored at two paths
[locale]
language = fr_FR
greeting = Voilà, "ça" marche

[empty section]
"""


def _write(root: Path, files: Mapping[str, str]):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _release_1(root: Path):
    _write(
        root,
        {
            "etc/hostname": "tiny\n",
            "etc/app.ini": "[server]\nhost = localhost\nport = 80\n\n[log]\nlevel = info\npath = /var/log/app\n",
            "etc/shared.ini": SHARED_INI,
            "etc/empty.conf": "",
            "etc/old-name.conf": "this file is renamed by KB-0003\n",
            "etc/plugins": "this file becomes a directory in KB-0002\n",
            "usr/share/defaults/shared.ini": SHARED_INI,
            "usr/share/doc/Résumé 日本語.txt": "deleted by KB-0002\n",
            "usr/share/réglages/été.ini": "[Paramètres]\nTempérature = élevée\nemoji = 🌞\n",
            "usr/bin/tiny": "#!/bin/sh\necho tiny\n",
        },
    )
    (root / "usr/bin/tiny-link").symlink_to("tiny")
    (root / "var/spool").mkdir(parents=True)


def _kb_1(root: Path):
    _write(
        root,
        {
            "etc/hostname": "tiny-patched\n",
            "etc/app.ini": "[server]\nhost = localhost\nport = 8080\ntls = on\n\n"
            "[log]\nlevel = info\npath = /var/log/app\n",
            "usr/lib/patch.ini": "[patch]\nid = KB-0001\nrollback = yes\n",
        },
    )


def _kb_2(root: Path):
    (root / "etc/plugins").unlink()
    (root / "usr/share/doc/Résumé 日本語.txt").unlink()
    _write(
        root,
        {
            "etc/app.ini": "[server]\nhost = 0.0.0.0\nport = 8080\ntls = on\n\n[cache]\nsize = 64\n",
            "etc/plugins/a.ini": "[plugin]\nname = a\nenabled = yes\n",
            "etc/plugins/b.ini": "[plugin]\nname = b\nenabled = no\n",
        },
    )


def _kb_3(root: Path):
    (root / "etc/old-name.conf").rename(root / "etc/new-name.conf")
    (root / "usr/lib/patch.ini").rename(root / "usr/lib/patch-renamed.ini")
    _write(root, {"etc/plugins/b.ini": "[plugin]\nname = b\nenabled = yes\n"})


def _release_2(root: Path):
    shutil.rmtree(root / "usr/share/réglages")
    _write(
        root,
        {
            "etc/hostname": "tiny-two\n",
            "etc/app.ini": "[server]\nhost = localhost\nport = 443\ntls = on\n\n"
            "[log]\nlevel = warning\npath = /var/log/app\n",
            "opt/new-app/config.ini": "[ui]\ntheme = dark\n\n[server]\nport = 443\n",
        },
    )


def build_corpus(neogit: Neogit) -> Dict[str, str]:
    """Commit and extract the history. Returns the commit hashes, by commit name"""
    commits: Dict[str, str] = {}

    def commit(root: Path, name: str, desc: str, branch: str, date: datetime, change: Callable[[Path], None]):
        change(root)
        commits[name] = neogit.commit(name, root, desc, branch_name=branch, date=date.replace(tzinfo=timezone.utc))
        failed = neogit.extract(commits[name], [IniExtractor()])["ini"].failed
        if failed:
            raise RuntimeError(f"Failed to extract {failed}")

    neogit.init()
    with TemporaryDirectory() as tmp_dir:
        release, updates = Path(tmp_dir, "release"), Path(tmp_dir, "updates")
        release.mkdir()
        commit(release, "tiny-1.0", "Tiny OS 1.0", "tiny", datetime(2024, 1, 1), _release_1)
        shutil.copytree(release, updates, symlinks=True)
        neogit.create_branch("tiny-1.0", commits["tiny-1.0"])
        commit(updates, "KB-0001", "Security update", "tiny-1.0", datetime(2024, 2, 1), _kb_1)
        commit(updates, "KB-0002", "Cumulative update", "tiny-1.0", datetime(2024, 3, 1), _kb_2)
        commit(updates, "KB-0003", "Rename update", "tiny-1.0", datetime(2024, 4, 1), _kb_3)
        commit(release, "tiny-2.0", "Tiny OS 2.0", "tiny", datetime(2025, 1, 1), _release_2)
    return commits


def _literal(value: Any) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {_literal(value[key])}" for key in sorted(value)) + "}"
    if isinstance(value, DateTime):
        return f'datetime("{value.iso_format()}")'
    # the escape sequences of JSON are also the ones of Cypher
    return json.dumps(value, ensure_ascii=False)


def _unwind(rows: List[Dict[str, Any]], action: str) -> str:
    lines = ",\n".join(sorted(f"  {_literal(row)}" for row in rows))
    return f"UNWIND [\n{lines}\n] AS row\n{action};\n"


def _key(props: Mapping[str, Any]) -> str:
    return "hash" if "hash" in props else "name"


def export_cypher(driver: Driver) -> str:
    """The whole database as an idempotent Cypher script. Only a statement end has a ``;`` at the end of a line"""
    nodes: DefaultDict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    edges: DefaultDict[Tuple[str, ...], List[Dict[str, Any]]] = defaultdict(list)
    constraints = []
    with driver.session() as session:
        for label, props in session.run("MATCH (n) RETURN labels(n)[0], properties(n)"):
            nodes[label, _key(props)].append(props)
        query = """
        MATCH (a)-[r]->(b)
        RETURN labels(a)[0], properties(a), type(r), properties(r), labels(b)[0], properties(b)
        """
        for from_label, from_props, rel, props, to_label, to_props in session.run(query):
            from_key, to_key = _key(from_props), _key(to_props)
            row = {"from": from_props[from_key], "to": to_props[to_key], **props}
            edges[from_label, from_key, rel, ",".join(sorted(props)), to_label, to_key].append(row)
        labels = {label for label, _ in nodes}
        for (label,), (prop,) in session.run("SHOW CONSTRAINTS YIELD labelsOrTypes, properties"):
            if label in labels:
                constraints.append(f"CREATE CONSTRAINT IF NOT EXISTS FOR (n:{label}) REQUIRE n.{prop} IS UNIQUE;\n")
    script = ["// Generated by neogit: python -m neogit.testing.corpus\n", *sorted(constraints)]
    for (label, key), rows in sorted(nodes.items()):
        script.append(_unwind(rows, f"MERGE (n:{label} {{{key}: row.{key}}}) SET n += row"))
    for (from_label, from_key, rel, prop_names, to_label, to_key), rows in sorted(edges.items()):
        props = ", ".join(f"{name}: row.{name}" for name in prop_names.split(",") if name)
        script.append(
            _unwind(
                rows,
                f"MATCH (a:{from_label} {{{from_key}: row.from}})\nMATCH (b:{to_label} {{{to_key}: row.to}})\n"
                f"MERGE (a)-[:{rel} {{{props}}}]->(b)",
            )
        )
    return "\n".join(script)


def load_cypher(driver: Driver, script: str):
    """Run a script of export_cypher"""
    with driver.session() as session:
        for statement in script.split(";\n"):
            if statement.strip():
                session.run(statement).consume()


def main():
    neogit = Neogit(TSObjectStorage(FakeObjectStorage, None))
    driver = neogit._graph_driver
    with driver.session() as session:
        if session.run("MATCH (n) RETURN n LIMIT 1").peek():
            sys.exit("The database is not empty")
    for name, commit_hash in build_corpus(neogit).items():
        print(commit_hash, name)
    Path(sys.argv[1]).write_text(export_cypher(driver), encoding="utf-8")


if __name__ == "__main__":
    main()

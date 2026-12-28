# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""Extract resources (registry keys, symbols, ...) from files and store them as content-addressed graphs

An Extractor turns a file into Items, and describes them in its Manifest. A TreeExtractor does it for all the files of a
commit that it selects. Everything else is generic.
"""

from .filesystem import ABSENT, FILESYSTEM
from .fsck import Checked, fsck, installed_manifests
from .model import (
    AnyExtractor,
    Child,
    Edge,
    Extractor,
    Hasher,
    Item,
    Manifest,
    Prop,
    Ref,
    Select,
    Source,
    TreeExtractor,
    Unavailable,
    hash_v1,
)
from .runner import BlobSource, Report, extract_tree
from .store import (
    Link,
    Node,
    persist,
    record_complete,
    record_unavailable,
    recorded_version,
    register,
    rows,
    stored_manifests,
)

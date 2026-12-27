# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

from typing import Tuple

from neogit.resource import Extractor

from .dbus import DbusExtractor
from .elf import ElfExtractor
from .filetype import FileTypeExtractor
from .kmod import KmodExtractor
from .linux_symbols import LinuxSymbolsExtractor
from .pe import PeExtractor
from .polkit import PolkitExtractor
from .registry import WinRegExtractor
from .strings import StringsExtractor
from .symbols import SymbolsExtractor
from .syscalls import SyscallsExtractor
from .systemd import SystemdExtractor

# extractors that share a manifest must not select the same files
EXTRACTORS: Tuple[Extractor, ...] = (
    FileTypeExtractor(),
    WinRegExtractor(),
    SymbolsExtractor(),
    LinuxSymbolsExtractor(),
    SyscallsExtractor(),
    KmodExtractor(),
    PolkitExtractor(),
    DbusExtractor(),
    SystemdExtractor(),
    ElfExtractor(),
    PeExtractor(),
)

# too large to run on every release: only when named
ON_DEMAND: Tuple[Extractor, ...] = (StringsExtractor(),)

# published to neogit in the entry point group neogit.manifests
MANIFESTS = tuple({e.manifest.name: e.manifest for e in EXTRACTORS + ON_DEMAND}.values())

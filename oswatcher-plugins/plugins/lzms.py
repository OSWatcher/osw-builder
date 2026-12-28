# Copyright 2025 Jackson Leverett
# Copyright 2021-2026 Mathieu Tarral
# SPDX-License-Identifier: Apache-2.0

"""LZMS, the compression of the files that the component store of Windows keeps in the DCS format

The decoder is a port to Python of the crate `lzms` of https://github.com/jlevere/msdelta (MIT or Apache-2.0).
It is slow, and only meant for small files.
"""

import struct
from itertools import accumulate, repeat
from typing import Dict, Iterator, List, Tuple

DCS = b"DCS\x01"
# nothing that is read here comes close
MAX_SIZE = 1 << 24
MAX_CODE_LENGTH = 15
# number of slots, and of bits that follow each
OFFSET_GROUPS = (
    *((8, 0), (9, 2), (7, 3), (10, 4), (15, 5), (15, 6), (20, 7), (20, 8), (30, 9), (33, 10), (40, 11), (42, 12)),
    *((45, 13), (60, 14), (73, 15), (80, 16), (85, 17), (95, 18), (105, 19), (6, 20), (1, 30)),
)
OFFSET_BITS = [bits for count, bits in OFFSET_GROUPS for _ in range(count)]
OFFSET_BASES = list(accumulate((1 << bits for bits in OFFSET_BITS), initial=1))[:-1]
LENGTH_BITS = (*repeat(0, 26), 1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 4, 5, 5, 6, 7, 8, 9, 10, 16, 30)
LENGTH_BASES = list(accumulate((1 << bits for bits in LENGTH_BITS), initial=1))[:-1]


class _Decisions:
    """The start of the data: a range coder. Each kind of decision has its own state and probabilities"""

    def __init__(self, data: bytes):
        self.data = data
        high, low = struct.unpack_from("<HH", data)
        self.code = high << 16 | low
        self.offset = 4
        self.range = 0xFFFFFFFF

    def read(self, kind: "_Decision") -> int:
        if self.range < 1 << 16:
            self.range <<= 16
            word = int.from_bytes(self.data[self.offset : self.offset + 2], "little")
            self.code = (self.code << 16 | word) & 0xFFFFFFFF
            self.offset += 2
        zeros, recent = kind.probabilities[kind.state]
        bound = (self.range >> 6) * min(max(zeros, 1), 63)
        bit = int(self.code >= bound)
        if bit:
            self.range -= bound
            self.code -= bound
        else:
            self.range = bound
        # how many of the last 64 decisions were 0
        zeros += (recent >> 63) - bit
        kind.probabilities[kind.state] = zeros, (recent << 1 | bit) & 0xFFFFFFFFFFFFFFFF
        kind.state = (kind.state << 1 | bit) % len(kind.probabilities)
        return bit


class _Decision:
    def __init__(self, states: int):
        self.state = 0
        self.probabilities: List[Tuple[int, int]] = [(48, 0x55555555)] * states


class _Bits:
    """The end of the data: words that are read backwards"""

    def __init__(self, data: bytes):
        self.data = data
        self.offset = len(data)
        self.value = 0
        self.count = 0

    def read(self, count: int) -> int:
        while self.count < count:
            if self.offset < 2:
                raise ValueError("truncated LZMS data")
            self.offset -= 2
            self.value = self.value << 16 | int.from_bytes(self.data[self.offset : self.offset + 2], "little")
            self.count += 16
        self.count -= count
        result = self.value >> self.count
        self.value &= (1 << self.count) - 1
        return result


def _code_lengths(frequencies: List[int]) -> List[int]:
    """Of a Huffman code. Which one of two equal frequencies is taken first is part of the format"""
    while True:
        leaves = sorted((frequency, symbol) for symbol, frequency in enumerate(frequencies))
        weights = [frequency for frequency, _ in leaves]
        parents = [0] * (2 * len(leaves) - 1)
        leaf, node = 0, len(leaves)
        for parent in range(len(leaves), len(parents)):
            weight = 0
            for _ in range(2):
                if node == parent or (leaf < len(leaves) and weights[leaf] <= weights[node]):
                    child, leaf = leaf, leaf + 1
                else:
                    child, node = node, node + 1
                parents[child] = parent
                weight += weights[child]
            weights.append(weight)
        depths = [0] * len(parents)
        for index in reversed(range(len(parents) - 1)):
            depths[index] = depths[parents[index]] + 1
        if max(depths) <= MAX_CODE_LENGTH:
            lengths = [0] * len(frequencies)
            for (_, symbol), depth in zip(leaves, depths):
                lengths[symbol] = depth
            return lengths
        frequencies = [(frequency + 1) >> 1 for frequency in frequencies]


class _Symbols:
    """A Huffman code that is made again from what was read, every `period` symbols"""

    def __init__(self, bits: _Bits, count: int, period: int):
        self.bits = bits
        self.period = period
        self.frequencies = [1] * count
        self._make()

    def _make(self):
        self.left = self.period
        lengths = _code_lengths(self.frequencies)
        code = previous = 0
        self.symbols = {}
        for length, symbol in sorted((length, symbol) for symbol, length in enumerate(lengths)):
            code <<= length - previous
            self.symbols[length, code] = symbol
            code += 1
            previous = length

    def read(self) -> int:
        code = 0
        for length in range(1, MAX_CODE_LENGTH + 1):
            code = code << 1 | self.bits.read(1)
            symbol = self.symbols.get((length, code))
            if symbol is not None:
                break
        else:
            raise ValueError("damaged LZMS data")
        self.frequencies[symbol] += 1
        self.left -= 1
        if not self.left:
            self._make()
            self.frequencies = [(frequency >> 1) + 1 for frequency in self.frequencies]
        return symbol


def _restore_x86(data: bytearray):
    """The compressor replaces the relative addresses of x86 code, even in what is not code"""
    last_position = -1024
    targets: Dict[int, int] = {}
    index = 1
    while index < len(data) - 16:
        opcode, second, third = data[index : index + 3]
        reach = 1023
        if opcode == 0xE8:
            size, reach = 1, 511
        elif opcode in (0x48, 0x4C) and third & 7 == 5 and second == 0x8D:
            size = 3
        elif opcode == 0x48 and third & 0xF7 == 5 and second == 0x8B:
            size = 3
        elif opcode == 0xFF and second == 0x15:
            size = 2
        elif opcode == 0xF0 and second == 0x83 and third == 5:
            size = 3
        else:
            index += 5 if opcode == 0xE9 else 1
            continue
        start = index + size
        if index - last_position <= reach:
            (address,) = struct.unpack_from("<I", data, start)
            struct.pack_into("<I", data, start, (address - index) & 0xFFFFFFFF)
        target = (index + int.from_bytes(data[start : start + 2], "little")) & 0xFFFF
        end = start + 3
        if end - targets.get(target, -65536) <= 65535:
            last_position = end
        targets[target] = end
        index = end + 1


def decompress(data: bytes, size: int) -> bytes:
    """`size` is the one of the result. Raises ValueError on damaged data"""
    if size > MAX_SIZE or len(data) < 4 or len(data) % 2:
        raise ValueError("unsupported LZMS data")
    decisions, bits = _Decisions(data), _Bits(data)
    slots = max(1, sum(base < size for base in OFFSET_BASES))
    literals = _Symbols(bits, 256, 1024)
    lengths = _Symbols(bits, len(LENGTH_BASES), 512)
    offsets, delta_offsets = _Symbols(bits, slots, 1024), _Symbols(bits, slots, 1024)
    powers = _Symbols(bits, 8, 512)
    is_match, is_delta = _Decision(16), _Decision(32)
    # for a match, then for a delta: is the offset a recent one, not the first, not the second?
    recent_kinds = [[_Decision(64) for _ in range(3)] for _ in range(2)]
    # power, then offset
    recents = [[(0, 1), (0, 2), (0, 3), (0, 4)] for _ in range(2)]
    previous = None
    result = bytearray()

    while len(result) < size:
        if not decisions.read(is_match):
            result.append(literals.read())
            previous = None
            continue
        delta = decisions.read(is_delta)
        recent = recents[delta]
        kinds = recent_kinds[delta]
        if decisions.read(kinds[0]):
            index = decisions.read(kinds[1]) and 1 + decisions.read(kinds[2])
            # the last one is not repeated: it would be a longer match
            power, offset = pair = recent.pop(index + (previous == delta))
        else:
            power = powers.read() if delta else 0
            slot = (delta_offsets if delta else offsets).read()
            offset = OFFSET_BASES[slot] + bits.read(OFFSET_BITS[slot])
            pair = power, offset
            recent.pop()
        recent.insert(0, pair)
        slot = lengths.read()
        length = min(LENGTH_BASES[slot] + bits.read(LENGTH_BITS[slot]), size - len(result))
        # a delta adds how much the bytes `span` before changed since the source
        span = 1 << power if delta else 0
        offset <<= power
        if offset + span > len(result):
            raise ValueError("damaged LZMS data")
        for _ in range(length):
            value = result[-offset]
            result.append((value + result[-span] - result[-offset - span]) & 0xFF if delta else value)
        previous = delta
    _restore_x86(result)
    return bytes(result)


def _blocks(data: bytes) -> Iterator[bytes]:
    count, _ = struct.unpack_from("<II", data, 4)
    offset = 12
    for _ in range(count):
        # the first size includes the second one
        compressed_size, size = struct.unpack_from("<II", data, offset)
        end = offset + 4 + compressed_size
        if end > len(data):
            raise ValueError("truncated DCS file")
        yield decompress(data[offset + 8 : end], size)
        offset = end
    if offset != len(data):
        raise ValueError("unknown data at the end of a DCS file")


def read_dcs(data: bytes) -> bytes:
    """The content of a file that starts with `DCS`"""
    result = b"".join(_blocks(data))
    if len(result) != struct.unpack_from("<I", data, 8)[0]:
        raise ValueError("damaged DCS file")
    return result

"""Compression used inside the game files.

Every compressed block starts with 4 bytes: the method (3 bits) and the size once unpacked (29 bits).
Methods: 0 = stored, 1 = LZ10, 2 = Huffman 4 bits, 3 = Huffman 8 bits, 4 = RLE.
"""
import struct
from functools import lru_cache


class CompressionError(ValueError):
    pass


# Returns the compression method and the unpacked size.
def head(d):
    v = struct.unpack_from("<I", d, 0)[0]
    return v & 7, v >> 3


# LZ10: repeated parts are replaced by "copy N bytes from D bytes earlier".
def _lz10(d, size):
    out = bytearray()
    i, n = 4, len(d)
    try:
        while len(out) < size:
            flags = d[i]
            i += 1
            if flags == 0 and i + 8 <= n:
                out += d[i:i + 8]
                i += 8
                continue
            for bit in (128, 64, 32, 16, 8, 4, 2, 1):
                if len(out) >= size:
                    break
                if flags & bit:
                    b0, b1 = d[i], d[i + 1]
                    i += 2
                    run = (b0 >> 4) + 3
                    dist = ((b0 & 15) << 8 | b1) + 1
                    p = len(out) - dist
                    if p < 0:
                        raise CompressionError("LZ10: reference before the start")
                    if dist >= run:
                        out += out[p:p + run]
                    else:
                        pattern = out[p:]
                        out += (pattern * (run // dist + 1))[:run]
                else:
                    out.append(d[i])
                    i += 1
    except IndexError:
        raise CompressionError("LZ10: truncated data") from None
    return bytes(out[:size])


# Huffman: frequent values use fewer bits. The tree comes first, then the data in 32-bit words.
def _huffman(d, size, bits):
    tree_end = 4 + (d[4] + 1) * 2
    root = 5
    tree = d[:tree_end]
    # Reading whole bytes at once and remembering the result is much faster than going bit by bit.
    cache = {}

    def step(node, byte):
        symbols = bytearray()
        for b in (7, 6, 5, 4, 3, 2, 1, 0):
            n = tree[node]
            next_pos = (node & ~1) + (n & 0x3F) * 2 + 2
            if (byte >> b) & 1:
                child, leaf = next_pos + 1, n & 0x40
            else:
                child, leaf = next_pos, n & 0x80
            if leaf:
                symbols.append(tree[child])
                node = root
            else:
                node = child
        return bytes(symbols), node

    needed = size if bits == 8 else size * 2
    out = bytearray()
    node = root
    pos = tree_end
    n = len(d)
    try:
        while len(out) < needed:
            if pos + 4 > n:
                raise CompressionError("Huffman: truncated stream")
            for byte in (d[pos + 3], d[pos + 2], d[pos + 1], d[pos]):
                chunk = node << 8 | byte
                r = cache.get(chunk)
                if r is None:
                    r = cache[chunk] = step(node, byte)
                out += r[0]
                node = r[1]
            pos += 4
    except IndexError:
        raise CompressionError("Huffman: node outside the tree") from None
    if bits == 8:
        return bytes(out[:size])
    bottom, top = out[0:needed:2], out[1:needed:2]
    return bytes((a & 15) | (b & 15) << 4 for a, b in zip(bottom, top))


# RLE: a repeated byte is stored once with its count.
def _rle(d, size):
    out = bytearray()
    i = 4
    try:
        while len(out) < size:
            f = d[i]
            i += 1
            if f & 0x80:
                out += bytes([d[i]]) * ((f & 0x7F) + 3)
                i += 1
            else:
                k = f + 1
                if i + k > len(d):
                    raise CompressionError("RLE: truncated data")
                out += d[i:i + k]
                i += k
    except IndexError:
        raise CompressionError("RLE: truncated data") from None
    return bytes(out[:size])


# Unpacks a block. Small blocks are remembered because they are often read again.
def decompress(d):
    return _cached(bytes(d)) if len(d) < 65536 else _decompress(d)


@lru_cache(maxsize=4096)
def _cached(d):
    return _decompress(d)


def _decompress(d):
    if len(d) < 4:
        raise CompressionError("block too short")
    m, size = head(d)
    if m == 0:
        if len(d) - 4 < size:
            raise CompressionError("truncated stored block")
        return bytes(d[4:4 + size])
    if m == 1:
        return _lz10(d, size)
    if m == 2:
        return _huffman(d, size, 4)
    if m == 3:
        return _huffman(d, size, 8)
    if m == 4:
        return _rle(d, size)
    raise CompressionError(f"unknown compression method: {m}")


# Packs with LZ10: looks for the longest match in the 4096 bytes before each position.
def _compress_lz10(d):
    n = len(d)
    out = bytearray(struct.pack("<I", n << 3 | 1))
    tables = {}
    i = 0
    while i < n:
        flag_pos = len(out)
        out.append(0)
        flag = 0
        for bit in range(8):
            if i >= n:
                break
            best, best_dist = 0, 0
            chunk = d[i:i + 3]
            if len(chunk) == 3:
                candidates = tables.get(chunk)
                if candidates:
                    limit = min(18, n - i)
                    for p in reversed(candidates[-12:]):
                        if i - p > 4096:
                            break
                        run = 3
                        while run < limit and d[p + run] == d[i + run]:
                            run += 1
                        if run > best:
                            best, best_dist = run, i - p
                            if run == limit:
                                break
            if best >= 3:
                flag |= 0x80 >> bit
                v = best_dist - 1
                out.append((best - 3) << 4 | v >> 8)
                out.append(v & 255)
                step = best
            else:
                out.append(d[i])
                step = 1
            for k in range(i, i + step):
                c = d[k:k + 3]
                if len(c) == 3:
                    tables.setdefault(c, []).append(k)
            i += step
        out[flag_pos] = flag
    while len(out) % 4:
        out.append(0)
    return bytes(out)


# Stores the data as is, with only the 4-byte header.
def store(d):
    b = struct.pack("<I", len(d) << 3) + bytes(d)
    return b + b"\0" * (-len(b) % 4)


# Keeps the smaller result: LZ10 or stored.
def compress(d):
    d = bytes(d)
    a, b = _compress_lz10(d), store(d)
    return a if len(a) < len(b) else b

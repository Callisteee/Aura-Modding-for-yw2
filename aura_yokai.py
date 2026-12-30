import json
import os
import queue
import re
import shutil
import struct
import sys
import threading
import tkinter as tk
import zlib
from functools import lru_cache
from tkinter import colorchooser, filedialog, messagebox, ttk

import numpy as np


class CompressionError(ValueError):
    pass


def head(d):
    v = struct.unpack_from("<I", d, 0)[0]
    return v & 7, v >> 3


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


def _huffman(d, size, bits):
    tree_end = 4 + (d[4] + 1) * 2
    root = 5
    tree = d[:tree_end]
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

    besoin = size if bits == 8 else size * 2
    out = bytearray()
    node = root
    pos = tree_end
    n = len(d)
    try:
        while len(out) < besoin:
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
    bottom, top = out[0:besoin:2], out[1:besoin:2]
    return bytes((a & 15) | (b & 15) << 4 for a, b in zip(bottom, top))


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


def store(d):
    b = struct.pack("<I", len(d) << 3) + bytes(d)
    return b + b"\0" * (-len(b) % 4)


def compress(d):
    d = bytes(d)
    a, b = _compress_lz10(d), store(d)
    return a if len(a) < len(b) else b


BLOCK_SIZE = 8 << 20
PATH_RE = re.compile(r"(?:[A-Za-z0-9_\-]+/)*[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)+")


class ArchiveError(Exception):
    pass


def _cstr(b, o):
    if o < 0 or o >= len(b):
        raise ArchiveError(f"name outside the table ({o})")
    f = b.find(b"\0", o)
    if f < 0:
        raise ArchiveError("unterminated name")
    return b[o:f]


def _text(b):
    try:
        return b.decode("ascii")
    except UnicodeDecodeError:
        return b.decode("cp932", "replace")


class Arc0:

    def __init__(self, file_path):
        self.file_path = file_path
        self.size = os.path.getsize(file_path)
        with open(file_path, "rb") as f:
            h = f.read(0x48)
            if len(h) < 0x48 or h[:4] != b"ARC0":
                raise ArchiveError("this file is not an ARC0 archive (.fa)")
            self.head = h
            o = self.offsets = struct.unpack_from("<5I", h, 4)
            if list(o) != sorted(o) or o[4] > self.size:
                raise ArchiveError("invalid ARC0 header")
            t = []
            for a, b in zip(o, o[1:]):
                f.seek(a)
                t.append(decompress(f.read(b - a)))
        self.tables = t
        folder_table, _hash, self.files_table, names = t
        nr = struct.unpack_from("<H", h, 0x18)[0]
        nf = struct.unpack_from("<I", h, 0x1C)[0]
        if len(folder_table) < nr * 20 or len(self.files_table) < nf * 16:
            raise ArchiveError("tables shorter than expected")
        self.entries = {}
        self.bad_crcs = 0
        seen = 0
        for i in range(nr):
            _c, _a, _b, first, num, base_folder, name_pos = struct.unpack_from("<I4Hii", folder_table, i * 20)
            folder = _text(_cstr(names, name_pos))
            for j in range(first, first + num):
                if j >= nf:
                    raise ArchiveError("file number outside the table")
                crc, n, d, s = struct.unpack_from("<4I", self.files_table, j * 16)
                raw = _cstr(names, base_folder + n)
                if zlib.crc32(raw) != crc:
                    self.bad_crcs += 1
                start_pos = o[4] + d
                if start_pos + s > self.size:
                    raise ArchiveError(f"{folder}{_text(raw)}: data outside the archive")
                self.entries[folder + _text(raw)] = (start_pos, s, j)
                seen += 1
        if seen != nf:
            raise ArchiveError(f"{nf} files expected, {seen} found")

    def read_data(self, file_path):
        e = self.entries.get(file_path)
        if e is None:
            raise ArchiveError(f"file missing from the archive: {file_path}")
        with open(self.file_path, "rb") as f:
            f.seek(e[0])
            return f.read(e[1])

    def _tables_with(self, places):
        folder_table, hierarchy, file_table, names = self.tables
        names = bytearray(names)
        nr = struct.unpack_from("<H", self.head, 0x18)[0]
        folders = []
        for i in range(nr):
            crc, a, b, first, num, base_folder, name_pos = struct.unpack_from("<I4Hii", folder_table, i * 20)
            folders.append({"crc": crc, "a": a, "b": b, "base_folder": base_folder, "name": name_pos, "file_path": _text(_cstr(names, name_pos)),
                             "first": first, "f": [list(struct.unpack_from("<4I", file_table, j * 16)) for j in range(first, first + num)]})
        parents = {d["file_path"]: d for d in folders}
        ranks = list(struct.unpack(f"<{len(hierarchy) // 4}I", hierarchy))
        children = {}
        for d in folders:
            if d["file_path"]:
                children.setdefault(d["file_path"].rstrip("/").rpartition("/")[0], []).append(d["crc"])
        standard_order = all(ranks[d["a"]:d["a"] + d["b"]] == sorted(children.get(d["file_path"].rstrip("/"), [])) for d in folders)
        for c in sorted(places):
            folder_name, name = c[:c.rfind("/") + 1], c[c.rfind("/") + 1:].encode("ascii")
            d = parents.get(folder_name)
            if d is None:
                crc = zlib.crc32(folder_name.encode("ascii"))
                if any(x["crc"] == crc for x in folders):
                    raise ArchiveError(f"hash already used by another folder: {folder_name}")
                d = {"crc": crc, "a": len(ranks) + 1 if standard_order else 0, "b": 0, "base_folder": len(names) + len(folder_name) + 1, "name": len(names), "file_path": folder_name, "first": 1 << 30, "f": []}
                names += folder_name.encode("ascii") + b"\0"
                parent = parents.get(folder_name.rstrip("/").rpartition("/")[0] + "/") if folder_name.count("/") > 1 else parents.get("")
                if parent is None and standard_order:
                    raise ArchiveError(f"missing parent folder: {folder_name}")
                if parent is not None:
                    here = parent["a"] + parent["b"]
                    if standard_order:
                        ranks[parent["a"]:here] = sorted([*ranks[parent["a"]:here], crc])
                    for x in folders:
                        if x is not parent and x["a"] >= here:
                            x["a"] += 1
                    parent["b"] += 1
                parents[folder_name] = d
                folders.append(d)
            crc = zlib.crc32(name)
            if any(x[0] == crc for x in d["f"]):
                raise ArchiveError(f"hash already used by another file: {c}")
            d["f"].append([crc, len(names) - d["base_folder"], *places[c]])
            d["f"].sort()
            names += name + b"\0"
        h = ranks if standard_order else [d["crc"] for d in sorted(parents.values(), key=lambda x: x["file_path"]) if d["file_path"]]
        if set(h) != set(struct.unpack_from(f"<{len(hierarchy) // 4}I", hierarchy)) | {parents[c[:c.rfind("/") + 1]]["crc"] for c in places if "/" in c}:
            raise ArchiveError("unexpected folder table: file not added")
        out_f = bytearray()
        for d in sorted(folders, key=lambda x: (x["first"], bool(x["f"]))):
            d["first"] = len(out_f) // 16
            for x in d["f"]:
                out_f += struct.pack("<4I", *x)
        folders.sort(key=lambda x: x["crc"])
        nf = len(out_f) // 16
        if nf > 0xFFFF or len(folders) > 0xFFFF:
            raise ArchiveError("too many files for the ARC0 format (65,535 at most)")
        out_d = b"".join(struct.pack("<I4Hii", x["crc"], x["a"], x["b"], x["first"], len(x["f"]), x["base_folder"], x["name"]) for x in folders)
        return [out_d, struct.pack(f"<{len(h)}I", *h), bytes(out_f), bytes(names)], len(folders), len(h), nf

    def _build_header(self, replacements, place=0):
        new_files = {c for c in replacements if c not in self.entries}
        for c in new_files:
            if not PATH_RE.fullmatch(c):
                raise ArchiveError(f"invalid file name: {c}")
        o = self.offsets
        table = bytearray(self.files_table)
        additions, pos, places = [], self.size - o[4], {}
        for c in sorted(replacements):
            d = replacements[c]
            pos += -pos % 4
            additions.append((pos, d))
            if c in new_files:
                places[c] = (pos, len(d))
            else:
                struct.pack_into("<II", table, self.entries[c][2] * 16 + 8, pos, len(d))
            pos += len(d)
        with open(self.file_path, "rb") as src:
            front = src.read(o[4])
        if new_files:
            old_tables = self.tables
            self.tables = [old_tables[0], old_tables[1], bytes(table), old_tables[3]]
            try:
                new_tables, nr, nh2, nf = self._tables_with(places)
            finally:
                self.tables = old_tables
            nh, packed = bytearray(self.head), bytearray()
            for k, x in enumerate(new_tables):
                struct.pack_into("<I", nh, 4 + 4 * k, 0x48 + len(packed))
                packed += compress(x)
                packed += b"\0" * (-len(packed) % 4)
            big_size = struct.unpack_from("<I", nh, 0x20)[0] + sum(len(x) for x in new_tables) - sum(len(x) for x in self.tables)
            struct.pack_into("<HHII", nh, 0x18, nr, nh2, nf, (big_size + 15) & ~15)
            struct.pack_into("<II", nh, 0x38, nr, nf)
            header = nh + packed
        elif not replacements:
            header = bytearray(front)
        else:
            block = compress(bytes(table))
            block += b"\0" * max(0, o[3] - o[2] - len(block))
            block += b"\0" * (-len(block) % 4)
            header = bytearray(front[:o[2]]) + block + front[o[3]:]
            struct.pack_into("<I", header, 0x10, o[2] + len(block))
        if place and len(header) > place:
            return None, additions, pos, len(new_files)
        header += b"\0" * (place - len(header))
        struct.pack_into("<I", header, 0x14, len(header))
        if len(header) + pos >= 1 << 32:
            raise ArchiveError("the archive would exceed 4 GB, the format's limit")
        return bytes(header), additions, pos, len(new_files)

    def rewrite(self, destination, replacements, progress=None, reserve=0):
        if os.path.exists(destination):
            raise ArchiveError("the destination already exists: nothing was overwritten")
        payload_size = self.size - self.offsets[4]
        header, additions, end, new_files = self._build_header(replacements)
        if reserve:
            header, additions, end, new_files = self._build_header(replacements, (len(header) + reserve + 15) & ~15)
        with open(self.file_path, "rb") as src, open(destination, "xb") as dst:
            dst.write(header)
            src.seek(self.offsets[4])
            written = 0
            while True:
                b = src.read(BLOCK_SIZE)
                if not b:
                    break
                dst.write(b)
                written += len(b)
                if progress:
                    progress(written / max(1, payload_size))
            self._append_files(dst, len(header), additions)
        return {"replaced": len(additions) - new_files, "added": new_files, "added_bytes": end - payload_size,
                "data_offset": len(header), "size": os.path.getsize(destination)}

    @staticmethod
    def _append_files(dst, payload, additions):
        for p, d in additions:
            dst.write(b"\0" * (payload + p - dst.tell()))
            dst.write(d)

    def check_copy(self, copy_path, replacements):
        n = Arc0(copy_path)
        new_files = set(replacements) - set(self.entries)
        if set(n.entries) != set(self.entries) | new_files or n.bad_crcs > self.bad_crcs:
            raise ArchiveError("the file list has changed")
        for c in new_files:
            if n.read_data(c) != replacements[c]:
                raise ArchiveError(f"{c}: the new file reads back differently")
        for c, (begin, s, _j) in self.entries.items():
            d2, s2, _ = n.entries[c]
            if c in replacements:
                if n.read_data(c) != replacements[c]:
                    raise ArchiveError(f"{c}: the modified file reads back differently")
            elif d2 - n.offsets[4] != begin - self.offsets[4] or s2 != s:
                raise ArchiveError(f"{c}: an unmodified file was moved")
        remaining = self.size - self.offsets[4]
        with open(self.file_path, "rb") as a, open(copy_path, "rb") as b:
            a.seek(self.offsets[4])
            b.seek(n.offsets[4])
            while remaining:
                k = min(BLOCK_SIZE, remaining)
                if a.read(k) != b.read(k):
                    raise ArchiveError("the original data differs in the copy")
                remaining -= k
        return len(self.entries) - len(set(replacements) & set(self.entries))


def read_xpck(d):
    if len(d) < 0x14 or d[:4] != b"XPCK":
        raise ArchiveError("this file is not an XPCK container")
    num, io, no, do, it, nt = struct.unpack_from("<6H", d, 4)
    num &= 0xFFF
    io, no, do, nt = io * 4, no * 4, do * 4, nt * 4
    if io + num * 12 > len(d) or no + nt > len(d) or do > len(d):
        raise ArchiveError("XPCK tables outside the file")
    names = decompress(d[no:no + nt]) if num else b""
    out = []
    for i in range(num):
        _crc, on, ol, tl, oh, th = struct.unpack_from("<IHHHBB", d, io + i * 12)
        begin, t = do + (oh << 16 | ol) * 4, th << 16 | tl
        name = _text(_cstr(names, on))
        if begin + t > len(d):
            raise ArchiveError(f"{name}: data outside the container")
        out.append((name, begin, t, i))
    return out


def extract_xpck(d):
    return {n: d[o:o + t] for n, o, t, _ in read_xpck(d)}


def build_xpck(files, model=None):
    if len(files) > 0xFFF:
        raise ArchiveError("too many files for an XPCK container (4,095 at most)")
    order = sorted(files)
    raw_names = {n: n.encode("ascii") for n in order}
    names, place = bytearray(), {}
    for n in order:
        place[n] = len(names)
        names += raw_names[n] + b"\0"
    nc = compress(bytes(names))
    nc += b"\0" * (-len(nc) % 4)
    payload, pos = bytearray(), {}
    for n in order:
        pos[n] = len(payload)
        payload += files[n]
        payload += b"\0" * (4 - len(payload) % 4)
    table = b""
    crcs = set()
    for n in sorted(order, key=lambda x: zlib.crc32(raw_names[x])):
        o, t = pos[n] // 4, len(files[n])
        if o >= 1 << 24 or t >= 1 << 24 or place[n] > 0xFFFF:
            raise ArchiveError("container too large for the XPCK format")
        crcs.add(zlib.crc32(raw_names[n]))
        table += struct.pack("<IHHHBB", zlib.crc32(raw_names[n]), place[n], o & 0xFFFF, t & 0xFFFF, o >> 16, t >> 16)
    if len(crcs) != len(order):
        raise ArchiveError("two files in the container have the same hash")
    top = model[5] & 0xF0 if model else 0
    no, do = 0x14 + len(table), 0x14 + len(table) + len(nc)
    if do // 4 > 0xFFFF:
        raise ArchiveError("too many files for an XPCK container")
    header = b"XPCK" + struct.pack("<6HI", len(order) | top << 8, 5, no // 4, do // 4, len(table) // 4, len(nc) // 4, len(payload) // 4)
    return header + table + nc + bytes(payload)


class TableError(Exception):
    pass


class Table:

    def __init__(self, b):
        if len(b) < 32:
            raise TableError("file too small")
        n, so, ss, self.string_count = struct.unpack_from("<4I", b, 0)
        if so + ss > len(b) or so < 16 or n > len(b):
            raise TableError("not a t2b table")
        raw = b[so:so + ss]
        self.raw_strings = bytes(raw)
        self.original_strings = {}
        o = 0
        while o < ss:
            f = raw.find(b"\0", o)
            if f < 0:
                raise TableError("unterminated string")
            self.original_strings[o] = raw[o:f]
            o = f + 1
        self.entries = []
        o = 16
        for _ in range(n):
            if o + 5 > so:
                raise TableError("entries overlap the strings")
            crc, num = struct.unpack_from("<IB", b, o)
            entry_size = 5 + (num + 3) // 4
            entry_size += -entry_size % 4
            if o + entry_size + 4 * num > so:
                raise TableError("entry out of range")
            p = []
            for i in range(num):
                t = b[o + 5 + i // 4] >> (2 * (i % 4)) & 3
                pos = o + entry_size + 4 * i
                if t == 0:
                    v = struct.unpack_from("<I", b, pos)[0]
                    if v == 0xFFFFFFFF:
                        p.append(["s", None, None])
                    elif v in self.original_strings:
                        p.append(["s", self.original_strings[v], v])
                    else:
                        raise TableError("reference to the middle of a string")
                elif t == 1:
                    p.append(["i", struct.unpack_from("<i", b, pos)[0], None])
                elif t == 2:
                    p.append(["f", struct.unpack_from("<f", b, pos)[0], None])
                else:
                    raise TableError("unknown parameter type")
            self.entries.append({"crc": crc, "p": p})
            o += entry_size + 4 * num
        if not o <= so < o + 16:
            raise TableError("the string area is not where expected")
        self.string_padding = b[so + ss:(so + ss + 15) & ~15]
        ko = (so + ss + 15) & ~15
        if ko + 16 > len(b):
            raise TableError("missing name table")
        kt, kn, kno, _kns = struct.unpack_from("<4I", b, ko)
        self.names = {}
        for i in range(kn):
            c, no = struct.unpack_from("<II", b, ko + 16 + 8 * i)
            begin = ko + kno + no
            self.names[c] = b[begin:b.find(b"\0", begin)].decode("cp932", "replace")
        if b[ko + kt:ko + kt + 4] != b"\x01t2b":
            raise TableError("missing t2b footer")
        self.footer = bytes(b[ko:])
        for e in self.entries:
            e["name"] = self.names.get(e["crc"], f"{e['crc']:08x}")
        self.text_encoding = "utf-8"
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            self.text_encoding = "cp932"

    def find_rows(self, name):
        return [e for e in self.entries if e["name"] == name]

    def apply_changes(self, i, j, new_value):
        try:
            p = self.entries[i]["p"][j]
        except IndexError:
            raise TableError("no such parameter") from None
        if i < 0 or j < 0:
            raise TableError("no such parameter")
        if p[0] == "s":
            if new_value is None:
                p[1:] = [None, None]
                return
            v = str(new_value)
            if "\0" in v:
                raise TableError("null character not allowed")
            try:
                b = v.encode(self.text_encoding)
            except UnicodeEncodeError as x:
                raise TableError(f"character not allowed in this file ({self.text_encoding}): {v[x.start]!r}") from None
            if b != p[1]:
                p[1:] = [b, None]
            return
        v = float(new_value)
        if v != v or v in (float("inf"), float("-inf")):
            raise TableError("invalid number")
        if p[0] == "i" and v == int(v):
            if not -2 ** 31 <= v < 2 ** 32:
                raise TableError("integer out of range (32 bits)")
            iv = int(v)
            p[1] = iv - 2 ** 32 if iv >= 2 ** 31 else iv
        else:
            p[0], p[1] = "f", struct.unpack("<f", struct.pack("<f", v))[0]

    def make_row(self, name, *new_values):
        c = zlib.crc32(name.encode("ascii"))
        if c not in self.names:
            self.names[c] = name
            self.footer = self._build_footer()
        p = []
        for v in new_values:
            p.append(["s", v.encode(self.text_encoding) if isinstance(v, str) else v, None] if v is None or isinstance(v, (str, bytes))
                     else ["f", struct.unpack("<f", struct.pack("<f", v))[0], None] if isinstance(v, float) else ["i", int(v), None])
        return {"crc": c, "name": name, "p": p}

    def _build_footer(self):
        l, s = b"", b""
        for c, n in self.names.items():
            l += struct.pack("<II", c, len(s))
            s += n.encode("cp932", "replace") + b"\0"
        l += b"\xff" * (-len(l) % 16)
        body = l + s + b"\xff" * (-len(s) % 16)
        kt = struct.unpack_from("<I", self.footer)[0]
        return struct.pack("<4I", 16 + len(body), len(self.names), 16 + len(l), len(s)) + body + self.footer[kt:]

    def data_bytes(self):
        for e in self.entries:
            for p in e["p"]:
                if p[0] == "s" and p[2] is not None and self.original_strings.get(p[2]) != p[1]:
                    p[2] = None
        used = {p[2] for e in self.entries for p in e["p"] if p[0] == "s" and p[2] is not None}
        new_strings = [p for e in self.entries for p in e["p"] if p[0] == "s" and p[1] is not None and p[2] is None]
        if new_strings:
            place, pieces, pos = {}, [], 0
            for off, s in sorted(self.original_strings.items()):
                if off in used or not s:
                    place[off] = pos
                    pieces.append(s)
                    pos += len(s) + 1
            new_pos = {}
            for p in new_strings:
                if p[1] not in new_pos:
                    new_pos[p[1]] = pos
                    pieces.append(p[1])
                    pos += len(p[1]) + 1
            string_data = b"".join(m + b"\0" for m in pieces)
            num = self.string_count + len(pieces) - len(self.original_strings)
        else:
            place, new_pos, string_data, num = {o: o for o in self.original_strings}, {}, self.raw_strings, self.string_count
        out = bytearray()
        for e in self.entries:
            n = len(e["p"])
            if n > 255:
                raise TableError("too many parameters")
            t = bytearray((n + 3) // 4)
            value_data = b""
            for i, (ty, v, off) in enumerate(e["p"]):
                code = {"s": 0, "i": 1, "f": 2}[ty]
                t[i // 4] |= code << (2 * (i % 4))
                if ty == "s":
                    x = 0xFFFFFFFF if v is None else place[off] if off is not None else new_pos[v]
                    value_data += struct.pack("<I", x)
                elif ty == "i":
                    value_data += struct.pack("<i", v)
                else:
                    value_data += struct.pack("<f", v)
            header = struct.pack("<IB", e["crc"], n) + bytes(t)
            out += header + b"\xff" * (-len(header) % 4) + value_data
        out += b"\xff" * (-len(out) % 16)
        so = 16 + len(out)
        header = struct.pack("<4I", len(self.entries), so, len(string_data), num)
        end = self.string_padding if not new_strings else b"\xff" * (-(so + len(string_data)) % 16)
        return header + bytes(out) + string_data + end + self.footer


class ModelError(Exception):
    pass


def _decode_name(b):
    b = b.split(b"\0", 1)[0]
    try:
        return b.decode("ascii")
    except UnicodeDecodeError:
        return b.decode("cp932", "replace")


def read_prm(d):
    if d[:4] != b"XMPR":
        raise ModelError("not an XMPR mesh")
    x, tx, io = struct.unpack_from("<III", d, 4)
    sections = [struct.unpack_from("<II", d, 0x10 + 8 * i) for i in range(6)]
    if x + tx > len(d) or any(o + t > len(d) for o, t in sections) or d[x:x + 4] != b"XPRM":
        raise ModelError("XMPR sections outside the file")
    vo, vt, ino, it = struct.unpack_from("<4I", d, x + 4)
    vb, ib = d[x + vo:x + vo + vt], d[x + ino:x + ino + it]
    if vb[:4] != b"XPVB" or ib[:4] != b"XPVI":
        raise ModelError("missing XPVB/XPVI blocks")
    ao, at, so, step = struct.unpack_from("<4H", vb, 4)
    n = struct.unpack_from("<I", vb, 12)[0]
    layout = decompress(vb[ao:ao + at])
    vertices = decompress(vb[so:])
    if len(vertices) != n * step or step % 4:
        raise ModelError("invalid vertex data")
    v = np.frombuffer(vertices, "<f4").reshape(n, step // 4)
    attrs = {}
    for k in range(len(layout) // 4):
        c, o, t, ty = layout[4 * k:4 * k + 4]
        if c and ty != 1:
            if ty != 2 or o % 4 or o + 4 * c > step:
                raise ModelError("unsupported vertex attribute")
            attrs[k] = v[:, o // 4:o // 4 + c]
    if 0 not in attrs or attrs[0].shape[1] < 3:
        raise ModelError("missing positions")
    ty, iho, ni = struct.unpack_from("<HHI", ib, 4)
    idx = np.frombuffer(decompress(ib[iho:]), "<u2")
    if len(idx) != ni or (ni and idx.max() >= n):
        raise ModelError("invalid triangle indices")
    if ty == 2 and ni >= 3:
        t = np.stack([idx[:-2], idx[1:-1], idx[2:]], 1).copy()
        t[1::2] = t[1::2][:, ::-1]
        idx = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])].reshape(-1)
    elif ty not in (0, 2):
        raise ModelError(f"unknown primitive type ({ty})")
    info = d[io:sections[0][0]]
    return {"name": _decode_name(d[sections[4][0]:sections[4][0] + sections[4][1]]),
            "material": _decode_name(d[sections[5][0]:sections[5][0] + sections[5][1]]),
            "info": info, "attrs": attrs, "index": idx.astype(np.uint16), "primitive": ty, "step": step}


RE_COL = re.compile(r"cl$")


def is_collision(name):
    return bool(RE_COL.search(name.split(".")[0]))


def world_matrices(files):
    loc = {}
    for f, d in files.items():
        if f.endswith(".mbn") and len(d) == 168:
            n, parents = struct.unpack_from("<2I", d)
            v = np.frombuffer(d, "<f4", 15, 12).astype(float)
            m = np.eye(4)
            m[:3, :3] = v[12:15, None] * v[3:12].reshape(3, 3)
            m[3, :3] = v[:3]
            loc[n] = (parents, m)
    r = {}

    def world(n, depth=0):
        if n not in r:
            parents, m = loc[n]
            r[n] = m @ world(parents, depth + 1) if parents in loc and parents != n and depth < 100 else m
        return r[n]
    for n in loc:
        world(n)
    return r


def name_crc(t):
    return zlib.crc32(t.encode("ascii"))


def build_prm(template, name, material, node_crc, attrs, index, priority=None, palette=None):
    m = read_prm(template)
    index = np.asarray(index, np.int64).reshape(-1)
    n = len(attrs[0])
    if not n or not len(index) or len(index) % 3:
        raise ModelError("empty mesh or incomplete triangles")
    if n > 65535 or index.min() < 0 or index.max() >= n:
        raise ModelError("too many vertices (65,535 at most) or invalid index")
    if set(attrs) != set(m["attrs"]):
        raise ModelError("the vertex data does not match the base model")
    x, _tx, io = struct.unpack_from("<III", template, 4)
    sections = [struct.unpack_from("<II", template, 0x10 + 8 * k) for k in range(6)]
    vo, vt, _ino, _it = struct.unpack_from("<4I", template, x + 4)
    vb = template[x + vo:x + vo + vt]
    ao, at, so, step = struct.unpack_from("<4H", vb, 4)
    layout = decompress(vb[ao:ao + at])
    vertices = np.zeros((n, step // 4), "<f4")
    for k, a in attrs.items():
        c, o, _t, _ty = layout[4 * k:4 * k + 4]
        a = np.asarray(a, np.float32).reshape(n, -1)
        if a.shape[1] != c:
            raise ModelError("component count differs from the base model")
        vertices[:, o // 4:o // 4 + c] = a
    if not np.isfinite(vertices).all():
        raise ModelError("invalid coordinates")
    vertex_header = bytearray(vb[:so])
    struct.pack_into("<HI", vertex_header, 10, step, n)
    nvb = bytes(vertex_header) + compress(vertices.tobytes())
    nvb += b"\0" * (-len(nvb) % 4)
    nib = b"XPVI" + struct.pack("<HHI", 0, 12, len(index)) + compress(index.astype("<u2").tobytes())
    nib += b"\0" * (-len(nib) % 4)
    prm = b"XPRM" + struct.pack("<4I", 0x14, len(nvb), 0x14 + len(nvb), len(nib)) + nvb + nib
    info = bytearray(m["info"])
    p = np.asarray(attrs[0], np.float32).reshape(n, -1)[:, :3]
    lo, hi = p.min(0), p.max(0)
    struct.pack_into("<2I", info, 0, name_crc(name), name_crc(material))
    struct.pack_into("<I", info, 12, node_crc)
    struct.pack_into("<I", info, 16, len(index) // 3)
    if priority is not None:
        info[48] = priority & 0xFF
    if palette is not None:
        struct.pack_into("<I", info, 56, len(palette))
    struct.pack_into("<6f", info, 24, *((lo + hi) / 2), *((hi - lo) / 2))
    out = bytearray(template[:x]) + prm
    info_pos = len(out)
    out += info
    spans = []
    for k, (o, t) in enumerate(sections):
        d = name.encode("ascii") + b"\0" if k == 4 else material.encode("ascii") + b"\0" if k == 5 else struct.pack(f"<{len(palette)}I", *palette) if k == 3 and palette is not None else template[o:o + t]
        spans.append((len(out), len(d)))
        out += d
    out += b"\0" * (-len(out) % 4)
    struct.pack_into("<III", out, 4, x, len(prm), info_pos)
    for k, v in enumerate(spans):
        struct.pack_into("<II", out, 0x10 + 8 * k, *v)
    r = read_prm(bytes(out))
    if r["name"] != name or r["material"] != material or len(r["index"]) != len(index):
        raise ModelError("the rebuilt mesh does not read back correctly")
    return bytes(out)


def _guess_game(file_paths):
    s = set(file_paths)
    extensions = {os.path.splitext(c)[1] for c in s}
    if ".xcl" not in extensions and any(c.startswith("data/map/t101g00/") for c in s):
        return "yw2", "town maps found and no .xcl collision"
    if ".xcl" in extensions:
        if any(c.startswith("data/map/t401g00/") for c in s) and any(c.startswith("data/map/t101g00/") for c in s):
            return "yw3", ".xcl collisions and BBQ maps (t401g00)"
        if any("/hackslash/" in c for c in s):
            return "ywb2", ".xcl collisions and hackslash content, without the YW3 town maps"
        return "ywb", ".xcl collisions without the YW3 maps"
    return "?", "unknown content"


class AuraError(Exception):
    pass


TABLE = "data/res/eff/effect_config.cfg.bin"
AURA_MODELS = {"y152900": "Jibanyan S", "y159900": "Komasan S", "y159910": "Komajiro S", "y134020": "Darkyubi", "y221020": "Illuminoct"}
BONES, FOLLOW_MODE = ("c_head", "c_c2", "c_c1"), "MTX_CHARA_OFFS"


def _s32(t):
    v = name_crc(t)
    return v - (1 << 32) if v >> 31 else v


def _effect_path(name):
    return f"data/eff/{name}/{name}.xc"


def _aura_name(model):
    return f"e{model}_90c0"


def _aura_ids(model):
    return {_s32(n + s) for n in [*(f"e{m}_01c0" for m in AURA_MODELS), _aura_name(model)] for s in ("", "_2")}


def _measure_body(p, model):
    A, c = p.main_archive(), f"data/character/{model}/{model}_p00.xc"
    if not re.fullmatch(r"y\d{6}", str(model)) or not p.has_file(A, c):
        raise AuraError("Choose a Yo-kai that has its own model.")
    f = p.container_files(A, c)
    world = world_matrices(f)
    bone = next((o for o in BONES if name_crc(o) in world), None)
    points = [np.asarray(m["attrs"][0])[:, :3] for n in f if n.endswith(".prm") and not is_collision((m := read_prm(f[n]))["name"]) and "col" not in m["name"].rsplit(".", 1)[-1]]
    if not bone or not points:
        raise AuraError("This model has no bone to attach an aura to.")
    q = np.concatenate(points)
    top = float(q[:, 1].max())
    half_width = min(float(np.percentile(np.abs(q[:, 0]), 98)), top * .8)
    return bone, float(np.asarray(world[name_crc(bone)])[3][1]), half_width, top, float(np.percentile(q[:, 2], 98))


def _target_box(p, model, size):
    bone, y, half_width, top, front = _measure_body(p, model)
    return bone, half_width * 1.24 * size, -y, top * 1.37 * size - y, front + top * .125, top * .21


def _transparency(d, new_value=None):
    x = decompress(d[0x54:])
    if len(x) != 68 or x[60:64] != x[64:68]:
        raise AuraError("This aura's transparency is not stored as expected.")
    if new_value is None:
        return struct.unpack_from("<f", x, 64)[0]
    return d[:0x54] + compress(x[:60] + struct.pack("<2f", new_value, new_value))


def _visibility(p, style):
    return round(_transparency(p.container_files(p.main_archive(), _effect_path(f"e{style}_01c0"), True)["000.mtm2"]), 2)


def _build_aura(p, model, style, color, size, visibility=None):
    A = p.main_archive()
    f = dict(p.container_files(A, _effect_path(f"e{style}_01c0"), True))
    bone, half_width, bottom, top, z, depth = _target_box(p, model, size)
    prms = [n for n in sorted(f) if n.endswith(".prm")]
    m = {n: read_prm(f[n]) for n in prms}
    q = np.concatenate([np.asarray(x["attrs"][0])[:, :3] for x in m.values()])
    lo, hi = q.min(0), q.max(0)
    for n, x in m.items():
        a = {k: np.array(v, np.float32) for k, v in x["attrs"].items()}
        s = a[0]
        s[:, 0] *= half_width / max(abs(lo[0]), hi[0])
        s[:, 1] = bottom + (s[:, 1] - lo[1]) * (top - bottom) / (hi[1] - lo[1])
        s[:, 2] = z + (s[:, 2] - lo[2]) * depth / (hi[2] - lo[2])
        if color:
            a[1][:, :3] = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        if visibility and visibility > 1:
            a[1][:, 3] = np.minimum(1, a[1][:, 3] * visibility)
        f[n] = build_prm(f[n], x["name"], x["material"], struct.unpack_from("<I", x["info"], 12)[0], a, x["index"])
    if visibility is not None:
        f["000.mtm2"] = _transparency(f["000.mtm2"], min(1, visibility))
    box = {name_crc("bb_size_x"): half_width / max(abs(lo[0]), hi[0]), name_crc("bb_size_y"): (top - bottom) / (hi[1] - lo[1]),
             name_crc("bb_size_z"): (z + depth) / hi[2]}
    for n in f:
        if n.endswith(".cmn") and len(f[n]) == 12:
            v, h, r = struct.unpack("<fIi", f[n])
            if h in box:
                f[n] = struct.pack("<fIi", v * box[h], h, r)
    return bone, build_xpck(f, p.file_data(A, _effect_path(f"e{style}_01c0")))


def _find_group(t, model):
    v = _s32(model + "_p00")
    i = next((i for i, e in enumerate(t.entries) if e["name"] == "EFFECT_LOAD_CONFIG_BEGIN" and e["p"][0][1] == v), None)
    return None if i is None else (i, next(j for j in range(i, len(t.entries)) if t.entries[j]["name"] == "EFFECT_LOAD_CONFIG_END"))


def _remove_aura(t, model):
    g, aura_ids = _find_group(t, model), _aura_ids(model)
    n = len(t.entries)
    if g:
        i, j = g
        t.entries[i + 1:j] = [e for e in t.entries[i + 1:j] if e["p"][0][1] not in aura_ids]
        j -= n - len(t.entries)
        if j == i + 1:
            del t.entries[i:j + 1]
        else:
            t.entries[i]["p"][1][1] = j - i - 1
    own_ids = {_s32(_aura_name(model) + s) for s in ("", "_2")}
    t.entries[:] = [e for e in t.entries if e["name"] != "EFFECT_CONFIG" or e["p"][1][1] not in own_ids]
    return len(t.entries) != n


def _update_counts(t):
    for name, counter_name in (("EFFECT_CONFIG", "EFFECT_CONFIG_BEGIN"), ("EFFECT_LOAD_CONFIG_BEGIN", "EFFECT_LOAD_CONFIG_NUM"), ("EFFECT_ATTACH_INFO", "EFFECT_ATTACH_LIST_BEGIN")):
        t.find_rows(counter_name)[0]["p"][0][1] = len(t.find_rows(name))


def _attach_index(t, bone):
    v = [_s32(bone), _s32(FOLLOW_MODE)]
    l = t.find_rows("EFFECT_ATTACH_INFO")
    k = next((i for i, e in enumerate(l) if [x[1] for x in e["p"]] == v), None)
    if k is None:
        t.entries.insert(t.entries.index(l[-1]) + 1, t.make_row("EFFECT_ATTACH_INFO", *v))
        k = len(l)
    return k


def read_data(p, model):
    A = p.main_archive()
    _measure_body(p, model)
    t = Table(p.file_data(A, TABLE))
    g = _find_group(t, model)
    loaded = {e["p"][0][1] for e in t.entries[g[0] + 1:g[1]]} if g else set()
    ours = _s32(_aura_name(model)) in loaded
    styles = [{"id": m, "name": n, "visibility": _visibility(p, m)} for m, n in AURA_MODELS.items() if p.has_file(A, _effect_path(f"e{m}_01c0"))]
    return {"aura": "studio" if ours else "game" if loaded & _aura_ids(model) else None, "styles": styles,
            "settings": p.d.get("auras", {}).get(model) if ours else None}


def set_aura(p, model, style=None, color=None, size=1, visibility=None):
    A = p.main_archive()
    c = _effect_path(_aura_name(model))
    t = Table(p.file_data(A, TABLE))
    if not style:
        _measure_body(p, model)
        if not _remove_aura(t, model):
            raise AuraError("This Yo-kai has no aura.")
        _update_counts(t)
        p.d.setdefault("auras", {}).pop(model, None)
        d, o = t.data_bytes(), Table(p.file_data(A, TABLE, original=True))
        if [(e["crc"], e["p"]) for e in Table(d).entries] == [(e["crc"], e["p"]) for e in o.entries]:
            d = None
        p.apply_changes([(A, TABLE, None, d), *([(A, c, None, None)] if p.has_file(A, c) else [])], f"Aura removed from {model}")
        return read_data(p, model)
    if style not in AURA_MODELS or not p.has_file(A, _effect_path(f"e{style}_01c0")):
        raise AuraError("Choose one of the game's auras.")
    if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(color)):
        raise AuraError("Invalid color.")
    try:
        size = float(size or 1)
    except (TypeError, ValueError):
        raise AuraError("Aura size: enter a number.") from None
    if not .5 <= size <= 2:
        raise AuraError("Aura size: from 0.5 to 2.")
    try:
        visibility = None if visibility in (None, "") else float(visibility)
    except (TypeError, ValueError):
        raise AuraError("Aura visibility: enter a number.") from None
    if visibility is not None and not .05 <= visibility <= 2:
        raise AuraError("Aura visibility: from 5 to 200%.")
    try:
        bone, d = _build_aura(p, model, style, color, size, visibility)
    except (ModelError, ArchiveError) as e:
        raise AuraError(f"This model can't have an aura: {e}.") from None
    _remove_aura(t, model)
    k = _attach_index(t, bone)
    name, template_id = _aura_name(model), _s32(f"e{style}_01c0")
    l = []
    for s in ("", "_2"):
        e = next(e for e in t.find_rows("EFFECT_CONFIG") if e["p"][1][1] == (_s32(f"e{style}_01c0{s}") if s else template_id))
        n = {"crc": e["crc"], "name": e["name"], "p": [list(x) for x in e["p"]]}
        n["p"][0][1:], n["p"][1][1], n["p"][3][1:] = [(name + s).encode(), None], _s32(name + s), [f"{name}/{name}.xc".encode(), None]
        l.append(n)
    i = next(i for i, e in enumerate(t.entries) if e["name"] == "EFFECT_CONFIG_END")
    t.entries[i:i] = l
    new_rows = [t.make_row("EFFECT_LOAD_CONFIG", _s32(name), k, 1), t.make_row("EFFECT_LOAD_CONFIG", _s32(name + "_2"), k + 1, 0)]
    g = _find_group(t, model)
    if g:
        t.entries[g[1]:g[1]] = new_rows
        t.entries[g[0]]["p"][1][1] += 2
    else:
        i = max(i for i, e in enumerate(t.entries) if e["name"] == "EFFECT_LOAD_CONFIG_END") + 1
        t.entries[i:i] = [t.make_row("EFFECT_LOAD_CONFIG_BEGIN", _s32(model + "_p00"), 2), *new_rows, t.make_row("EFFECT_LOAD_CONFIG_END")]
    _update_counts(t)
    p.d.setdefault("auras", {})[model] = {"style": style, "color": color or None, "size": size, **({"visibility": visibility} if visibility is not None else {})}
    p.apply_changes([(A, TABLE, None, t.data_bytes()), (A, c, None, d)], f"Aura of {AURA_MODELS[style]} given to {model}")
    return read_data(p, model)


MAIN_FA = "yw2_a.fa"


class _Game:

    def __init__(self, archive, folder=None):
        self.archive, self.folder, self.added_files, self.d = archive, folder, {}, {}

    def main_archive(self):
        return MAIN_FA

    def has_file(self, _s, c):
        return c in self.added_files or c in self.archive.entries

    def file_data(self, _s, c, original=False):
        if not original and c in self.added_files:
            return self.added_files[c]
        if not original and self.folder and os.path.isfile(os.path.join(self.folder, c)):
            with open(os.path.join(self.folder, c), "rb") as f:
                return f.read()
        return self.archive.read_data(c)

    def container_files(self, s, c, original=False):
        return extract_xpck(self.file_data(s, c, original))

    def apply_changes(self, l, _label):
        self.added_files.update({c: d for _s, c, _i, d in l if d is not None})


def read_yokai(file_path):
    with open(file_path, "rb") as f:
        if f.read(4) != b"XPCK":
            raise AuraError("This is not a Yo-kai file. It should look like y152000_p00.xc.")
        f.seek(0)
        d = f.read()
    m = re.search(r"(y\d{6})(_p\d\d)?", os.path.basename(file_path).lower())
    if m:
        return m[1], m[1] + (m[2] or "_p00"), d
    names = set()
    for n, x in extract_xpck(d).items():
        if n == "RES.bin":
            try:
                x = decompress(x)
            except Exception:
                pass
            names |= set(re.findall(rb"y\d{6}", x))
    if len(names) != 1:
        raise AuraError("Unknown Yo-kai. Keep the original file name, for example y152000_p00.xc.")
    m = names.pop().decode()
    return m, m + "_p00", d


def read_fa(file_path):
    a = Arc0(file_path)
    if _guess_game(a.entries)[0] != "yw2" or TABLE not in a.entries:
        raise AuraError("Please select the yw2_a.fa file from Yo-kai Watch 2.")
    return a


def file_stamp(file_path):
    s = os.stat(file_path)
    return [s.st_size, s.st_mtime_ns]


def prepare(archive, yokai, color, size, opacity, folder=None):
    model, name, data_bytes = read_yokai(yokai)
    p = _Game(archive, folder)
    c = f"data/character/{model}/{name}.xc"
    if not p.has_file(MAIN_FA, c) or p.file_data(MAIN_FA, c) != data_bytes:
        p.added_files[c] = data_bytes
    if not p.has_file(MAIN_FA, f"data/character/{model}/{model}_p00.xc"):
        raise AuraError(f"Choose the Yo-kai's model file: {model}_p00.xc.")
    style = next((m for m in AURA_MODELS if p.has_file(MAIN_FA, _effect_path(f"e{m}_01c0"))), None)
    if not style:
        raise AuraError("This version of the game does not contain any aura.")
    set_aura(p, model, style, color, size, opacity)
    return p.added_files


def extract_files(yokai, fa, color, size, opacity, base_folder, known_stamp=None, report=lambda t, x=None: None):
    report("Extracting…")
    archive = read_fa(fa)
    t = file_stamp(fa)
    if known_stamp and known_stamp[1] == t and os.path.isdir(known_stamp[0]):
        folder = known_stamp[0]
    else:
        folder, k = base_folder, 1
        while os.path.exists(folder):
            k += 1
            folder = f"{base_folder} {k}"
    added_files = prepare(archive, yokai, color, size, opacity, folder)
    written_files = []
    try:
        for c, d in added_files.items():
            f = os.path.join(folder, *c.split("/"))
            os.makedirs(os.path.dirname(f), exist_ok=True)
            written_files.append(f)
            with open(f + ".tmp", "wb") as g:
                g.write(d)
        for f in written_files:
            os.replace(f + ".tmp", f)
    except OSError:
        raise AuraError(f"Can't write to this folder: {folder}") from None
    finally:
        for f in written_files:
            if os.path.exists(f + ".tmp"):
                os.remove(f + ".tmp")
    return [folder, t]


def install(yokai, fa, color, size, opacity, known_stamp=None, report=lambda t, x=None: None):
    tmp = fa + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    archive = read_fa(fa)
    front = file_stamp(fa)
    if shutil.disk_usage(os.path.dirname(os.path.abspath(fa))).free < archive.size * 1.05:
        raise AuraError(f"Not enough disk space: {archive.size * 1.05 / 1e9:.1f} GB of free space needed.")
    added_files = prepare(archive, yokai, color, size, opacity)
    try:
        archive.rewrite(tmp, added_files, lambda x: report("Installing…", x))
        report("Checking…")
        archive.check_copy(tmp, added_files)
        if file_stamp(fa) != front:
            raise AuraError("The .fa file changed during the installation. Please try again.")
        if front == known_stamp:
            os.replace(tmp, fa)
        else:
            backup, k = fa + ".bak", 1
            while os.path.exists(backup):
                k += 1
                backup = f"{fa}.bak{k}"
            os.rename(fa, backup)
            try:
                os.rename(tmp, fa)
            except OSError:
                os.rename(backup, fa)
                raise
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return file_stamp(fa)


HERE = os.path.dirname(os.path.abspath(__file__))
OUTPUT_FOLDER = os.path.join(HERE, "Modified files")
SETTINGS_FILE = os.path.join(HERE, "settings.json")
KNOWN_ERRORS = (AuraError, ArchiveError, ModelError)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Aura Yo-kai")
        self.resizable(False, False)
        self.yokai, self.color, self.messages = None, "#ffda8e", queue.Queue()
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                self.r = json.load(f)
        except (OSError, ValueError):
            self.r = {}
        c = ttk.Frame(self, padding=20)
        c.grid()
        c.columnconfigure(1, weight=1, minsize=260)
        self.b_yokai = ttk.Button(c, text="Choose the Yo-kai .xc…", command=self.choose_yokai)
        self.b_yokai.grid(row=0, column=0, columnspan=2, sticky="ew", ipady=6)
        self.b_fa = ttk.Button(c, text="Choose the .fa…", command=self.choose_fa)
        self.b_fa.grid(row=1, column=0, columnspan=2, sticky="ew", ipady=6, pady=(8, 0))
        ttk.Label(c, text="Color").grid(row=2, column=0, sticky="w", pady=(18, 6), padx=(0, 16))
        self.b_color = tk.Button(c, bg=self.color, activebackground=self.color, relief="solid", bd=1, cursor="hand2", command=self.choose_color)
        self.b_color.grid(row=2, column=1, sticky="ew", pady=(18, 6))
        self.size_var, self.s_size, self.l_size = self.make_slider(c, 3, "Size", 50, 200, 100)
        self.opacity_var, self.s_opacity, self.l_opacity = self.make_slider(c, 4, "Opacity", 5, 200, 70)
        ttk.Label(c, text="Output").grid(row=5, column=0, sticky="nw", pady=6, padx=(0, 16))
        t = ttk.Frame(c)
        t.grid(row=5, column=1, sticky="w", pady=6)
        self.files_only_var = tk.BooleanVar(value=bool(self.r.get("files_only")))
        self.choices = [ttk.Radiobutton(t, text=n, value=v, variable=self.files_only_var, command=self.refresh) for n, v in (("Modified .fa", False), ("Modified files only", True))]
        for b in self.choices:
            b.grid(sticky="w")
        self.b_ok = ttk.Button(c, command=self.install, state="disabled")
        self.b_ok.grid(row=6, column=0, columnspan=2, sticky="ew", ipady=6, pady=(18, 8))
        self.bar = ttk.Progressbar(c, maximum=1)
        self.bar.grid(row=7, column=0, columnspan=2, sticky="ew")
        self.status = ttk.Label(c, text="", wraplength=360, justify="left")
        self.status.grid(row=8, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.refresh()
        if len(sys.argv) > 1:
            self.open_yokai(sys.argv[1])

    def make_slider(self, c, grid_row, caption, lowest, limit, new_value):
        ttk.Label(c, text=caption).grid(row=grid_row, column=0, sticky="w", pady=6, padx=(0, 16))
        t = ttk.Frame(c)
        t.grid(row=grid_row, column=1, sticky="ew", pady=6)
        t.columnconfigure(0, weight=1)
        v = tk.DoubleVar(value=new_value)
        l = ttk.Label(t, text=f"{new_value}%", width=6, anchor="e")
        l.grid(row=0, column=1)
        s = ttk.Scale(t, from_=lowest, to=limit, variable=v, command=lambda x: l.config(text=f"{round(float(x))}%"))
        s.grid(row=0, column=0, sticky="ew")
        return v, s, l

    def refresh(self):
        if self.yokai:
            self.b_yokai.config(text=os.path.basename(self.yokai))
        if os.path.exists(self.r.get("fa", "")):
            self.b_fa.config(text=os.path.join(os.path.basename(os.path.dirname(self.r["fa"])), os.path.basename(self.r["fa"])))
        if self.yokai and os.path.exists(self.r.get("fa", "")):
            self.b_ok.config(state="normal")
        self.b_ok.config(text="Get the modified files" if self.files_only_var.get() else "Install into the .fa")
        self.status.config(text="")

    def save_settings(self):
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(self.r, f, ensure_ascii=False, indent=1)

    def choose_yokai(self):
        f = filedialog.askopenfilename(parent=self, title="Yo-kai file", filetypes=[("Yo-kai (.xc)", "*.xc")])
        if f:
            self.open_yokai(f)

    def open_yokai(self, f):
        try:
            read_yokai(f)
        except Exception as e:
            messagebox.showerror("Aura Yo-kai", str(e) if isinstance(e, KNOWN_ERRORS) else f"This file can't be read ({e}).", parent=self)
            return
        self.yokai = f
        self.refresh()

    def choose_fa(self):
        f = filedialog.askopenfilename(parent=self, title="Yo-kai Watch 2 .fa file", filetypes=[("yw2_a.fa", "*.fa")])
        if f:
            self.open_fa(f)

    def open_fa(self, f):
        try:
            read_fa(f)
        except Exception as e:
            messagebox.showerror("Aura Yo-kai", str(e) if isinstance(e, KNOWN_ERRORS) else f"This file can't be read ({e}).", parent=self)
            return
        if self.r.get("fa") != f:
            self.r = {"fa": f, "files_only": self.files_only_var.get()}
            self.save_settings()
        self.refresh()

    def choose_color(self):
        c = colorchooser.askcolor(self.color, parent=self, title="Aura color")[1]
        if c:
            self.color = c
            self.b_color.config(bg=c, activebackground=c)

    def install(self):
        self.set_enabled(False)
        self.r["files_only"] = files_only = self.files_only_var.get()
        a = (self.yokai, self.r["fa"], self.color, round(self.size_var.get()) / 100, round(self.opacity_var.get()) / 100)
        a += (OUTPUT_FOLDER, self.r.get("extracted")) if files_only else (self.r.get("file_stamp"),)
        threading.Thread(target=self._work, args=(files_only, *a), daemon=True).start()
        self.poll()

    def _work(self, files_only, *a):
        try:
            self.messages.put(("finished", (extract_files if files_only else install)(*a, lambda t, x=None: self.messages.put(("report", t, x))), files_only))
        except KNOWN_ERRORS as e:
            self.messages.put(("error", str(e), None))
        except PermissionError:
            self.messages.put(("error", "The .fa file is locked. Close the emulator if it is open, then try again.", None))
        except Exception as e:
            self.messages.put(("error", f"Something went wrong: {type(e).__name__}, {e}", None))

    def set_enabled(self, enabled):
        for b in (self.b_yokai, self.b_color, self.s_size, self.s_opacity, self.b_ok, self.b_fa, *self.choices):
            b.config(state="normal" if enabled else "disabled")

    def poll(self):
        end = False
        while not self.messages.empty():
            kind, t, x = self.messages.get()
            if kind == "report":
                self.status.config(text=t)
                self.bar.config(value=1 if x is None else x)
                continue
            end = True
            self.set_enabled(True)
            self.bar.config(value=0)
            if kind == "error":
                self.status.config(text="")
                messagebox.showerror("Aura Yo-kai", t, parent=self)
            elif x:
                self.r["extracted"] = t
                self.save_settings()
                self.status.config(text=f"Done! The modified files are in: {t[0]}")
                os.startfile(t[0])
            else:
                self.r["file_stamp"] = t
                self.save_settings()
                self.status.config(text="Done! The aura is installed in the .fa.")
        if not end:
            self.after(80, self.poll)


if __name__ == "__main__":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (OSError, AttributeError):
        pass
    App().mainloop()

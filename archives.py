"""The two kinds of archives of the game.

ARC0 (.fa): the big archive that holds all the game files.
XPCK (.xc): a small container, for example one Yo-kai model or one effect.
"""
import os
import re
import struct
import zlib

from game_compression import compress, decompress

# The .fa is about 1 GB, so it is copied in pieces of 8 MB.
BLOCK_SIZE = 8 << 20
# File names allowed for new files in the .fa.
PATH_RE = re.compile(r"(?:[A-Za-z0-9_\-]+/)*[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)+")


class ArchiveError(Exception):
    pass


# Reads a name that ends with a zero byte.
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


# The game's .fa archive. The file on disk is never changed by this class: rewrite() makes a new one.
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
        # Path in the game -> (position, size, row in the file table).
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

    # Returns the bytes of one file of the archive.
    def read_data(self, file_path):
        e = self.entries.get(file_path)
        if e is None:
            raise ArchiveError(f"file missing from the archive: {file_path}")
        with open(self.file_path, "rb") as f:
            f.seek(e[0])
            return f.read(e[1])

    # Builds the tables again with new files in them (and new folders if needed).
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
            # The game finds files by the CRC32 of their name, so two files can't share the same one.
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

    # Builds the start of the new archive. Changed files are added at the end, so nothing else moves.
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

    # Writes a new archive: new header, original data, then the changed files.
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

    # Reads the new archive again and makes sure that only the wanted files are different.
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


# Lists the files of an XPCK container: (name, position, size, number).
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


# Returns all the files of a container as {name: bytes}.
def extract_xpck(d):
    return {n: d[o:o + t] for n, o, t, _ in read_xpck(d)}


# Builds a container from {name: bytes}.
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

"""Reads and writes the game's data tables (.cfg.bin, also called t2b)."""
import struct
import zlib


class TableError(Exception):
    pass


# A table is a list of rows. Each row has a name and values: "s" text, "i" integer or "f" decimal number.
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
        # The footer holds the row names. It is kept as is unless a new kind of row is added.
        self.footer = bytes(b[ko:])
        for e in self.entries:
            e["name"] = self.names.get(e["crc"], f"{e['crc']:08x}")
        self.text_encoding = "utf-8"
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            self.text_encoding = "cp932"

    # All the rows with this name.
    def find_rows(self, name):
        return [e for e in self.entries if e["name"] == name]

    # Changes one value and keeps its type.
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

    # Makes a new row. It still has to be added to self.entries.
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

    # Turns the table back into bytes. A table that was not changed gives the same bytes.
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

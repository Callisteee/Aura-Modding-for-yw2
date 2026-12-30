"""Reads and writes the 3D meshes (.prm), and reads the bones (.mbn)."""
import re
import struct
import zlib

import numpy as np

from game_compression import compress, decompress


class ModelError(Exception):
    pass


def _decode_name(b):
    b = b.split(b"\0", 1)[0]
    try:
        return b.decode("ascii")
    except UnicodeDecodeError:
        return b.decode("cp932", "replace")


# Reads a mesh. attrs[0] = positions, attrs[1] = colors (red, green, blue, opacity).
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
    # Triangle strips are turned into separate triangles.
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


# Collision meshes are invisible and must not be measured.
def is_collision(name):
    return bool(RE_COL.search(name.split(".")[0]))


# Position of every bone in the model. In the files, each bone is placed relative to its parent.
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


# The game identifies names by their CRC32.
def name_crc(t):
    return zlib.crc32(t.encode("ascii"))


# Builds a mesh from new vertices, using an existing mesh as the template.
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
    # Reads the result again to make sure it is valid.
    r = read_prm(bytes(out))
    if r["name"] != name or r["material"] != material or len(r["index"]) != len(index):
        raise ModelError("the rebuilt mesh does not read back correctly")
    return bytes(out)

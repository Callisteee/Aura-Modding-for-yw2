"""Makes an aura for a Yo-kai.

An aura is a separate effect of the game. This file copies one of the game's own auras,
fits it to the Yo-kai's body, changes its color, size and opacity, then declares it in the effect table.
"""
import re
import struct

import numpy as np

from archives import ArchiveError, build_xpck
from game_compression import compress, decompress
from meshes import ModelError, build_prm, is_collision, name_crc, read_prm, world_matrices
from tables import Table


class AuraError(Exception):
    pass


# The table that tells the game which effect goes on which Yo-kai.
TABLE = "data/res/eff/effect_config.cfg.bin"
# The Yo-kai that already have an aura in the game. The first one found is used as the template.
AURA_MODELS = {"y152900": "Jibanyan S", "y159900": "Komasan S", "y159910": "Komajiro S", "y134020": "Darkyubi", "y221020": "Illuminoct"}
# Bones the aura can follow (the head first), and how it follows them.
BONES, FOLLOW_MODE = ("c_head", "c_c2", "c_c1"), "MTX_CHARA_OFFS"


# The table stores the CRC32 as a signed number.
def _s32(t):
    v = name_crc(t)
    return v - (1 << 32) if v >> 31 else v


def _effect_path(name):
    return f"data/eff/{name}/{name}.xc"


# Name of the new aura. The game's own auras end with 01c0, so 90c0 replaces nothing.
def _aura_name(model):
    return f"e{model}_90c0"


def _aura_ids(model):
    return {_s32(n + s) for n in [*(f"e{m}_01c0" for m in AURA_MODELS), _aura_name(model)] for s in ("", "_2")}


# Measures the Yo-kai: bone, height of the bone, half width, top and front.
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


# Box the aura has to fill. The ratios come from the game's own auras.
def _target_box(p, model, size):
    bone, y, half_width, top, front = _measure_body(p, model)
    return bone, half_width * 1.24 * size, -y, top * 1.37 * size - y, front + top * .125, top * .21


# Reads the opacity of an aura, or returns the file with a new one.
def _transparency(d, new_value=None):
    x = decompress(d[0x54:])
    if len(x) != 68 or x[60:64] != x[64:68]:
        raise AuraError("This aura's transparency is not stored as expected.")
    if new_value is None:
        return struct.unpack_from("<f", x, 64)[0]
    return d[:0x54] + compress(x[:60] + struct.pack("<2f", new_value, new_value))


def _visibility(p, style):
    return round(_transparency(p.container_files(p.main_archive(), _effect_path(f"e{style}_01c0"), True)["000.mtm2"]), 2)


# Copies the template aura, then fits it to the body and applies the color and opacity.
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
        # The material can't go above 100%, so the edges are made denser instead.
        if visibility and visibility > 1:
            a[1][:, 3] = np.minimum(1, a[1][:, 3] * visibility)
        f[n] = build_prm(f[n], x["name"], x["material"], struct.unpack_from("<I", x["info"], 12)[0], a, x["index"])
    if visibility is not None:
        f["000.mtm2"] = _transparency(f["000.mtm2"], min(1, visibility))
    # The effect also has its own size settings: they must follow the new shape.
    box = {name_crc("bb_size_x"): half_width / max(abs(lo[0]), hi[0]), name_crc("bb_size_y"): (top - bottom) / (hi[1] - lo[1]),
             name_crc("bb_size_z"): (z + depth) / hi[2]}
    for n in f:
        if n.endswith(".cmn") and len(f[n]) == 12:
            v, h, r = struct.unpack("<fIi", f[n])
            if h in box:
                f[n] = struct.pack("<fIi", v * box[h], h, r)
    return bone, build_xpck(f, p.file_data(A, _effect_path(f"e{style}_01c0")))


# First and last rows of the effects loaded with this Yo-kai.
def _find_group(t, model):
    v = _s32(model + "_p00")
    i = next((i for i, e in enumerate(t.entries) if e["name"] == "EFFECT_LOAD_CONFIG_BEGIN" and e["p"][0][1] == v), None)
    return None if i is None else (i, next(j for j in range(i, len(t.entries)) if t.entries[j]["name"] == "EFFECT_LOAD_CONFIG_END"))


# Removes the aura rows of this Yo-kai, so that a new aura replaces the old one.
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


# The table contains its own row counts: they must stay correct.
def _update_counts(t):
    for name, counter_name in (("EFFECT_CONFIG", "EFFECT_CONFIG_BEGIN"), ("EFFECT_LOAD_CONFIG_BEGIN", "EFFECT_LOAD_CONFIG_NUM"), ("EFFECT_ATTACH_INFO", "EFFECT_ATTACH_LIST_BEGIN")):
        t.find_rows(counter_name)[0]["p"][0][1] = len(t.find_rows(name))


# Number of the "follow this bone" row. It is added if it does not exist.
def _attach_index(t, bone):
    v = [_s32(bone), _s32(FOLLOW_MODE)]
    l = t.find_rows("EFFECT_ATTACH_INFO")
    k = next((i for i, e in enumerate(l) if [x[1] for x in e["p"]] == v), None)
    if k is None:
        t.entries.insert(t.entries.index(l[-1]) + 1, t.make_row("EFFECT_ATTACH_INFO", *v))
        k = len(l)
    return k


# Current aura of a Yo-kai and available templates.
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


# Gives an aura to a Yo-kai. Without a style, removes it.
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
    # An aura is made of two effects: the main one and "_2". Both rows are copied from the template.
    for s in ("", "_2"):
        e = next(e for e in t.find_rows("EFFECT_CONFIG") if e["p"][1][1] == (_s32(f"e{style}_01c0{s}") if s else template_id))
        n = {"crc": e["crc"], "name": e["name"], "p": [list(x) for x in e["p"]]}
        n["p"][0][1:], n["p"][1][1], n["p"][3][1:] = [(name + s).encode(), None], _s32(name + s), [f"{name}/{name}.xc".encode(), None]
        l.append(n)
    i = next(i for i, e in enumerate(t.entries) if e["name"] == "EFFECT_CONFIG_END")
    t.entries[i:i] = l
    # Then the Yo-kai is told to load both effects.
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

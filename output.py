"""Reads the chosen files and writes the result: a modified .fa, or only the modified files."""
import os
import re
import shutil

from archives import Arc0, extract_xpck
from aura import AURA_MODELS, TABLE, AuraError, _effect_path, set_aura
from game_compression import decompress

MAIN_FA = "yw2_a.fa"


# Recognizes the game from the files in the archive.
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


# The files as the aura code sees them: changed files first, then the output folder, then the .fa.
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


# Returns the model (y152000), the file name (y152000_p00) and the bytes of a .xc.
def read_yokai(file_path):
    with open(file_path, "rb") as f:
        if f.read(4) != b"XPCK":
            raise AuraError("This is not a Yo-kai file. It should look like y152000_p00.xc.")
        f.seek(0)
        d = f.read()
    m = re.search(r"(y\d{6})(_p\d\d)?", os.path.basename(file_path).lower())
    if m:
        return m[1], m[1] + (m[2] or "_p00"), d
    # The file was renamed: its number may still be written inside.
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


# Opens the .fa and checks that it is the right one. Changes nothing.
def read_fa(file_path):
    a = Arc0(file_path)
    if _guess_game(a.entries)[0] != "yw2" or TABLE not in a.entries:
        raise AuraError("Please select the yw2_a.fa file from Yo-kai Watch 2.")
    return a


# Size and date of a file, to know if it changed since last time.
def file_stamp(file_path):
    s = os.stat(file_path)
    return [s.st_size, s.st_mtime_ns]


# Makes the aura and returns the changed files as {path in the game: bytes}. Writes nothing.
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


# Output "Modified files only": writes the changed files into a folder. The .fa is only read.
def extract_files(yokai, fa, color, size, opacity, base_folder, known_stamp=None, report=lambda t, x=None: None):
    report("Extracting…")
    archive = read_fa(fa)
    t = file_stamp(fa)
    # Same .fa as last time: the auras add up in the same folder. Otherwise a new folder is made.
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


# Output "Modified .fa": writes a complete new .fa, checks it, then puts it in place of the old one.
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
        # This .fa was made by this program: it can be replaced. Any other .fa is kept as a .bak first.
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

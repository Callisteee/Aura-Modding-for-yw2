"""Aura Yo-kai: the window of the program. Start it with Aura_Yo-kai.bat."""
import json
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from archives import ArchiveError
from aura import AuraError
from meshes import ModelError
from output import extract_files, install, read_fa, read_yokai

HERE = os.path.dirname(os.path.abspath(__file__))
OUTPUT_FOLDER = os.path.join(HERE, "Modified files")
SETTINGS_FILE = os.path.join(HERE, "settings.json")
# Errors with a clear message, shown as they are.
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
        # The last three numbers are: lowest value, highest value, value at start (in %).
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
        # A .xc was dropped on the .bat file.
        if len(sys.argv) > 1:
            self.open_yokai(sys.argv[1])

    # One line of the window: a name, a slider and its value.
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

    # Shows the chosen files and turns the button on when both are there.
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

    # The work runs in the background so that the window does not freeze.
    def install(self):
        self.set_enabled(False)
        self.r["files_only"] = files_only = self.files_only_var.get()
        a = (self.yokai, self.r["fa"], self.color, round(self.size_var.get()) / 100, round(self.opacity_var.get()) / 100)
        a += (OUTPUT_FOLDER, self.r.get("extracted")) if files_only else (self.r.get("file_stamp"),)
        threading.Thread(target=self._work, args=(files_only, *a), daemon=True).start()
        self.poll()

    # Runs in the background. It can't touch the window, so it sends messages to poll().
    def _work(self, files_only, *a):
        try:
            self.messages.put(("finished", (extract_files if files_only else install)(*a, lambda t, x=None: self.messages.put(("report", t, x))), files_only))
        except KNOWN_ERRORS as e:
            self.messages.put(("error", str(e), None))
        except PermissionError:
            self.messages.put(("error", "The .fa file is locked. Close the emulator if it is open, then try again.", None))
        except Exception as e:
            self.messages.put(("error", f"Something went wrong: {type(e).__name__}, {e}", None))

    # Locks the window during the work.
    def set_enabled(self, enabled):
        for b in (self.b_yokai, self.b_color, self.s_size, self.s_opacity, self.b_ok, self.b_fa, *self.choices):
            b.config(state="normal" if enabled else "disabled")

    # Reads the messages from the background work, about 12 times per second.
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
        # Sharp text on high-resolution screens.
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (OSError, AttributeError):
        pass
    App().mainloop()

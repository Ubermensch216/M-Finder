"""Dialogs: options, advanced search, batch rename, statistics, run history, bookmark & filter organisers."""

from __future__ import annotations

import os
import re
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont
from typing import TYPE_CHECKING

from . import i18n, service, theme, winshell
from .engine import is_admin
from .fmt import format_size, format_time, split_ext, split_stem
from .i18n import _
from .index import FILE_ATTRIBUTE_DIRECTORY
from .theme import COLORS
from .tray import parse_hotkey

if TYPE_CHECKING:  # pragma: no cover
    from .gui import Controller

_BAD_FILENAME_CHARS = set('<>:"/\\|?*')


def ask_text(parent, title: str, prompt: str, initial: str = "") -> str | None:
    s = simpledialog.askstring(title, prompt, initialvalue=initial, parent=parent)
    return s.strip() if s and s.strip() else None


def center_on(dlg: tk.Toplevel, parent) -> None:
    """Place ``dlg`` at the centre of ``parent`` (kept inside the screen) and show it."""
    dlg.update_idletasks()
    w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
    try:
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
    except tk.TclError:
        dlg.deiconify()
        return
    x = px + (pw - w) // 2
    y = py + (ph - h) // 2
    x = max(0, min(x, dlg.winfo_screenwidth() - w))
    y = max(0, min(y, dlg.winfo_screenheight() - h))
    dlg.geometry(f"+{x}+{y}")
    dlg.deiconify()


_MOD_KEYSYMS = {
    "Control_L": "ctrl", "Control_R": "ctrl", "Alt_L": "alt", "Alt_R": "alt",
    "Shift_L": "shift", "Shift_R": "shift", "Win_L": "win", "Win_R": "win",
    "Super_L": "win", "Super_R": "win",
}
_MOD_ORDER = ("ctrl", "alt", "shift", "win")
_MOD_STATE = (("ctrl", 0x0004), ("shift", 0x0001), ("alt", 0x20000))  # Tk event.state bits on Windows
_MOD_TITLE = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}


def hotkey_text(spec: str) -> str:
    """'ctrl+alt+f' -> 'Ctrl + Alt + F' (empty stays empty)."""
    mods, key = [], ""
    for part in (p.strip().lower() for p in spec.split("+") if p.strip()):
        if part == "control":
            part = "ctrl"
        if part in _MOD_TITLE:
            mods.append(part)
        else:
            key = part.upper() if len(part) <= 3 or part == "space" else part
            key = "Space" if part == "space" else key
    mods.sort(key=_MOD_ORDER.index)
    return " + ".join([_MOD_TITLE[m] for m in mods] + ([key] if key else []))


def hotkey_key_token(keysym: str, keycode: int = 0) -> str | None:
    """Tk keysym/keycode -> the key part of a hotkey spec ('f', '5', 'f9', 'space'), None if unsupported."""
    if len(keysym) == 1 and keysym.isalnum() and keysym.isascii():
        return keysym.lower()
    if keysym == "space":
        return "space"
    if keysym[:1] in ("F", "f") and keysym[1:].isdigit() and 1 <= int(keysym[1:]) <= 24:
        return keysym.lower()
    # Windows Korean IME reports keysym="??" for A-Z; fall back to virtual keycode.
    if 0x41 <= keycode <= 0x5A:
        return chr(keycode).lower()
    if 0x30 <= keycode <= 0x39:
        return chr(keycode)
    if 0x70 <= keycode <= 0x87:
        return f"f{keycode - 0x70 + 1}"
    if keycode == 0x20:
        return "space"
    return None


class HotkeyBox(ttk.Frame):
    """Hotkey picker: click it, then press the keys one at a time (modifiers first, then one key)."""

    def __init__(self, parent, var: tk.StringVar, label: str) -> None:
        super().__init__(parent)
        self.var = var
        self.capturing = False
        self.pending: list[str] = []
        row = ttk.Frame(self)
        row.pack(fill="x")
        ttk.Label(row, text=label, width=28).pack(side="left")
        self.shown = tk.StringVar()
        self.entry = ttk.Entry(row, textvariable=self.shown, width=22, state="readonly", cursor="hand2")
        self.entry.pack(side="left")
        ttk.Button(row, text=_("Clear"), width=6, command=self.clear).pack(side="left", padx=6)
        self.hint = ttk.Label(self, foreground=COLORS["dim"], wraplength=440, justify="left")
        self.hint.pack(anchor="w", pady=(2, 0))
        self.entry.bind("<Button-1>", self._click)
        self.entry.bind("<FocusIn>", lambda e: self._begin())
        self.entry.bind("<FocusOut>", lambda e: self._end())
        self.entry.bind("<KeyPress>", self._key)
        self._end()

    def _click(self, _e) -> str:
        self.entry.focus_set()
        self._begin()
        return "break"

    def _begin(self) -> None:
        if not self.capturing:
            self.capturing, self.pending = True, []
        self._refresh()

    def _end(self) -> None:
        self.capturing, self.pending = False, []
        self._refresh()

    def _refresh(self, hint: str = "") -> None:
        if self.capturing:
            hint = hint or _("Press the keys one at a time: Ctrl / Alt / Shift, then a key. Esc cancels, Backspace undoes.")
            text = " + ".join(_MOD_TITLE[m] for m in self.pending) + " + " if self.pending else _("Press the keys...")
        else:
            text = hotkey_text(self.var.get()) or _("(none)")
        self.shown.set(text)
        self.hint.configure(text=hint)

    def clear(self) -> None:
        self.var.set("")
        self._end()

    def _key(self, e) -> str | None:
        if e.keysym == "Tab":
            return None  # let focus move on
        if not self.capturing:
            self._begin()
        if e.keysym == "Escape":
            self._end()
            self.winfo_toplevel().focus_set()
            return "break"
        if e.keysym == "BackSpace":
            if self.pending:
                self.pending.pop()
            self._refresh()
            return "break"
        mod = _MOD_KEYSYMS.get(e.keysym)
        if mod:
            if mod not in self.pending:
                self.pending.append(mod)
            self._refresh()
            return "break"
        tok = hotkey_key_token(e.keysym, getattr(e, "keycode", 0))
        mods = list(self.pending) + [m for m, bit in _MOD_STATE if e.state & bit and m not in self.pending]
        if tok is None:
            self._refresh(_("This key cannot be used."))
        elif not mods:
            self._refresh(_("A modifier key (Ctrl, Alt or Shift) is required."))
        else:
            mods.sort(key=_MOD_ORDER.index)
            self.var.set("+".join(mods + [tok]))
            self._end()
            self.winfo_toplevel().focus_set()
        return "break"


class SyntaxHelpDialog(tk.Toplevel):
    """Read-only reference of the search syntax."""

    COL = 250  # x position of the description column

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.withdraw()
        self.title(_("Search syntax"))
        self.transient(parent)
        theme.apply_window(self)
        try:
            self.iconbitmap(parent.ctl.icon_path)
        except (tk.TclError, AttributeError):
            pass
        c = COLORS
        self.configure(bg=c["window"])
        outer = ttk.Frame(self)
        outer.pack(fill="both", expand=True, padx=8, pady=8)
        bar = ttk.Scrollbar(outer, orient="vertical")
        bar.pack(side="right", fill="y")
        t = self.text = tk.Text(outer, width=82, height=32, wrap="word", bd=0, highlightthickness=1,
                                highlightbackground=c["line"], highlightcolor=c["line"], bg=c["bg"], fg=c["fg"],
                                padx=14, pady=10, cursor="arrow", spacing1=2, spacing3=2,
                                selectbackground=c["sel"], selectforeground=c["fg"],
                                inactiveselectbackground=c["sel_inactive"], yscrollcommand=bar.set)
        t.pack(side="left", fill="both", expand=True)
        bar.configure(command=t.yview)
        base = tkfont.nametofont("TkDefaultFont").actual("family")
        t.tag_configure("h", font=(base, 11, "bold"), foreground=c["accent"], spacing1=14, spacing3=4)
        t.tag_configure("first", spacing1=0)
        t.tag_configure("row", lmargin1=12, lmargin2=self.COL, tabs=(self.COL,))
        t.tag_configure("code", font=("Consolas", 10), foreground=c["accent"])
        t.tag_configure("desc", font=(base, 10), foreground=c["fg"])
        t.tag_configure("note", font=(base, 9), foreground=c["dim"], lmargin1=12, lmargin2=12)
        for i, (title, rows, note) in enumerate(self.sections()):
            t.insert("end", title + "\n", ("h",) if i else ("h", "first"))
            for code, desc in rows:
                t.insert("end", code, ("row", "code"))
                t.insert("end", "\t" + desc + "\n", ("row", "desc"))
            if note:
                t.insert("end", note + "\n", ("note",))
        t.configure(state="disabled")
        btn = ttk.Frame(self)
        btn.pack(fill="x", padx=8, pady=(0, 8))
        ok = ttk.Button(btn, text=_("OK"), command=self.destroy)
        ok.pack(side="right")
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.destroy())
        ok.focus_set()
        center_on(self, parent)

    @staticmethod
    def sections():
        return [
            (_("Basics"), [
                ("a b", _("both a AND b")),
                ("a | b", _("a OR b")),
                ("!a", _("NOT a")),
                ("< a | b > c", _("grouping")),
                ('"a b"', _("exact phrase")),
                ("*  ?", _("wildcards (match the whole name)")),
                ("c:\\dir\\x", _("a backslash matches the full path")),
            ], ""),
            (_("Modifiers (affect the terms that follow)"), [
                ("case:  nocase:", _("match case / ignore case")),
                ("regex:  noregex:", _("regular expression on / off")),
                ("wholeword:  ww:", _("whole word")),
                ("path:  nopath:", _("match the full path / the name only")),
                ("wfn:", _("whole file name")),
                ("prefix:  suffix:", _("prefix / suffix match")),
                ("nodiacritics:  diacritics:", _("ignore / match accents")),
                ("ignorepunc:  ignorews:", _("ignore punctuation / whitespace")),
                ("nowildcards:", _("treat * and ? literally")),
            ], ""),
            (_("Functions"), [
                ("file:  folder:", _("files only / folders only")),
                ("ext:jpg;png  noext:", _("extensions / files without extension")),
                ("stem:report  pathpart:docs", _("name without extension / folder path")),
                ("empty:  root:", _("empty folders / top-level items")),
                ("child:.git  childcount:>10", _("folders by direct children")),
                ("childfilecount:0  childfoldercount:>2", _("folders by file / subfolder count")),
                ("attrib:H  len:>20  pathlen:>200", _("attributes / name or path length")),
                ("depth:<3  parents:2", _("folder depth")),
                ("parent:C:\\Windows", _("direct children of a folder")),
                ("subfolders:C:\\Projects", _("all items inside a folder tree")),
                ("content:" + _("text"), _("file contents")),
                ("utf8content:  utf16content:", _("encoding-specific content search")),
                ("runcount:>0  daterun:today", _("execution history count / date")),
                ("filelistfilename:", _("items from indexed file lists")),
            ], ""),
            (_("Duplicates"), [
                ("dupe:  unique:", _("duplicate / unique file or folder names")),
                ("sizedupe:  sizedupe:>10mb", _("files sharing the exact same size")),
                ("dmdupe:  dcdupe:  dadupe:", _("items sharing modified / created / accessed time")),
                ("namepartdupe:  attribdupe:", _("duplicate stems / attributes")),
            ], ""),
            (_("Size"), [
                ("size:>10mb", _("larger than 10 MB")),
                ("size:1kb..1mb", _("between 1 KB and 1 MB")),
                ("size:large", _("also: tiny, small, medium, huge, gigantic, empty")),
            ], ""),
            (_("Date"), [
                ("dm:today  dm:thisweek", _("modified today / this week")),
                ("dm:2024-05", _("modified in May 2024")),
                ("dm:>2024-01-01", _("modified after Jan 1, 2024")),
                ("dm:last3days  rc:today", _("modified in the last 3 days / recent changes")),
            ], _("dc: created date, da: accessed date")),
            (_("Macros"), [
                ("audio:  video:  pic:", _("media files")),
                ("doc:  zip:  exe:", _("documents, archives, programs")),
            ], ""),
            (_("Shortcuts"), [
                ("Ctrl+I / Ctrl+B / Ctrl+U / Ctrl+R", _("case / whole word / path / regex")),
                ("Ctrl+Shift+F", _("advanced search builder")),
                ("F2 / Ctrl+F2", _("rename / batch rename")),
                ("Alt+Enter", _("file properties")),
                ("Ctrl+T / Alt+D", _("always on top / folders sidebar")),
                ("Alt+Left / Alt+Right", _("previous / next search")),
                ("Ctrl+P / F5", _("options / rebuild the index")),
                ("Ctrl+N / Ctrl+D", _("new window / bookmark")),
                ("Ctrl+Shift+C", _("copy the full path")),
            ], ""),
        ]


class _ListOrganizer(tk.Toplevel):
    """Generic ordered list editor (rename / search / optional macro / delete / move)."""

    def __init__(self, parent, title: str, items: list[dict], kind: str, on_save) -> None:
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.transient(parent)
        theme.apply_window(self)
        self.items = [dict(i) for i in items]
        self.kind = kind
        self.on_save = on_save
        self.lb = tk.Listbox(self, width=52, height=12, exportselection=False)
        buttons = [
            (_("Rename..."), self.rename),
            (_("Edit search..."), self.edit),
        ]
        if kind == "filter":
            buttons.append((_("Edit macro..."), self.edit_macro))
        buttons.extend([
            (_("Delete"), self.delete),
            (_("Move up"), lambda: self.move(-1)),
            (_("Move down"), lambda: self.move(1)),
        ])
        self.lb.grid(row=0, column=0, rowspan=len(buttons) + 1, padx=8, pady=8)
        for b, (text, cmd) in enumerate(buttons):
            ttk.Button(self, text=text, command=cmd).grid(row=b, column=1, sticky="ew", padx=(0, 8), pady=2)
        bar = ttk.Frame(self)
        bar.grid(row=len(buttons) + 1, column=0, columnspan=2, sticky="e", padx=8, pady=(0, 8))
        ttk.Button(bar, text=_("Cancel"), command=self.destroy).pack(side="right")
        ttk.Button(bar, text=_("OK"), command=self.ok).pack(side="right", padx=6)
        self.refresh()
        center_on(self, parent)
        self.grab_set()

    def refresh(self, select: int | None = None) -> None:
        self.lb.delete(0, "end")
        for it in self.items:
            macro = (it.get("macro") or "").strip().rstrip(":")
            mtag = f" [{macro}:]" if macro else ""
            self.lb.insert("end", f"{it['name']}{mtag}   —   {it.get('search', '')}")
        if select is not None and self.items:
            self.lb.selection_set(max(0, min(select, len(self.items) - 1)))

    def _sel(self) -> int | None:
        s = self.lb.curselection()
        return s[0] if s else None

    def rename(self) -> None:
        i = self._sel()
        if i is None:
            return
        name = ask_text(self, _("Rename"), _("Name:"), self.items[i]["name"])
        if name:
            self.items[i]["name"] = name
            self.refresh(i)

    def edit(self) -> None:
        i = self._sel()
        if i is None:
            return
        text = simpledialog.askstring(_("Edit search"), _("Search:"), initialvalue=self.items[i].get("search", ""), parent=self)
        if text is not None:
            self.items[i]["search"] = text
            self.refresh(i)

    def edit_macro(self) -> None:
        i = self._sel()
        if i is None:
            return
        cur = (self.items[i].get("macro") or "").rstrip(":")
        text = simpledialog.askstring(_("Edit macro"), _("Macro (used as macro: in search):"), initialvalue=cur, parent=self)
        if text is not None:
            m = text.strip().rstrip(":").lower()
            if m and not re.fullmatch(r"[a-z][a-z0-9_-]+", m):
                messagebox.showerror(_("Organize Filters"), _("Macro must start with a letter and use letters, digits, - or _."), parent=self)
                return
            self.items[i]["macro"] = m
            self.refresh(i)

    def delete(self) -> None:
        i = self._sel()
        if i is not None:
            del self.items[i]
            self.refresh(i)

    def move(self, d: int) -> None:
        i = self._sel()
        if i is None or not 0 <= i + d < len(self.items):
            return
        self.items[i], self.items[i + d] = self.items[i + d], self.items[i]
        self.refresh(i + d)

    def ok(self) -> None:
        self.on_save(self.items)
        self.destroy()


def organize_bookmarks(win) -> None:
    ctl = win.ctl
    _ListOrganizer(win, _("Organize Bookmarks"), ctl.settings.bookmarks, "bookmark", ctl.set_bookmarks)


def organize_filters(win) -> None:
    ctl = win.ctl
    _ListOrganizer(win, _("Organize Filters"), ctl.settings.filters, "filter", ctl.set_filters)


# ---- Advanced Search Builder --------------------------------------------------------


def build_advanced_query(
    all_words: str = "",
    exact_phrase: str = "",
    any_words: str = "",
    none_words: str = "",
    extensions: str = "",
    folder: str = "",
    subfolders: bool = True,
    item_type: str = "all",  # all | files | folders
    size_min: str = "",
    size_max: str = "",
    size_unit: str = "kb",
    date_preset: str = "",
    content: str = "",
    dupe_mode: str = "",
) -> str:
    """Compose an M-Finder / Everything query string from form fields."""
    parts: list[str] = []
    if item_type == "files":
        parts.append("file:")
    elif item_type == "folders":
        parts.append("folder:")
    if all_words.strip():
        parts.extend(all_words.strip().split())
    if exact_phrase.strip():
        parts.append(f'"{exact_phrase.strip()}"')
    if any_words.strip():
        ors = [w for w in any_words.strip().split() if w]
        if len(ors) == 1:
            parts.append(ors[0])
        elif ors:
            parts.append("<" + " | ".join(ors) + ">")
    if none_words.strip():
        for w in none_words.strip().split():
            parts.append(f"!{w}")
    if extensions.strip():
        exts = ";".join(e.strip().lstrip(".") for e in re.split(r"[;,\s]+", extensions.strip()) if e.strip().lstrip("."))
        if exts:
            parts.append(f"ext:{exts}")
    if folder.strip():
        fn = "subfolders" if subfolders else "parent"
        parts.append(f'{fn}:"{folder.strip()}"')
    smin, smax = size_min.strip(), size_max.strip()
    u = size_unit.strip().lower()
    if smin and smax:
        parts.append(f"size:{smin}{u}..{smax}{u}")
    elif smin:
        parts.append(f"size:>={smin}{u}")
    elif smax:
        parts.append(f"size:<={smax}{u}")
    if date_preset.strip():
        parts.append(f"dm:{date_preset.strip()}")
    if content.strip():
        c = content.strip()
        parts.append(f'content:"{c}"' if " " in c else f"content:{c}")
    if dupe_mode.strip():
        parts.append(dupe_mode.strip())
    return " ".join(parts)


class AdvancedSearchDialog(tk.Toplevel):
    """Everything-style form-based query builder."""

    def __init__(self, win) -> None:
        super().__init__(win)
        self.withdraw()
        self.win = win
        self.title(_("Advanced Search"))
        self.transient(win)
        self.resizable(False, False)
        theme.apply_window(self)
        try:
            self.iconbitmap(win.ctl.icon_path)
        except tk.TclError:
            pass
        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)

        self.v_all = tk.StringVar()
        self.v_exact = tk.StringVar()
        self.v_any = tk.StringVar()
        self.v_none = tk.StringVar()
        self.v_ext = tk.StringVar()
        self.v_folder = tk.StringVar()
        self.v_subf = tk.BooleanVar(value=True)
        self.v_content = tk.StringVar()
        self.v_smin = tk.StringVar()
        self.v_smax = tk.StringVar()

        r = 0
        for label, var in (
            (_("All these words:"), self.v_all),
            (_("Exact phrase:"), self.v_exact),
            (_("Any of these words:"), self.v_any),
            (_("None of these words:"), self.v_none),
            (_("Extensions (e.g. jpg;png;pdf):"), self.v_ext),
        ):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=2, padx=(0, 8))
            ttk.Entry(f, textvariable=var, width=42).grid(row=r, column=1, columnspan=2, sticky="ew", pady=2)
            r += 1

        ttk.Label(f, text=_("Located in:")).grid(row=r, column=0, sticky="w", pady=2, padx=(0, 8))
        ttk.Entry(f, textvariable=self.v_folder, width=32).grid(row=r, column=1, sticky="ew", pady=2)
        ttk.Button(f, text=_("Browse..."), width=9, command=self._browse).grid(row=r, column=2, sticky="e", padx=(4, 0), pady=2)
        r += 1
        ttk.Checkbutton(f, text=_("Include subfolders"), variable=self.v_subf).grid(row=r, column=1, columnspan=2, sticky="w", pady=(0, 4))
        r += 1

        ttk.Label(f, text=_("Item type:")).grid(row=r, column=0, sticky="w", pady=2, padx=(0, 8))
        self._types = [("all", _("Files and folders")), ("files", _("Files only")), ("folders", _("Folders only"))]
        self.cb_type = ttk.Combobox(f, state="readonly", width=24, values=[t[1] for t in self._types])
        self.cb_type.current(0)
        self.cb_type.grid(row=r, column=1, columnspan=2, sticky="w", pady=2)
        r += 1

        ttk.Label(f, text=_("Size range:")).grid(row=r, column=0, sticky="w", pady=2, padx=(0, 8))
        sz = ttk.Frame(f)
        sz.grid(row=r, column=1, columnspan=2, sticky="w", pady=2)
        ttk.Entry(sz, textvariable=self.v_smin, width=9).pack(side="left")
        ttk.Label(sz, text=" .. ").pack(side="left")
        ttk.Entry(sz, textvariable=self.v_smax, width=9).pack(side="left")
        self._units = ["B", "KB", "MB", "GB"]
        self.cb_unit = ttk.Combobox(sz, state="readonly", width=6, values=self._units)
        self.cb_unit.current(1)
        self.cb_unit.pack(side="left", padx=(6, 0))
        r += 1

        ttk.Label(f, text=_("Date modified:")).grid(row=r, column=0, sticky="w", pady=2, padx=(0, 8))
        self._dates = [
            ("", _("Any time")), ("today", _("Today")), ("yesterday", _("Yesterday")),
            ("thisweek", _("This week")), ("thismonth", _("This month")), ("thisyear", _("This year")),
            ("last7days", _("Last 7 days")), ("last30days", _("Last 30 days")),
        ]
        self.cb_date = ttk.Combobox(f, state="readonly", width=24, values=[d[1] for d in self._dates])
        self.cb_date.current(0)
        self.cb_date.grid(row=r, column=1, columnspan=2, sticky="w", pady=2)
        r += 1

        ttk.Label(f, text=_("A word or phrase in the file:")).grid(row=r, column=0, sticky="w", pady=2, padx=(0, 8))
        ttk.Entry(f, textvariable=self.v_content, width=42).grid(row=r, column=1, columnspan=2, sticky="ew", pady=2)
        r += 1

        ttk.Label(f, text=_("Duplicates:")).grid(row=r, column=0, sticky="w", pady=2, padx=(0, 8))
        self._dupes = [
            ("", _("(none)")),
            ("dupe:", _("Duplicate names (dupe:)")),
            ("sizedupe:", _("Duplicate sizes (sizedupe:)")),
            ("dmdupe:", _("Duplicate modified dates (dmdupe:)")),
            ("namepartdupe:", _("Duplicate stems (namepartdupe:)")),
        ]
        self.cb_dupe = ttk.Combobox(f, state="readonly", width=28, values=[d[1] for d in self._dupes])
        self.cb_dupe.current(0)
        self.cb_dupe.grid(row=r, column=1, columnspan=2, sticky="w", pady=2)
        r += 1

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=12, pady=(0, 10))
        ttk.Button(bar, text=_("Cancel"), command=self.destroy).pack(side="right")
        ttk.Button(bar, text=_("Search"), command=self._apply).pack(side="right", padx=6)
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self._apply())
        center_on(self, win)
        self.grab_set()

    def _browse(self) -> None:
        d = filedialog.askdirectory(parent=self, title=_("Select folder to search"))
        if d:
            self.v_folder.set(os.path.normpath(d))

    def _apply(self) -> None:
        q = build_advanced_query(
            all_words=self.v_all.get(),
            exact_phrase=self.v_exact.get(),
            any_words=self.v_any.get(),
            none_words=self.v_none.get(),
            extensions=self.v_ext.get(),
            folder=self.v_folder.get(),
            subfolders=self.v_subf.get(),
            item_type=self._types[self.cb_type.current()][0],
            size_min=self.v_smin.get(),
            size_max=self.v_smax.get(),
            size_unit=self._units[self.cb_unit.current()],
            date_preset=self._dates[self.cb_date.current()][0],
            content=self.v_content.get(),
            dupe_mode=self._dupes[self.cb_dupe.current()][0],
        )
        dupe = self._dupes[self.cb_dupe.current()][0]
        self.destroy()
        self.win.var.set(q)
        if dupe == "sizedupe:":
            self.win.set_sort("size", False)
        elif dupe == "dmdupe:":
            self.win.set_sort("mtime", False)
        self.win.entry.focus_set()


# ---- Batch / Multi-File Rename ------------------------------------------------------


def compute_batch_rename(
    items: list[tuple[str, bool]],
    find: str = "",
    replace: str = "",
    regex: bool = False,
    match_case: bool = False,
    prefix: str = "",
    suffix: str = "",
    case_mode: str = "keep",  # keep | lower | upper | title
    number: bool = False,
    start_num: int = 1,
) -> list[str]:
    """Compute target filenames for ``[(old_name, is_dir), ...]``. Raises ``re.error`` on invalid regex."""
    rx = None
    if find:
        flags = 0 if match_case else re.IGNORECASE
        rx = re.compile(find if regex else re.escape(find), flags)
    pad = max(2, len(str(start_num + max(0, len(items) - 1))))
    out: list[str] = []
    for idx_n, (name, is_dir) in enumerate(items):
        if is_dir:
            stem, ext = name, ""
        else:
            ext_raw = split_ext(name)
            if ext_raw:
                stem, ext = split_stem(name), "." + name[len(split_stem(name)) + 1 :]
            else:
                stem, ext = name, ""
        if rx is not None:
            stem = rx.sub(replace, stem) if regex else rx.sub(lambda _m: replace, stem)
        if case_mode == "lower":
            stem = stem.lower()
            ext = ext.lower()
        elif case_mode == "upper":
            stem = stem.upper()
            ext = ext.upper()
        elif case_mode == "title":
            stem = stem.title()
        stem = f"{prefix}{stem}{suffix}"
        if number:
            stem = f"{stem}_{start_num + idx_n:0{pad}d}"
        out.append(stem + ext)
    return out


class BatchRenameDialog(tk.Toplevel):
    """Everything-style multi-file batch rename with live Old -> New preview."""

    def __init__(self, win, ids: list[int]) -> None:
        super().__init__(win)
        self.withdraw()
        self.win = win
        self.ids = ids
        idx = win.engine.index
        self.entries = [(i, idx.names[i], idx.is_dir(i), idx.full_path(i)) for i in ids]
        self.title(_("Advanced Rename") + f" ({len(ids):,})")
        self.transient(win)
        theme.apply_window(self)
        try:
            self.iconbitmap(win.ctl.icon_path)
        except tk.TclError:
            pass

        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)

        self.v_find = tk.StringVar()
        self.v_repl = tk.StringVar()
        self.v_regex = tk.BooleanVar(value=False)
        self.v_case = tk.BooleanVar(value=False)
        self.v_prefix = tk.StringVar()
        self.v_suffix = tk.StringVar()
        self.v_num = tk.BooleanVar(value=False)
        self.v_start = tk.StringVar(value="1")

        form = ttk.Frame(outer)
        form.pack(fill="x")
        for r, (lbl, var) in enumerate((
            (_("Find:"), self.v_find),
            (_("Replace with:"), self.v_repl),
            (_("Prefix:"), self.v_prefix),
            (_("Suffix:"), self.v_suffix),
        )):
            ttk.Label(form, text=lbl, width=16).grid(row=r, column=0, sticky="w", pady=2)
            ttk.Entry(form, textvariable=var, width=44).grid(row=r, column=1, columnspan=3, sticky="ew", pady=2)
        form.grid_columnconfigure(1, weight=1)

        opts = ttk.Frame(outer)
        opts.pack(fill="x", pady=4)
        ttk.Checkbutton(opts, text=_("Match Case"), variable=self.v_case, command=self._refresh).pack(side="left")
        ttk.Checkbutton(opts, text=_("Enable Regex"), variable=self.v_regex, command=self._refresh).pack(side="left", padx=10)
        ttk.Label(opts, text=_("Case:")).pack(side="left", padx=(8, 4))
        self._cases = [("keep", _("No change")), ("lower", _("lowercase")), ("upper", _("UPPERCASE")), ("title", _("Title Case"))]
        self.cb_case = ttk.Combobox(opts, state="readonly", width=12, values=[c[1] for c in self._cases])
        self.cb_case.current(0)
        self.cb_case.pack(side="left")
        self.cb_case.bind("<<ComboboxSelected>>", lambda _e: self._refresh())

        numf = ttk.Frame(outer)
        numf.pack(fill="x", pady=(0, 6))
        ttk.Checkbutton(numf, text=_("Append sequential number"), variable=self.v_num, command=self._refresh).pack(side="left")
        ttk.Label(numf, text=_("Start at:")).pack(side="left", padx=(12, 4))
        ttk.Entry(numf, textvariable=self.v_start, width=6).pack(side="left")

        tf = ttk.Frame(outer)
        tf.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tf, columns=("old", "new"), show="headings", height=12)
        self.tree.heading("old", text=_("Old name"))
        self.tree.heading("new", text=_("New name"))
        self.tree.column("old", width=260, anchor="w")
        self.tree.column("new", width=260, anchor="w")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.lbl_err = ttk.Label(outer, text="", foreground="#d83b01")
        self.lbl_err.pack(anchor="w", pady=(4, 0))

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(bar, text=_("Cancel"), command=self.destroy).pack(side="right")
        self.btn_ok = ttk.Button(bar, text=_("Rename"), command=self._ok)
        self.btn_ok.pack(side="right", padx=6)

        for v in (self.v_find, self.v_repl, self.v_prefix, self.v_suffix, self.v_start):
            v.trace_add("write", lambda *_a: self._refresh())
        self.bind("<Escape>", lambda _e: self.destroy())
        self._computed: list[str] = []
        self._refresh()
        center_on(self, win)
        self.grab_set()

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        try:
            start_n = int(self.v_start.get().strip() or "1")
        except ValueError:
            start_n = 1
        try:
            names = compute_batch_rename(
                [(nm, is_d) for _i, nm, is_d, _p in self.entries],
                find=self.v_find.get(),
                replace=self.v_repl.get(),
                regex=self.v_regex.get(),
                match_case=self.v_case.get(),
                prefix=self.v_prefix.get(),
                suffix=self.v_suffix.get(),
                case_mode=self._cases[self.cb_case.current()][0],
                number=self.v_num.get(),
                start_num=start_n,
            )
        except re.error as e:
            self._computed = []
            self.lbl_err.configure(text=f"{e}")
            self.btn_ok.configure(state="disabled")
            return
        self._computed = names
        err = ""
        seen_targets: set[str] = set()
        for (_i, old_nm, _is_d, full), new_nm in zip(self.entries, names):
            self.tree.insert("", "end", values=(old_nm, new_nm))
            if not new_nm or new_nm in (".", "..") or any(ch in _BAD_FILENAME_CHARS for ch in new_nm):
                err = _("Invalid file name:") + f" {new_nm!r}"
            dst_low = os.path.join(os.path.dirname(full), new_nm).lower()
            if dst_low in seen_targets:
                err = _("Duplicate target name:") + f" {new_nm}"
            seen_targets.add(dst_low)
        self.lbl_err.configure(text=err)
        self.btn_ok.configure(state="disabled" if err else "normal")

    def _ok(self) -> None:
        if not self._computed:
            return
        idx = self.win.engine.index
        changed = 0
        for (entry_id, old_nm, _is_d, full), new_nm in zip(self.entries, self._computed):
            if new_nm == old_nm:
                continue
            dst = os.path.join(os.path.dirname(full), new_nm)
            if os.path.exists(dst) and dst.lower() != full.lower():
                messagebox.showerror(_("Rename"), _("Target already exists:") + f"\n{dst}", parent=self)
                break
            try:
                os.rename(full, dst)
                idx.relocate(entry_id, new_nm, idx.parent[entry_id])
                changed += 1
            except OSError as e:
                messagebox.showerror(_("Rename"), f"{full}\n\n{e}", parent=self)
                break
        self.destroy()
        if changed:
            self.win.run_search(keep_view=True)


# ---- Run History & Index Statistics Dialogs -----------------------------------------


class RunHistoryDialog(tk.Toplevel):
    """View, launch, or clear recorded execution counts."""

    def __init__(self, win) -> None:
        super().__init__(win)
        self.withdraw()
        self.win = win
        self.rh = win.engine.run_history
        self.title(_("Run History"))
        self.transient(win)
        theme.apply_window(self)
        try:
            self.iconbitmap(win.ctl.icon_path)
        except tk.TclError:
            pass
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        tf = ttk.Frame(outer)
        tf.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tf, columns=("count", "last", "name", "path"), show="headings", height=14)
        self.tree.heading("count", text=_("Run Count"))
        self.tree.heading("last", text=_("Last Run"))
        self.tree.heading("name", text=_("Name"))
        self.tree.heading("path", text=_("Path"))
        self.tree.column("count", width=80, anchor="e")
        self.tree.column("last", width=135, anchor="w")
        self.tree.column("name", width=180, anchor="w")
        self.tree.column("path", width=300, anchor="w")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-Button-1>", lambda _e: self._open())

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(bar, text=_("Open"), command=self._open).pack(side="left")
        ttk.Button(bar, text=_("Remove"), command=self._remove).pack(side="left", padx=6)
        ttk.Button(bar, text=_("Clear All"), command=self._clear).pack(side="left")
        ttk.Button(bar, text=_("Close"), command=self.destroy).pack(side="right")
        self.bind("<Escape>", lambda _e: self.destroy())
        self._rows: list[str] = []
        self._populate()
        center_on(self, win)
        self.grab_set()

    def _populate(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._rows = []
        for full, cnt, ts in self.rh.rows():
            iid = str(len(self._rows))
            self._rows.append(full)
            self.tree.insert("", "end", iid=iid, values=(f"{cnt:,}", format_time(ts), os.path.basename(full), os.path.dirname(full)))

    def _selected_paths(self) -> list[str]:
        return [self._rows[int(iid)] for iid in self.tree.selection() if iid.isdigit() and int(iid) < len(self._rows)]

    def _open(self) -> None:
        for p in self._selected_paths():
            try:
                winshell.open_item(p)
                self.win.engine.record_run(p)
            except OSError as e:
                messagebox.showerror("M-Finder", f"{p}\n\n{e}", parent=self)
                break
        self._populate()

    def _remove(self) -> None:
        for p in self._selected_paths():
            self.rh.set_count(p, 0)
        self.win.engine.index.touch_meta()
        self._populate()

    def _clear(self) -> None:
        self.rh.clear()
        self.win.engine.index.touch_meta()
        self._populate()


class StatisticsDialog(tk.Toplevel):
    """Everything-style database and index statistics overview."""

    def __init__(self, win) -> None:
        super().__init__(win)
        self.withdraw()
        self.title(_("Statistics"))
        self.transient(win)
        theme.apply_window(self)
        try:
            self.iconbitmap(win.ctl.icon_path)
        except tk.TclError:
            pass
        c = COLORS
        self.configure(bg=c["window"])
        e = win.engine
        idx = e.index
        n_files = n_dirs = total_bytes = 0
        vol_counts: dict[int, int] = {}
        with idx.lock:
            alive, parent, attrs, size, vol = idx.alive, idx.parent, idx.attrs, idx.size, idx.vol
            for i in range(len(idx)):
                if alive[i] and parent[i] >= 0:
                    vol_counts[vol[i]] = vol_counts.get(vol[i], 0) + 1
                    if attrs[i] & FILE_ATTRIBUTE_DIRECTORY:
                        n_dirs += 1
                    else:
                        n_files += 1
                        if size[i] > 0:
                            total_bytes += size[i]
        db_file = e.settings.database_file
        try:
            db_sz = format_size(os.path.getsize(db_file), "auto")
        except OSError:
            db_sz = _("(none)")

        lines = [
            f"{_('Total objects:')}  {n_files + n_dirs:,}",
            f"{_('Files:')}  {n_files:,}",
            f"{_('Folders:')}  {n_dirs:,}",
            f"{_('Total indexed file size:')}  {format_size(total_bytes, 'auto')} ({total_bytes:,} B)",
            f"{_('Database file:')}  {db_file} ({db_sz})",
            f"{_('Run history entries:')}  {len(e.run_history.rows()):,}",
            f"{_('Temporary omissions:')}  {len(e.temp_omissions):,}",
            "",
            _("Indexed roots:"),
        ]
        for v_idx, r in enumerate(idx.roots):
            lines.append(f"  • {r['path']}  [{r['kind']}] — {vol_counts.get(v_idx, 0):,} {_('objects')}")

        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        txt = tk.Text(outer, width=72, height=min(22, max(12, len(lines) + 2)), wrap="word", bd=0,
                      highlightthickness=1, highlightbackground=c["line"], bg=c["bg"], fg=c["fg"],
                      padx=12, pady=10, font=("Segoe UI", 10))
        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")
        txt.pack(fill="both", expand=True)
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=10, pady=(0, 10))
        ok = ttk.Button(bar, text=_("OK"), command=self.destroy)
        ok.pack(side="right")
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self.destroy())
        ok.focus_set()
        center_on(self, win)


class OptionsDialog(tk.Toplevel):
    def __init__(self, win) -> None:
        super().__init__(win)
        self.withdraw()
        self.win, self.ctl = win, win.ctl
        s = self.s = self.ctl.settings
        self.title(_("M-Finder Options"))
        self.transient(win)
        self.resizable(False, False)
        theme.apply_window(self)
        try:
            self.iconbitmap(self.ctl.icon_path)
        except tk.TclError:
            pass
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        self.vars: dict[str, tk.Variable] = {}

        def tab(title):
            f = ttk.Frame(nb, padding=10)
            nb.add(f, text=title)
            return f

        def check(parent, key, text, **kw):
            v = self.vars[key] = tk.BooleanVar(value=getattr(s, key))
            ttk.Checkbutton(parent, text=text, variable=v).pack(anchor="w", **kw)

        def entry(parent, key, text, width=30, show="", cast=str):
            row = ttk.Frame(parent)
            row.pack(anchor="w", fill="x", pady=2)
            ttk.Label(row, text=text, width=28).pack(side="left")
            v = self.vars[key] = tk.StringVar(value=str(getattr(s, key)))
            ttk.Entry(row, textvariable=v, width=width, show=show).pack(side="left")

        # General
        g = tab(_("General"))
        check(g, "confirm_large_sort", _("Confirm large sorts (size / date of 100,000+ items)"))
        check(g, "show_folder_sizes", _("Show folder sizes"))
        check(g, "folder_sizes", _("Compute folder sizes in the background"))
        check(g, "alternate_row_color", _("Alternate row colors"))
        check(g, "highlight_matches", _("Highlight search terms in results"))
        check(g, "open_path_on_dblclick", _("Open folder on double-click in Path column"))
        check(g, "hide_empty_search", _("Hide results when search is empty"))
        check(g, "search_history_enabled", _("Save search history"))
        check(g, "run_history_enabled", _("Save run history"))
        entry(g, "font_size", _("Font size:"), 6)
        entry(g, "content_max_mb", _("Content search max file size (MB):"), 6)
        entry(g, "db_path", _("Database file (blank = default):"), 34)
        row = ttk.Frame(g)
        row.pack(anchor="w", pady=2)
        ttk.Label(row, text=_("Language:"), width=28).pack(side="left")
        langs = i18n.available()
        self._lang_codes = ["auto"] + list(langs)
        self.cb_lang = ttk.Combobox(row, state="readonly", width=20, values=[_("System default")] + list(langs.values()))
        self.cb_lang.current(self._lang_codes.index(s.language) if s.language in self._lang_codes else 0)
        self.cb_lang.pack(side="left")
        row = ttk.Frame(g)
        row.pack(anchor="w", pady=2)
        ttk.Label(row, text=_("Theme:"), width=28).pack(side="left")
        self._themes = ["system", "light", "dark"]
        self.cb_theme = ttk.Combobox(row, state="readonly", width=20, values=[_("System default"), _("Light"), _("Dark")])
        self.cb_theme.current(self._themes.index(s.theme) if s.theme in self._themes else 0)
        self.cb_theme.pack(side="left")
        ttk.Label(g, text=_("Language and theme changes apply after restarting M-Finder."), foreground=COLORS["dim"]).pack(anchor="w", pady=6)

        # Indexes
        ix = tab(_("Indexes"))
        ttk.Label(ix, text=_("Folders and drives to index (empty = all fixed drives):")).pack(anchor="w")
        self.lb_roots = self._listbox(ix, s.roots, _("Add Folder..."), self._add_dir)
        ttk.Label(ix, text=_("File lists (.efu / .csv / .txt):")).pack(anchor="w", pady=(6, 0))
        self.lb_lists = self._listbox(ix, s.filelists, _("Add File List..."), self._add_list)
        check(ix, "use_mft", _("Use the NTFS MFT for fast indexing (needs administrator or the service)"), pady=(8, 0))
        check(ix, "monitor", _("Monitor NTFS volumes with the USN journal"))
        check(ix, "monitor_folders", _("Monitor other folders with change notifications"))
        check(ix, "use_service", _("Use the M-Finder service when not running as administrator"))
        sv = ttk.Frame(ix)
        sv.pack(anchor="w", pady=(6, 0))
        self.lbl_service = ttk.Label(sv, text="")
        self.lbl_service.pack(side="left", padx=(0, 8))
        for text, fn in ((_("Install"), self._svc_install), (_("Uninstall"), lambda: self._svc(service.uninstall)),
                         (_("Start"), lambda: self._svc(service.start_service)), (_("Stop"), lambda: self._svc(service.stop_service))):
            ttk.Button(sv, text=text, width=9, command=fn).pack(side="left", padx=1)
        self._svc_refresh()

        # Exclude
        ex = tab(_("Exclude"))
        check(ex, "exclude_hidden", _("Exclude hidden files and folders"))
        check(ex, "exclude_system", _("Exclude system files and folders"))
        ttk.Label(ex, text=_("Exclude folders:")).pack(anchor="w", pady=(8, 0))
        self.lb_ex = self._listbox(ex, s.exclude_folders, _("Add Folder..."), self._add_ex)
        ttk.Label(ex, text=_("Exclude files (wildcards, separated by ;):")).pack(anchor="w", pady=(8, 0))
        self.v_pat = tk.StringVar(value=";".join(s.exclude_patterns))
        ttk.Entry(ex, textvariable=self.v_pat, width=62).pack(anchor="w")

        # Servers
        sv = tab(_("Servers"))
        check(sv, "ipc_enabled", _("Enable search IPC (command line / other programs, current user only)"))
        ttk.Label(sv, text=_("HTTP server"), font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(8, 0))
        check(sv, "http_enabled", _("Enable HTTP server on startup"))
        for k, t, sh in (("http_bind", _("Bind address:"), ""), ("http_port", _("Port:"), ""), ("http_user", _("Username:"), ""), ("http_password", _("Password:"), "*")):
            entry(sv, k, t, 24, sh)
        ttk.Label(sv, text=_("ETP / FTP server"), font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(8, 0))
        check(sv, "etp_enabled", _("Enable ETP/FTP server on startup"))
        check(sv, "etp_allow_download", _("Allow file downloads (otherwise browse/search only)"))
        for k, t, sh in (("etp_bind", _("Bind address:"), ""), ("etp_port", _("Port:"), ""), ("etp_user", _("Username:"), ""), ("etp_password", _("Password:"), "*")):
            entry(sv, k, t, 24, sh)
        ttk.Label(sv, text=_("Bind to 0.0.0.0 only with a password. HTTP and FTP send credentials in clear text."), foreground=COLORS["dim"]).pack(anchor="w", pady=4)

        # Background
        bg = tab(_("Background"))
        check(bg, "tray_icon", _("Show icon in the notification area"))
        check(bg, "run_in_background", _("Keep running in the tray when the window is closed"))
        check(bg, "start_minimized", _("Start minimized"))
        check(bg, "single_instance", _("Only allow one M-Finder process (reuse the running one)"))
        self.v_startup = tk.BooleanVar(value=winshell.is_run_on_startup() if os.name == "nt" else False)
        ttk.Checkbutton(bg, text=_("Run M-Finder when Windows starts"), variable=self.v_startup).pack(anchor="w")
        self.vars["global_hotkey"] = tk.StringVar(value=s.global_hotkey)
        HotkeyBox(bg, self.vars["global_hotkey"], _("Global hotkey:")).pack(anchor="w", fill="x", pady=2)
        ttk.Label(bg, text=_("The hotkey and tray icon need the tray icon option."), foreground=COLORS["dim"]).pack(anchor="w", pady=4)

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(bar, text=_("Cancel"), command=self.destroy).pack(side="right")
        ttk.Button(bar, text=_("OK"), command=self._ok).pack(side="right", padx=6)
        center_on(self, win)
        self.grab_set()

    # -- helpers --
    def _listbox(self, parent, items, add_text, add_cmd) -> tk.Listbox:
        lb = tk.Listbox(parent, height=4, width=64)
        lb.pack(fill="x", pady=2)
        for it in items:
            lb.insert("end", it)
        bf = ttk.Frame(parent)
        bf.pack(anchor="w")
        ttk.Button(bf, text=add_text, command=lambda: add_cmd(lb)).pack(side="left")
        ttk.Button(bf, text=_("Remove"), command=lambda: [lb.delete(i) for i in reversed(lb.curselection())]).pack(side="left", padx=6)
        return lb

    def _add_dir(self, lb) -> None:
        d = filedialog.askdirectory(parent=self, title=_("Select folder to index"))
        if d:
            lb.insert("end", os.path.normpath(d))

    _add_ex = _add_dir

    def _add_list(self, lb) -> None:
        f = filedialog.askopenfilename(parent=self, filetypes=[("File list", "*.efu *.csv *.txt"), ("All", "*.*")])
        if f:
            lb.insert("end", os.path.normpath(f))

    def _svc_refresh(self) -> None:
        try:
            st = service.status()
        except OSError as e:
            st = str(e)
        self.lbl_service.configure(text=_("Service:") + " " + st)

    def _svc(self, fn) -> None:
        try:
            fn()
        except OSError as e:
            messagebox.showerror(_("M-Finder Service"), f"{e}", parent=self)
        self.after(800, self._svc_refresh)

    def _svc_install(self) -> None:
        if not is_admin():
            messagebox.showinfo(_("M-Finder Service"), _("Installing the service needs administrator rights. Use Tools > Restart as Administrator first."), parent=self)
            return
        self._svc(service.install)

    def _ok(self) -> None:
        s = self.s
        try:
            for k, v in self.vars.items():
                val = v.get()
                if k in ("http_port", "etp_port", "font_size", "content_max_mb"):
                    val = int(val)
                    if (k.endswith("port") and not 1 <= val <= 65535) or (k in ("font_size",) and not 6 <= val <= 32) or (k == "content_max_mb" and val < 1):
                        raise ValueError(k)
                setattr(s, k, val)
        except ValueError as e:
            messagebox.showerror(_("Options"), _("Invalid value for") + f" {e}", parent=self)
            return
        hk = s.global_hotkey.strip()
        if hk and not parse_hotkey(hk):
            messagebox.showerror(_("Options"), _("Invalid hotkey. Use e.g. ctrl+alt+f or win+f9."), parent=self)
            return

        def _index_config(cfg):
            return (
                list(cfg.roots), list(cfg.filelists), cfg.use_mft, cfg.exclude_hidden, cfg.exclude_system,
                list(cfg.exclude_folders), list(cfg.exclude_patterns), cfg.db_path, cfg.use_service,
            )

        old = _index_config(s)
        s.roots, s.filelists = list(self.lb_roots.get(0, "end")), list(self.lb_lists.get(0, "end"))
        s.exclude_folders = list(self.lb_ex.get(0, "end"))
        s.exclude_patterns = [p.strip() for p in self.v_pat.get().split(";") if p.strip()]
        s.language = self._lang_codes[self.cb_lang.current()]
        s.theme = self._themes[self.cb_theme.current()]
        s.global_hotkey = hk
        if os.name == "nt":
            try:
                winshell.set_run_on_startup(self.v_startup.get())
                s.run_on_startup = self.v_startup.get()
            except OSError as e:
                messagebox.showerror(_("Options"), str(e), parent=self)
        try:
            s.save()
        except OSError as e:
            messagebox.showerror(_("Options"), f"{e}", parent=self)
        changed = old != _index_config(s)
        self.destroy()
        self.ctl.settings_changed()
        if changed and messagebox.askyesno(_("Options"), _("Indexing options changed. Rebuild the index now?"), parent=self.win):
            self.ctl.rebuild()

"""Tk GUI: shared Controller (engine, servers, tray) and any number of search windows."""

from __future__ import annotations

import csv
import io
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from . import __version__, filelist, i18n, query, theme, winshell
from .engine import Engine, is_admin
from .fmt import format_attribs, format_size, format_time, split_ext
from .gui_dialogs import (
    AdvancedSearchDialog,
    BatchRenameDialog,
    OptionsDialog,
    RunHistoryDialog,
    StatisticsDialog,
    SyntaxHelpDialog,
    ask_text,
    organize_bookmarks,
    organize_filters,
)
from .i18n import _
from .index import FILE_ATTRIBUTE_DIRECTORY
from .preview_pane import PreviewPane
from .settings import DEFAULT_COLUMNS, DEFAULT_COLUMN_WIDTHS, Settings, app_dir
from .theme import COLORS

if os.name == "nt":
    import ctypes as _ctypes
    from ctypes import wintypes as _wintypes

    _IME_SUBCLASSPROC = _ctypes.WINFUNCTYPE(
        _ctypes.c_ssize_t, _wintypes.HWND, _wintypes.UINT, _wintypes.WPARAM, _wintypes.LPARAM,
        _ctypes.c_size_t, _ctypes.c_size_t,
    )
    _IME_SUBCLASS_UID = 0x4D4601
    try:
        _comctl32 = _ctypes.windll.comctl32
        _comctl32.SetWindowSubclass.argtypes = [_wintypes.HWND, _IME_SUBCLASSPROC, _ctypes.c_size_t, _ctypes.c_size_t]
        _comctl32.SetWindowSubclass.restype = _wintypes.BOOL
        _comctl32.RemoveWindowSubclass.argtypes = [_wintypes.HWND, _IME_SUBCLASSPROC, _ctypes.c_size_t]
        _comctl32.RemoveWindowSubclass.restype = _wintypes.BOOL
        _comctl32.DefSubclassProc.argtypes = [_wintypes.HWND, _wintypes.UINT, _wintypes.WPARAM, _wintypes.LPARAM]
        _comctl32.DefSubclassProc.restype = _ctypes.c_ssize_t
        _imm32 = _ctypes.windll.imm32
        _imm32.ImmGetContext.argtypes = [_wintypes.HWND]
        _imm32.ImmGetContext.restype = _wintypes.HANDLE
        _imm32.ImmGetCompositionStringW.argtypes = [_wintypes.HANDLE, _wintypes.DWORD, _ctypes.c_void_p, _wintypes.DWORD]
        _imm32.ImmGetCompositionStringW.restype = _ctypes.c_long
        _imm32.ImmNotifyIME.argtypes = [_wintypes.HANDLE, _wintypes.DWORD, _wintypes.DWORD, _wintypes.DWORD]
        _imm32.ImmNotifyIME.restype = _wintypes.BOOL
        _imm32.ImmReleaseContext.argtypes = [_wintypes.HWND, _wintypes.HANDLE]
        _imm32.ImmReleaseContext.restype = _wintypes.BOOL
    except Exception:
        _comctl32 = None
        _imm32 = None
else:
    _IME_SUBCLASSPROC = None
    _IME_SUBCLASS_UID = 0
    _comctl32 = None
    _imm32 = None


ALL_COLS = [
    ("name", "Name", "w"),
    ("path", "Path", "w"),
    ("size", "Size", "e"),
    ("mtime", "Date Modified", "w"),
    ("ext", "File Type", "w"),
    ("ctime", "Date Created", "w"),
    ("atime", "Date Accessed", "w"),
    ("attrib", "Attributes", "w"),
    ("run_count", "Run Count", "e"),
    ("path_len", "Path Length", "e"),
]
_COL_META = {k: (title, align) for k, title, align in ALL_COLS}


class FolderSidebar(tk.Frame):
    """Everything-style collapsible folder tree sidebar backed directly by the in-memory Index."""

    def __init__(self, master, app: "SearchWindow") -> None:
        super().__init__(master, bg=COLORS["window"])
        self.app = app
        s = app.ctl.settings
        bar = tk.Frame(self, bg=COLORS["header_bg"])
        bar.pack(fill="x")
        tk.Label(bar, text=_("Folders"), bg=COLORS["header_bg"], fg=COLORS["fg"], anchor="w").pack(side="left", padx=6, pady=2)
        self.v_subf = tk.BooleanVar(value=s.folders_sidebar_subfolders)
        ttk.Checkbutton(bar, text=_("Subfolders"), variable=self.v_subf, command=self._subf_changed).pack(side="right", padx=4)

        tf = ttk.Frame(self)
        tf.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tf, show="tree", selectmode="browse")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self._node_entry: dict[str, int] = {}
        self._populated: set[str] = set()
        self._last_index_key = (0, -1)
        self.tree.bind("<<TreeviewOpen>>", self._on_open)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

    def refresh_roots(self, force: bool = False) -> None:
        idx = self.app.engine.index
        key = (id(idx), len(idx.roots))
        if not force and key == self._last_index_key:
            return
        self._last_index_key = key
        self.tree.delete(*self.tree.get_children())
        self._node_entry.clear()
        self._populated.clear()
        self.tree.insert("", "end", iid="__all__", text=_("All Folders"), open=True)
        kids_map = idx.children_map()
        for r in idx.roots:
            rid = r.get("root_id", -1)
            if 0 <= rid < len(idx) and idx.alive[rid]:
                iid = f"e_{rid}"
                self._node_entry[iid] = rid
                node = self.tree.insert("", "end", iid=iid, text=r["path"], open=False)
                if any(idx.is_dir(cid) for cid in kids_map.get(rid, {}).values()):
                    self.tree.insert(node, "end", iid=f"dummy_{rid}", text="...")

    def _on_open(self, _e=None) -> None:
        sel = self.tree.focus()
        if not sel or sel in self._populated or sel not in self._node_entry:
            return
        self._populated.add(sel)
        dummy = f"dummy_{self._node_entry[sel]}"
        if self.tree.exists(dummy):
            self.tree.delete(dummy)
        idx = self.app.engine.index
        parent_id = self._node_entry[sel]
        kids_map = idx.children_map()
        subdirs = [cid for cid in kids_map.get(parent_id, {}).values() if idx.alive[cid] and idx.is_dir(cid)]
        subdirs.sort(key=lambda cid: idx.lower[cid])
        for cid in subdirs:
            iid = f"e_{cid}"
            if self.tree.exists(iid):
                continue
            self._node_entry[iid] = cid
            node = self.tree.insert(sel, "end", iid=iid, text=idx.names[cid], open=False)
            if any(idx.is_dir(gc) for gc in kids_map.get(cid, {}).values()):
                self.tree.insert(node, "end", iid=f"dummy_{cid}", text="...")

    def _on_select(self, _e=None) -> None:
        sel = self.tree.selection()
        if not sel or sel[0] == "__all__":
            self.app.set_folder_scope(None)
            return
        iid = sel[0]
        eid = self._node_entry.get(iid)
        if eid is not None:
            path = self.app.engine.index.full_path(eid).rstrip("\\")
            self.app.set_folder_scope((path, self.v_subf.get()))

    def _subf_changed(self) -> None:
        self.app.ctl.settings.folders_sidebar_subfolders = self.v_subf.get()
        self._on_select()


class VirtualList(tk.Frame):
    """Canvas-drawn table that only renders the visible rows, so millions of results stay fast."""

    COLS = [(k, t) for k, t, _a in ALL_COLS]

    def __init__(self, master, app: "SearchWindow") -> None:
        super().__init__(master)
        self.app = app
        s = app.engine.settings
        self.font = tkfont.Font(family="Segoe UI", size=s.font_size)
        self.bold_font = tkfont.Font(family="Segoe UI", size=s.font_size, weight="bold")
        self.rowh = self.font.metrics("linespace") + 4
        self._init_font_metrics()
        self.ids: list[int] = []
        self.first = 0
        self.sel: set[int] = set()
        self.cursor = -1
        self.anchor = -1
        self._hover_pos = -1
        self._resize = None
        self._dragged = False
        self._redraw_after = None
        self._meta_after = None
        self._last_redraw = 0.0
        self.last_scroll_time = 0.0
        self._wheel_rem = 0
        self._bg = COLORS["bg"]
        self._dir_cache_key = (0, -1, 0)
        self._dir_fit_cache: dict[int, str] = {}

        self.header = tk.Canvas(self, width=1, height=self.rowh + 2, bg=COLORS["header_bg"], highlightthickness=0)
        self.body = tk.Canvas(self, width=1, height=1, bg=COLORS["bg"], highlightthickness=0, takefocus=True)
        self.sb = ttk.Scrollbar(self, orient="vertical", command=self.yview)
        self.header.grid(row=0, column=0, sticky="ew")
        self.body.grid(row=1, column=0, sticky="nsew")
        self.sb.grid(row=0, column=1, rowspan=2, sticky="ns")
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        b = self.body
        b.bind("<Configure>", lambda e: self.redraw())
        b.bind("<Button-1>", self._click)
        b.bind("<Control-Button-1>", lambda e: self._click(e, ctrl=True))
        b.bind("<Shift-Button-1>", lambda e: self._click(e, shift=True))
        b.bind("<Double-Button-1>", self._double_click)
        b.bind("<Button-3>", self._right_click)
        b.bind("<Motion>", self._body_motion)
        b.bind("<Leave>", self._body_leave)
        b.bind("<MouseWheel>", self._wheel)
        b.bind("<FocusIn>", lambda e: self.redraw())
        b.bind("<FocusOut>", lambda e: self.redraw())
        for key, step in (("Up", -1), ("Down", 1), ("Prior", "page-"), ("Next", "page+"), ("Home", "home"), ("End", "end")):
            b.bind(f"<{key}>", lambda e, st=step: self._key_move(st, False))
            b.bind(f"<Shift-{key}>", lambda e, st=step: self._key_move(st, True))
        b.bind("<Return>", lambda e: self.app.open_selected())
        b.bind("<Delete>", lambda e: self.app.delete_selected())
        b.bind("<Shift-Delete>", lambda e: self.app.delete_permanently_selected())
        b.bind("<Control-a>", lambda e: self.select_all())
        self.header.bind("<Configure>", lambda e: self.draw_header())
        self.header.bind("<Button-1>", self._header_press)
        self.header.bind("<Double-Button-1>", self._header_double_click)
        self.header.bind("<B1-Motion>", self._header_drag)
        self.header.bind("<ButtonRelease-1>", self._header_release)
        self.header.bind("<Button-3>", self._header_right_click)
        self.header.bind("<Motion>", self._header_motion)
        self.header.bind("<MouseWheel>", self._wheel)

    # ---- columns & metrics ----------------------------------------------

    def active_cols(self) -> list[tuple[str, str, str]]:
        vis = self.app.engine.settings.visible_columns or DEFAULT_COLUMNS
        out = [(k, _COL_META[k][0], _COL_META[k][1]) for k in vis if k in _COL_META]
        if not out or out[0][0] != "name":
            out = [("name", "Name", "w")] + [c for c in out if c[0] != "name"]
        return out

    def _init_font_metrics(self) -> None:
        self._ascii_w = tuple(self.font.measure(chr(c)) if 32 <= c < 127 else 7 for c in range(128))
        self._max_ascii_w = max(self._ascii_w[32:127])
        self._cjk_w = max(self.font.measure("가"), self.font.measure("W"))
        self._max_char_w = max(self._max_ascii_w, self._cjk_w)
        self._ell_w = self.font.measure("…")
        self._wide_w: dict[str, int] = {}
        self._fit_cache: dict[tuple[str, int], str] = {}
        self._dir_cache_key = (0, -1, 0)
        self._dir_fit_cache = {}

    def _ensure_tcl_draw(self) -> None:
        if self.tk.eval("info procs _mf_draw_v2"):
            return
        self.tk.eval("""
proc _mf_draw_v2 {c fnt bfnt fg accfg rowh w rows} {
    $c delete all
    set w1 [expr {$w - 1}]
    set yoff [expr {$rowh - 4}]
    set tyoff [expr {$rowh / 2}]
    foreach r $rows {
        lassign $r y rowbg cur iconcol nm nm_bold cells
        set y1 [expr {$y + 4}]
        set y2 [expr {$y + $yoff}]
        set ty [expr {$y + $tyoff}]
        if {$rowbg ne ""} {
            $c create rectangle 0 $y $w [expr {$y + $rowh}] -fill $rowbg -outline ""
        }
        if {$cur ne ""} {
            $c create rectangle 0 $y $w1 [expr {$y + $rowh - 1}] -outline $cur -dash {1 2}
        }
        $c create rectangle 4 $y1 14 $y2 -fill $iconcol -outline ""
        if {$nm_bold} {
            $c create text 20 $ty -anchor w -font $bfnt -fill $accfg -text $nm
        } else {
            $c create text 20 $ty -anchor w -font $fnt -fill $fg -text $nm
        }
        foreach cell $cells {
            lassign $cell cx canchor ctxt
            if {$ctxt ne ""} {
                $c create text $cx $ty -anchor $canchor -font $fnt -fill $fg -text $ctxt
            }
        }
    }
}
""")

    def widths(self) -> dict:
        w = self.app.engine.settings.column_widths
        for col, dw in DEFAULT_COLUMN_WIDTHS.items():
            if col not in w:
                w[col] = dw
        return w

    def set_ids(self, ids: list[int], keep_view: bool = False) -> None:
        keep_ids = None
        if keep_view and self.sel:
            keep_ids = {self.ids[p] for p in self.sel if p < len(self.ids)}
        first = self.first if keep_view else 0
        self.ids = ids
        self.first = first
        self.sel = set()
        if keep_ids:
            self.sel = {p for p, i in enumerate(ids[:200000]) if i in keep_ids}
        self.cursor = min(self.cursor, len(ids) - 1) if keep_view else -1
        self.anchor = self.cursor
        self._hover_pos = -1
        self._clamp()
        self.redraw()
        new_sel_ids = {ids[p] for p in self.sel if p < len(ids)} if self.sel else set()
        if not keep_view or new_sel_ids != (keep_ids or set()):
            self.app.selection_changed()
        else:
            self.app.update_left_label()

    def selected_ids(self) -> list[int]:
        return [self.ids[p] for p in sorted(self.sel) if p < len(self.ids)]

    def set_font_size(self, size: int) -> None:
        self.font.configure(size=size)
        self.bold_font.configure(size=size)
        self.rowh = self.font.metrics("linespace") + 4
        self._init_font_metrics()
        self.header.configure(height=self.rowh + 2)
        self.draw_header()
        self.redraw()

    # ---- drawing --------------------------------------------------------

    def _page(self) -> int:
        return max(1, self.body.winfo_height() // self.rowh)

    def _clamp(self) -> None:
        self.first = max(0, min(self.first, max(0, len(self.ids) - self._page())))

    def _fit(self, text: str, width: int) -> str:
        if width <= 8 or not text:
            return ""
        n = len(text)
        if text.isascii():
            if n * self._max_ascii_w <= width:
                return text
        elif n * self._max_char_w <= width:
            return text
        key = (text, width)
        cached = self._fit_cache.get(key)
        if cached is not None:
            return cached
        avail = width - self._ell_w
        acc = 0
        cut = 0
        cut_found = False
        aw = self._ascii_w
        ww = self._wide_w
        for idx_ch, ch in enumerate(text):
            o = ord(ch)
            if o < 128:
                w = aw[o]
            else:
                w = ww.get(ch)
                if w is None:
                    w = self.font.measure(ch)
                    if len(ww) > 8192:
                        ww.clear()
                    ww[ch] = w
            acc += w
            if not cut_found and acc > avail:
                cut = idx_ch
                cut_found = True
            if acc > width:
                res = text[:cut] + "…"
                if len(self._fit_cache) > 16384:
                    self._fit_cache.clear()
                self._fit_cache[key] = res
                return res
        if len(self._fit_cache) > 16384:
            self._fit_cache.clear()
        self._fit_cache[key] = text
        return text

    def draw_header(self) -> None:
        h = self.header
        h.delete("all")
        h.configure(bg=COLORS["header_bg"])
        s = self.app.engine.settings
        widths = self.widths()
        x = 0
        for key, title, _align in self.active_cols():
            w = widths[key]
            label = _(title)
            if key == s.sort_key:
                label += "  ▲" if s.sort_ascending else "  ▼"
            h.create_text(x + 6, (self.rowh + 2) // 2, text=label, anchor="w", font=self.font, fill=COLORS["fg"])
            x += w
            h.create_line(x, 2, x, self.rowh, fill=COLORS["line"])
        h.create_line(0, self.rowh + 1, 4000, self.rowh + 1, fill=COLORS["line"])

    def request_redraw(self) -> None:
        if time.perf_counter() - self._last_redraw >= 0.012:
            self.redraw()
        elif self._redraw_after is None:
            self._redraw_after = self.after(10, self._flush_redraw)

    def _flush_redraw(self) -> None:
        self._redraw_after = None
        self.redraw()

    def _schedule_visible_meta(self) -> None:
        if self._meta_after is not None:
            self.after_cancel(self._meta_after)
        self._meta_after = self.after(80, self._fetch_visible_meta)

    def _fetch_visible_meta(self) -> None:
        self._meta_after = None
        engine = self.app.engine
        if engine.filling or engine.building:
            return
        idx = engine.index
        nvis = self.body.winfo_height() // self.rowh + 1
        vis_ids = [i for i in self.ids[self.first : self.first + nvis] if i < len(idx) and idx.mtime[i] == 0.0]
        if not vis_ids:
            return

        def work() -> None:
            for i in vis_ids:
                if i < len(idx) and idx.mtime[i] == 0.0:
                    idx.meta(i)
            idx.touch_meta()

        threading.Thread(target=work, daemon=True).start()

    def _cell_value(self, idx, i: int, col: str, is_dir: bool, show_dir_sizes: bool, sz_mode: str, folder_lbl: str, rh) -> str:
        if col == "path":
            return "" if idx.parent[i] < 0 else idx.parent_path(i)
        if col == "size":
            sz = idx.size[i]
            return (format_size(sz, sz_mode) if show_dir_sizes else "") if is_dir else format_size(sz, sz_mode)
        if col == "mtime":
            return format_time(idx.mtime[i])
        if col == "ctime":
            return format_time(idx.ctime[i])
        if col == "atime":
            return format_time(idx.atime[i])
        if col == "ext":
            return folder_lbl if is_dir else split_ext(idx.names[i]).upper()
        if col == "attrib":
            return format_attribs(idx.attrs[i])
        if col == "run_count":
            if rh is None or not rh.nonempty():
                return ""
            cnt = rh.count(idx.full_path(i))
            return f"{cnt:,}" if cnt > 0 else ""
        if col == "path_len":
            return str(len(idx.full_path(i)))
        return ""

    def redraw(self) -> None:
        if self._redraw_after is not None:
            self.after_cancel(self._redraw_after)
            self._redraw_after = None
        self._last_redraw = time.perf_counter()
        c = self.body
        if self._bg != COLORS["bg"]:
            self._bg = COLORS["bg"]
            c.configure(bg=self._bg)
        w, h = c.winfo_width(), c.winfo_height()
        engine = self.app.engine
        idx = engine.index
        n_idx = len(idx.names)
        s = engine.settings
        show_dir_sizes = s.show_folder_sizes and idx.folder_sizes_ready
        sz_mode = s.size_format
        total = len(self.ids)
        widths = self.widths()
        cols = self.active_cols()
        wn = widths["name"]
        name_w = wn - 24
        extra_cols = []
        cur_x = wn
        path_w = widths.get("path", 380) - 10
        for key, _title, align in cols[1:]:
            cw = widths[key]
            draw_x = (cur_x + cw - 8) if align == "e" else (cur_x + 6)
            extra_cols.append((key, align, draw_x, cw - 10))
            cur_x += cw

        cache_key = (id(idx), idx.rev, path_w)
        if self._dir_cache_key != cache_key:
            self._dir_cache_key = cache_key
            self._dir_fit_cache = {}
        dir_fit = self._dir_fit_cache
        if len(dir_fit) > 32768:
            dir_fit.clear()
        try:
            focus = c.focus_get() is c
        except (KeyError, tk.TclError):
            focus = False
        rowh = self.rowh
        page = max(1, h // rowh)
        max_first = max(0, total - page)
        if self.first > max_first:
            self.first = max_first
        elif self.first < 0:
            self.first = 0
        nvis = h // rowh + 1
        sel = self.sel
        cursor = self.cursor
        hover = self._hover_pos
        alt_bg = COLORS.get("alt_bg", "") if s.alternate_row_color else ""
        hover_bg = COLORS.get("hover_bg", "")
        sel_bg = COLORS["sel"] if focus else COLORS["sel_inactive"]
        dim_col = COLORS["dim"] if focus else ""
        fg = COLORS["fg"]
        acc_fg = COLORS["accent"]
        hl_terms = [t.lower() for t in query.highlight_terms(self.app.query_text(), self.app.flags())] if s.highlight_matches else []
        folder_col, file_col = COLORS["folder"], COLORS["file"]
        folder_label = _("Folder")
        names, parent, attrs, mtime_arr = idx.names, idx.parent, idx.attrs, idx.mtime
        rh = engine.run_history if s.run_history_enabled else None
        need_meta = False
        need_meta_cols = any(k in ("size", "mtime", "ctime", "atime") for k, _t, _a in cols)
        rows = []
        fit = self._fit
        for r in range(nvis):
            pos = self.first + r
            if pos >= total:
                break
            i = self.ids[pos]
            if i >= n_idx:
                continue
            is_dir = bool(attrs[i] & FILE_ATTRIBUTE_DIRECTORY)
            nm = names[i]
            if need_meta_cols and mtime_arr[i] == 0.0:
                need_meta = True
            if pos in sel:
                rbg = sel_bg
            elif pos == hover:
                rbg = hover_bg
            elif alt_bg and (pos & 1):
                rbg = alt_bg
            else:
                rbg = ""
            nm_low = idx.lower[i]
            nm_bold = 1 if (hl_terms and any(t in nm_low for t in hl_terms)) else 0
            cells = []
            for key, align, draw_x, avail_w in extra_cols:
                if key == "path":
                    p = parent[i]
                    if p < 0:
                        ctxt = ""
                    else:
                        ctxt = dir_fit.get(p)
                        if ctxt is None:
                            ctxt = fit(idx.parent_path(i), avail_w)
                            dir_fit[p] = ctxt
                else:
                    raw_val = self._cell_value(idx, i, key, is_dir, show_dir_sizes, sz_mode, folder_label, rh)
                    ctxt = raw_val if align == "e" else fit(raw_val, avail_w)
                cells.append((draw_x, align, ctxt))
            rows.append((
                r * rowh,
                rbg,
                dim_col if pos == cursor and focus else "",
                folder_col if is_dir else file_col,
                fit(nm, name_w),
                nm_bold,
                cells,
            ))
        self._ensure_tcl_draw()
        c.tk.call("_mf_draw_v2", c._w, self.font.name, self.bold_font.name, fg, acc_fg, rowh, w, rows)
        if need_meta and not engine.filling:
            self._schedule_visible_meta()
        if total <= page:
            self.sb.set(0, 1)
        else:
            self.sb.set(self.first / total, min(1.0, (self.first + page) / total))

    # ---- scrolling ------------------------------------------------------

    def yview(self, *args) -> None:
        total = len(self.ids)
        if args[0] == "moveto":
            self.first = int(float(args[1]) * total)
        elif args[0] == "scroll":
            n = int(args[1])
            self.first += n * (self._page() - 1 if args[2] == "pages" else 1)
        self._clamp()
        self.last_scroll_time = time.perf_counter()
        self.request_redraw()

    def _wheel(self, e) -> None:
        self._wheel_rem += e.delta
        steps = int(self._wheel_rem / 120)
        if steps:
            self._wheel_rem -= steps * 120
        elif e.delta:
            steps = 1 if e.delta > 0 else -1
            self._wheel_rem = 0
        self.first -= steps * 3
        self._clamp()
        self.last_scroll_time = time.perf_counter()
        self.request_redraw()

    def _ensure_visible(self, pos: int) -> None:
        if pos < self.first:
            self.first = pos
        elif pos >= self.first + self._page():
            self.first = pos - self._page() + 1
        self._clamp()

    # ---- selection & hover ----------------------------------------------

    def _pos_at(self, y: int) -> int:
        pos = self.first + y // self.rowh
        return pos if 0 <= pos < len(self.ids) else -1

    def _body_motion(self, e) -> None:
        pos = self._pos_at(e.y)
        if pos != self._hover_pos:
            self._hover_pos = pos
            self.request_redraw()

    def _body_leave(self, _e) -> None:
        if self._hover_pos != -1:
            self._hover_pos = -1
            self.request_redraw()

    def _click(self, e, ctrl: bool = False, shift: bool = False):
        self.body.focus_set()
        pos = self._pos_at(e.y)
        if pos < 0:
            if not ctrl and not shift:
                self.sel = set()
        elif shift and self.anchor >= 0:
            a, b = sorted((self.anchor, pos))
            self.sel = set(range(a, b + 1))
            self.cursor = pos
        elif ctrl:
            self.sel ^= {pos}
            self.cursor = self.anchor = pos
        else:
            self.sel = {pos}
            self.cursor = self.anchor = pos
        self.redraw()
        self.app.selection_changed()
        return "break"

    def _double_click(self, e) -> None:
        col = self._col_at(e.x)
        if col == "path" and self.app.engine.settings.open_path_on_dblclick:
            self.app.open_path()
        else:
            self.app.open_selected()

    def _right_click(self, e) -> None:
        self.body.focus_set()
        pos = self._pos_at(e.y)
        if pos >= 0 and pos not in self.sel:
            self.sel = {pos}
            self.cursor = self.anchor = pos
            self.redraw()
            self.app.selection_changed()
        self.app.show_context_menu(e.x_root, e.y_root)

    def _key_move(self, step, extend: bool):
        total = len(self.ids)
        if not total:
            return "break"
        cur = self.cursor if self.cursor >= 0 else 0
        if step == "home":
            new = 0
        elif step == "end":
            new = total - 1
        elif step == "page-":
            new = cur - self._page() + 1
        elif step == "page+":
            new = cur + self._page() - 1
        else:
            new = cur + step if self.cursor >= 0 else 0
        new = max(0, min(total - 1, new))
        if extend and self.anchor >= 0:
            a, b = sorted((self.anchor, new))
            self.sel = set(range(a, b + 1))
        else:
            self.sel = {new}
            self.anchor = new
        self.cursor = new
        self._ensure_visible(new)
        self.redraw()
        self.app.selection_changed()
        return "break"

    def select_all(self):
        self.sel = set(range(len(self.ids)))
        self.redraw()
        self.app.selection_changed()
        return "break"

    def invert_selection(self) -> None:
        self.sel = set(range(len(self.ids))) - self.sel
        self.redraw()
        self.app.selection_changed()

    # ---- header interaction & column sizing -----------------------------

    def _border_at(self, x: int):
        edge = 0
        widths = self.widths()
        for key, _t, _a in self.active_cols():
            edge += widths[key]
            if abs(x - edge) <= 4:
                return key
        return None

    def _col_at(self, x: int):
        edge = 0
        widths = self.widths()
        for key, _t, _a in self.active_cols():
            edge += widths[key]
            if x < edge:
                return key
        return None

    def _header_motion(self, e) -> None:
        self.header.configure(cursor="sb_h_double_arrow" if self._border_at(e.x) else "")

    def _header_press(self, e) -> None:
        self._dragged = False
        key = self._border_at(e.x)
        self._resize = (key, e.x, self.widths()[key]) if key else None

    def _header_double_click(self, e) -> None:
        key = self._border_at(e.x)
        if key:
            self.auto_fit_column(key)
            self._resize = None

    def _header_drag(self, e) -> None:
        if self._resize:
            key, x0, w0 = self._resize
            self.widths()[key] = max(36, w0 + e.x - x0)
            self._dragged = True
            self.draw_header()
            self.redraw()

    def _header_release(self, e) -> None:
        if not self._dragged and not self._resize:
            key = self._col_at(e.x)
            if key:
                self.app.sort_by(key)
        self._resize = None

    def _header_right_click(self, e) -> None:
        col = self._col_at(e.x)
        m = tk.Menu(self, tearoff=0)
        s = self.app.engine.settings
        for key, title, _a in ALL_COLS:
            on = key in s.visible_columns
            m.add_checkbutton(
                label=_(title),
                 state="disabled" if key == "name" else "normal",
                command=lambda k=key: self.app.toggle_column(k),
                variable=self.app.col_vars[key],
            )
            self.app.col_vars[key].set(on or key == "name")
        m.add_separator()
        if col:
            m.add_command(label=_("Size Column to Fit"), command=lambda c=col: self.auto_fit_column(c))
        m.add_command(label=_("Size All Columns to Fit"), command=self.auto_fit_all_columns)
        m.tk_popup(e.x_root, e.y_root)

    def auto_fit_column(self, col: str) -> None:
        idx = self.app.engine.index
        s = self.app.engine.settings
        show_dir_sizes = s.show_folder_sizes and idx.folder_sizes_ready
        rh = self.app.engine.run_history if s.run_history_enabled else None
        folder_lbl = _("Folder")
        title = _(_COL_META[col][0])
        best = self.font.measure(title + "  ▲") + 18
        sample = self.ids[self.first : self.first + max(60, self._page() * 2)]
        for i in sample:
            if i >= len(idx):
                continue
            if col == "name":
                best = max(best, self.font.measure(idx.names[i]) + 32)
            else:
                val = self._cell_value(idx, i, col, idx.is_dir(i), show_dir_sizes, s.size_format, folder_lbl, rh)
                if val:
                    best = max(best, self.font.measure(val) + 20)
        self.widths()[col] = max(44, min(720, best))
        self.draw_header()
        self.redraw()

    def auto_fit_all_columns(self) -> None:
        for key, _t, _a in self.active_cols():
            self.auto_fit_column(key)


class SearchWindow(tk.Toplevel):
    def __init__(self, ctl: "Controller", query_text: str = "") -> None:
        super().__init__(ctl.root)
        self.ctl = ctl
        s = ctl.settings
        self.q: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.seq = 0
        self._after = None
        self._hist_after = None
        self.last_rev = -1
        self.last_meta_rev = -1
        self.last_index_id = 0
        self.last_run = 0.0
        self._last_right_state = None
        self._last_search_text: str | None = None
        self._ime_comp = ""
        self._ime_hwnd = 0
        self._ime_proc = None
        self.error = ""
        self.folder_scope: tuple[str, bool] | None = None
        self._nav_stack: list[str] = [query_text] if query_text else [""]
        self._nav_pos = 0
        self._nav_jumping = False

        self.title("M-Finder")
        self.geometry(s.geometry)
        self.minsize(480, 240)
        self.configure(bg=COLORS["window"])
        theme.apply_window(self)
        if s.always_on_top:
            self.wm_attributes("-topmost", True)
        try:
            self.iconbitmap(ctl.icon_path)
        except tk.TclError:
            pass

        self.v_case = tk.BooleanVar(value=s.match_case)
        self.v_ww = tk.BooleanVar(value=s.match_whole_word)
        self.v_path = tk.BooleanVar(value=s.match_path)
        self.v_regex = tk.BooleanVar(value=s.regex)
        self.v_status = tk.BooleanVar(value=s.show_status_bar)
        self.v_preview = tk.BooleanVar(value=s.show_preview)
        self.v_ppos = tk.StringVar(value=s.preview_pos if s.preview_pos in ("bottom", "right", "left") else "right")
        self.v_ontop = tk.BooleanVar(value=s.always_on_top)
        self.v_sidebar = tk.BooleanVar(value=s.show_folders_sidebar)
        self.v_altrow = tk.BooleanVar(value=s.alternate_row_color)
        self.v_hl = tk.BooleanVar(value=s.highlight_matches)
        self.v_hide_empty = tk.BooleanVar(value=s.hide_empty_search)
        self.v_szfmt = tk.StringVar(value=s.size_format if s.size_format in ("kb", "auto", "bytes") else "kb")
        self.col_vars = {k: tk.BooleanVar(value=k in s.visible_columns or k == "name") for k, _t, _a in ALL_COLS}
        self._preview_after = None
        self.var = tk.StringVar(value=query_text)

        self._build_menu()
        top = ttk.Frame(self)
        top.pack(fill="x", padx=2, pady=2)
        self.cb_filter = ttk.Combobox(top, state="readonly", width=14)
        self.cb_filter.pack(side="left", padx=(0, 4))
        self.cb_filter.bind("<<ComboboxSelected>>", self._filter_changed)
        self.entry = ttk.Entry(top, textvariable=self.var, font=("Segoe UI", s.font_size))
        self.entry.pack(side="left", fill="x", expand=True)
        self.btn_hist = ttk.Button(top, text="▾", width=2, command=self.show_history_popup)
        self.btn_hist.pack(side="left", padx=(2, 0))

        self.outer_paned = tk.PanedWindow(self, orient="horizontal", sashwidth=5, bd=0, bg=COLORS["line"], sashrelief="flat")
        self.outer_paned.pack(fill="both", expand=True)
        self.sidebar = FolderSidebar(self.outer_paned, self)
        self.paned = tk.PanedWindow(self.outer_paned, orient="vertical", sashwidth=5, bd=0, bg=COLORS["line"], sashrelief="flat")
        self.list = VirtualList(self.paned, self)
        self.preview = PreviewPane(self.paned, self)
        self.layout_sidebar()
        self.layout_preview()

        self.statusbar = ttk.Frame(self)
        self.lbl_left = ttk.Label(self.statusbar, text="")
        self.lbl_right = ttk.Label(self.statusbar, text="")
        self.lbl_left.pack(side="left", padx=6)
        self.lbl_right.pack(side="right", padx=6)
        if s.show_status_bar:
            self.statusbar.pack(fill="x", side="bottom")
        self.refresh_filters()
        self.rebuild_bookmark_menu()

        self.var.trace_add("write", lambda *_a: self.schedule_search())
        self.entry.bind("<Down>", lambda e: self._focus_list())
        self.entry.bind("<Return>", lambda e: (self._commit_history(), self._focus_list()))
        self.entry.bind("<FocusOut>", self._on_entry_focus_out)
        for seq, fn in (
            ("<Escape>", ctl.quit),
            ("<Control-i>", lambda: self._toggle(self.v_case)),
            ("<Control-b>", lambda: self._toggle(self.v_ww)),
            ("<Control-u>", lambda: self._toggle(self.v_path)),
            ("<Control-r>", lambda: self._toggle(self.v_regex)),
            ("<Control-p>", self.options),
            ("<Control-Shift-F>", self.advanced_search),
            ("<Control-Shift-f>", self.advanced_search),
            ("<F2>", self.rename_selected),
            ("<Control-F2>", self.batch_rename_selected),
            ("<F5>", ctl.rebuild),
            ("<F6>", self.open_path),
            ("<Alt-Return>", self.properties_selected),
            ("<Control-t>", self.toggle_on_top_key),
            ("<Alt-d>", self.toggle_sidebar_key),
            ("<Alt-Left>", lambda: self.navigate_history(-1)),
            ("<Alt-Right>", lambda: self.navigate_history(1)),
            ("<Control-n>", ctl.new_window),
            ("<Control-w>", self.on_close),
            ("<Control-d>", self.add_bookmark),
            ("<Control-f>", self._focus_entry),
            ("<Control-l>", self._focus_entry),
            ("<F3>", self._focus_entry),
            ("<Control-Shift-C>", self.copy_full_path),
            ("<Control-Shift-c>", self.copy_full_path),
            ("<Control-Shift-X>", self.copy_files),
            ("<Control-Shift-x>", self.copy_files),
            ("<Control-c>", self._copy_shortcut),
            ("<Control-plus>", lambda: self.zoom(1)),
            ("<Control-equal>", lambda: self.zoom(1)),
            ("<Control-minus>", lambda: self.zoom(-1)),
            ("<Control-0>", lambda: self.zoom(0)),
            ("<F4>", self.toggle_preview_key),
            ("<Alt-p>", self.toggle_preview_key),
        ):
            self.bind(seq, lambda e, f=fn: (f(), "break")[1])
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self._install_ime_hook()
        self._set_title()
        self.entry.focus_set()

    @property
    def engine(self) -> Engine:
        return self.ctl.engine

    # ---- Windows IME live composition --------------------------------------

    def _entry_has_focus(self) -> bool:
        try:
            return self.focus_get() is self.entry
        except (KeyError, tk.TclError):
            return False

    def query_text(self) -> str:
        """Current search text including any active (uncommitted) IME composition."""
        text = self.var.get()
        comp = self._ime_comp
        if not comp:
            return text
        if not self._entry_has_focus():
            return text
        try:
            if self.entry.selection_present():
                a = self.entry.index("sel.first")
                b = self.entry.index("sel.last")
                return text[:a] + comp + text[b:]
            pos = self.entry.index("insert")
            return text[:pos] + comp + text[pos:]
        except tk.TclError:
            return text

    def _on_entry_focus_out(self, _e=None) -> None:
        if self._ime_comp:
            self._ime_comp = ""
            self.schedule_search()

    def _cancel_ime(self) -> None:
        self._ime_comp = ""
        if _imm32 is None or not self._ime_hwnd:
            return
        try:
            himc = _imm32.ImmGetContext(self._ime_hwnd)
            if himc:
                try:
                    _imm32.ImmNotifyIME(himc, 0x0015, 0x0004, 0)  # NI_COMPOSITIONSTR, CPS_CANCEL
                finally:
                    _imm32.ImmReleaseContext(self._ime_hwnd, himc)
        except Exception:
            pass

    def _install_ime_hook(self) -> None:
        """Track Win32 IME GCS_COMPSTR so CJK/Hangul search updates live while composing."""
        if _comctl32 is None or _imm32 is None or _IME_SUBCLASSPROC is None:
            return
        try:
            self.update_idletasks()
            hwnd = int(self.winfo_id())
            if not hwnd:
                return

            WM_NCDESTROY = 0x0082
            WM_IME_ENDCOMPOSITION = 0x010E
            WM_IME_COMPOSITION = 0x010F
            GCS_COMPSTR = 0x0008
            GCS_RESULTSTR = 0x0800

            def read_comp(h: int) -> str:
                himc = _imm32.ImmGetContext(h)
                if not himc:
                    return ""
                try:
                    sz = _imm32.ImmGetCompositionStringW(himc, GCS_COMPSTR, None, 0)
                    if sz <= 0:
                        return ""
                    buf = _ctypes.create_string_buffer(sz)
                    got = _imm32.ImmGetCompositionStringW(himc, GCS_COMPSTR, buf, sz)
                    if got <= 0:
                        return ""
                    return buf.raw[:got].decode("utf-16-le", errors="ignore")
                finally:
                    _imm32.ImmReleaseContext(h, himc)

            def wndproc(h, msg, wp, lp, u, _data):
                if msg == WM_NCDESTROY:
                    proc_ref = self._ime_proc
                    self._ime_hwnd = 0
                    self._ime_proc = None
                    try:
                        if proc_ref is not None:
                            _comctl32.RemoveWindowSubclass(h, proc_ref, u)
                    except Exception:
                        pass
                    return _comctl32.DefSubclassProc(h, msg, wp, lp)
                changed = False
                try:
                    if msg == WM_IME_COMPOSITION:
                        prev = self._ime_comp
                        if not self._entry_has_focus():
                            self._ime_comp = ""
                        elif lp & GCS_COMPSTR:
                            self._ime_comp = read_comp(h)
                        elif lp == 0 or (lp & GCS_RESULTSTR):
                            self._ime_comp = ""
                        changed = self._ime_comp != prev
                    elif msg == WM_IME_ENDCOMPOSITION:
                        if self._ime_comp:
                            self._ime_comp = ""
                            changed = True
                except Exception:
                    pass
                res = _comctl32.DefSubclassProc(h, msg, wp, lp)
                if changed:
                    try:
                        self.schedule_search()
                    except Exception:
                        pass
                return res

            proc = _IME_SUBCLASSPROC(wndproc)
            if _comctl32.SetWindowSubclass(hwnd, proc, _IME_SUBCLASS_UID, 0):
                self._ime_hwnd = hwnd
                self._ime_proc = proc
        except Exception:
            self._ime_hwnd = 0
            self._ime_proc = None

    def _uninstall_ime_hook(self) -> None:
        if _comctl32 is None or not self._ime_hwnd or self._ime_proc is None:
            self._ime_hwnd = 0
            self._ime_proc = None
            return
        try:
            hwnd, proc = self._ime_hwnd, self._ime_proc
            self._ime_hwnd = 0
            self._ime_proc = None
            _comctl32.RemoveWindowSubclass(hwnd, proc, _IME_SUBCLASS_UID)
        except Exception:
            self._ime_hwnd = 0
            self._ime_proc = None

    def destroy(self) -> None:
        self._uninstall_ime_hook()
        super().destroy()

    # ---- searching & history -----------------------------------------------

    def flags(self) -> query.Flags:
        return query.Flags(case=self.v_case.get(), ww=self.v_ww.get(), path=self.v_path.get(), regex=self.v_regex.get())

    def schedule_search(self) -> None:
        if self._after is not None:
            self.after_cancel(self._after)
            self._after = None
        if self.last_rev != -1 and self.query_text() == self._last_search_text:
            return
        self._after = self.after(30, self.run_search)
        if not self._nav_jumping:
            if self._hist_after is not None:
                self.after_cancel(self._hist_after)
            self._hist_after = self.after(900, self._commit_history)

    def _commit_history(self) -> None:
        self._hist_after = None
        full = self.query_text()
        q = full.strip()
        if q:
            self.ctl.settings.push_search_history(q)
        if not self._nav_jumping and (not self._nav_stack or self._nav_stack[self._nav_pos] != full):
            self._nav_stack = self._nav_stack[: self._nav_pos + 1] + [full]
            if len(self._nav_stack) > 60:
                self._nav_stack = self._nav_stack[-60:]
            self._nav_pos = len(self._nav_stack) - 1

    def navigate_history(self, delta: int) -> None:
        nxt = self._nav_pos + delta
        if 0 <= nxt < len(self._nav_stack):
            self._nav_pos = nxt
            self._nav_jumping = True
            self._cancel_ime()
            try:
                self.var.set(self._nav_stack[nxt])
            finally:
                self._nav_jumping = False

    def show_history_popup(self) -> None:
        hist = self.ctl.settings.search_history
        m = tk.Menu(self, tearoff=0)
        if not hist:
            m.add_command(label=_("(none)"), state="disabled")
        else:
            for q in hist[:25]:
                m.add_command(label=q if len(q) <= 70 else q[:67] + "…", command=lambda x=q: self.var.set(x))
            m.add_separator()
            m.add_command(label=_("Clear Search History"), command=self.clear_search_history)
        try:
            x = self.entry.winfo_rootx()
            y = self.entry.winfo_rooty() + self.entry.winfo_height()
        except tk.TclError:
            return
        m.tk_popup(x, y)

    def clear_search_history(self) -> None:
        self.ctl.settings.search_history.clear()
        try:
            self.ctl.settings.save()
        except OSError:
            pass

    def set_folder_scope(self, scope: tuple[str, bool] | None) -> None:
        if self.folder_scope != scope:
            self.folder_scope = scope
            self.run_search()

    def run_search(self, keep_view: bool = False) -> None:
        self._after = None
        self.cancel.set()
        cancel = self.cancel = threading.Event()
        self.seq += 1
        seq = self.seq
        s = self.ctl.settings
        text = self.query_text()
        self._last_search_text = text
        flags = self.flags()
        flt = s.current_filter
        fscope = self.folder_scope
        self.last_index_id = id(self.engine.index)
        self.last_run = time.time()
        rev = self.engine.index.rev
        meta_rev = self.engine.index.meta_rev
        self._set_title()
        self.preview.highlight()

        if s.hide_empty_search and not text.strip() and flt == "All" and fscope is None:
            self.error = ""
            self.list.set_ids([], keep_view=False)
            self.last_rev = rev
            self.last_meta_rev = meta_rev
            return

        def work() -> None:
            try:
                ids = self.engine.search(text, s.sort_key, s.sort_ascending, cancel, flags, flt, fscope)
            except query.QueryError as e:
                self.q.put(("error", seq, str(e)))
                return
            if ids is not None:
                self.q.put(("results", seq, ids, keep_view, rev, meta_rev))

        threading.Thread(target=work, daemon=True).start()

    def poll(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "results" and msg[1] == self.seq:
                    self.error = ""
                    self.list.set_ids(msg[2], keep_view=msg[3])
                    self.last_rev = msg[4]
                    self.last_meta_rev = msg[5]
                elif msg[0] == "error" and msg[1] == self.seq:
                    self.error = msg[2]
                    self.selection_changed()
        except queue.Empty:
            pass
        idx = self.engine.index
        if self.v_sidebar.get():
            self.sidebar.refresh_roots()
        scrolling = time.perf_counter() - self.list.last_scroll_time < 0.35
        if (
            not self.engine.building
            and not scrolling
            and (idx.rev != self.last_rev or id(idx) != self.last_index_id)
            and time.time() - self.last_run > 1.0
            and self.last_rev != -1
        ):
            self.run_search(keep_view=True)
        elif (
            not self.engine.building
            and not scrolling
            and idx.meta_rev != self.last_meta_rev
            and self.last_rev != -1
        ):
            s = self.ctl.settings
            if query.sort_needs_meta(s.sort_key) or query.query_needs_meta(self.query_text(), self.flags(), s.custom_macros()) or self.engine.temp_omissions:
                if time.time() - self.last_run > 0.4:
                    self.run_search(keep_view=True)
            else:
                self.last_meta_rev = idx.meta_rev
                self.list.request_redraw()
        self.update_right_label()

    def update_right_label(self) -> None:
        e = self.engine
        idx = e.index
        state = (e.building, e.filling, id(idx), idx.rev, e.status, len(e.temp_omissions))
        if state == self._last_right_state:
            return
        self._last_right_state = state
        if e.building:
            txt = e.status
        elif e.filling:
            txt = _("Reading file information...")
        elif not idx.roots:
            txt = e.status
        else:
            n = f"{idx.live_count():,} " + _("objects")
            if e.temp_omissions:
                n += f"  [{_('Omitted:')} {len(e.temp_omissions):,}]"
            kinds = {r["kind"] for r in idx.roots}
            if kinds <= {"ntfs", "filelist"} and "ntfs" in kinds:
                txt = n + "  (" + _("NTFS MFT + USN journal") + ")"
            elif not is_admin() and "ntfs" not in kinds:
                txt = n + "  (" + _("folder scan; run as administrator or install the service for MFT") + ")"
            else:
                txt = n
        self.lbl_right.configure(text=txt)

    def _set_title(self) -> None:
        t = self.query_text().strip()
        self.title(f"{t} - M-Finder" if t else "M-Finder")

    def sort_by(self, key: str) -> None:
        s = self.ctl.settings
        if key == s.sort_key:
            s.sort_ascending = not s.sort_ascending
        else:
            s.sort_key, s.sort_ascending = key, key in ("name", "path", "ext", "attrib")
        self.set_sort(s.sort_key, s.sort_ascending)

    def set_sort(self, key: str, ascending: bool) -> None:
        s = self.ctl.settings
        if (
            query.sort_needs_meta(key)
            and s.confirm_large_sort
            and len(self.list.ids) > 100000
            and self.engine.index.unfetched() > 0
        ):
            if not messagebox.askyesno(
                _("Confirm sort"),
                _("Sorting by size or date of this many items requires reading each file's information and may take several minutes.")
                + "\n\n" + _("Continue?"),
                parent=self,
            ):
                return
        s.sort_key, s.sort_ascending = key, ascending
        for w in self.ctl.windows:
            w.list.draw_header()
        self.run_search()

    def _toggle(self, var: tk.BooleanVar) -> None:
        var.set(not var.get())
        self.apply_flags()

    def apply_flags(self) -> None:
        s = self.ctl.settings
        s.match_case, s.match_whole_word, s.match_path, s.regex = (
            self.v_case.get(), self.v_ww.get(), self.v_path.get(), self.v_regex.get())
        self.run_search()

    # ---- view toggles & columns --------------------------------------------

    def toggle_column(self, key: str) -> None:
        if key == "name":
            self.col_vars["name"].set(True)
            return
        s = self.ctl.settings
        vis = list(s.visible_columns)
        if key in vis:
            vis.remove(key)
            self.col_vars[key].set(False)
        else:
            order = [k for k, _t, _a in ALL_COLS]
            vis.append(key)
            vis.sort(key=lambda k: order.index(k) if k in order else 99)
            self.col_vars[key].set(True)
        s.visible_columns = vis
        for w in self.ctl.windows:
            for k, bv in w.col_vars.items():
                bv.set(k in vis)
            w.list.draw_header()
            w.list.redraw()

    def set_size_format(self) -> None:
        self.ctl.settings.size_format = self.v_szfmt.get()
        for w in self.ctl.windows:
            w.v_szfmt.set(self.ctl.settings.size_format)
            w.list.redraw()
            w.update_left_label()

    def toggle_altrow(self) -> None:
        self.ctl.settings.alternate_row_color = self.v_altrow.get()
        for w in self.ctl.windows:
            w.v_altrow.set(self.ctl.settings.alternate_row_color)
            w.list.redraw()

    def toggle_highlight(self) -> None:
        self.ctl.settings.highlight_matches = self.v_hl.get()
        for w in self.ctl.windows:
            w.v_hl.set(self.ctl.settings.highlight_matches)
            w.list.redraw()

    def toggle_hide_empty(self) -> None:
        self.ctl.settings.hide_empty_search = self.v_hide_empty.get()
        for w in self.ctl.windows:
            w.v_hide_empty.set(self.ctl.settings.hide_empty_search)
            w.run_search()

    def toggle_on_top_key(self) -> None:
        self.v_ontop.set(not self.v_ontop.get())
        self.toggle_on_top()

    def toggle_on_top(self) -> None:
        on = self.v_ontop.get()
        self.ctl.settings.always_on_top = on
        self.wm_attributes("-topmost", on)

    def toggle_sidebar_key(self) -> None:
        self.v_sidebar.set(not self.v_sidebar.get())
        self.toggle_sidebar()

    def toggle_sidebar(self) -> None:
        self._remember_sidebar_size()
        on = self.v_sidebar.get()
        self.ctl.settings.show_folders_sidebar = on
        if not on and self.folder_scope is not None:
            self.folder_scope = None
            self.run_search()
        self.layout_sidebar()

    def _sidebar_shown(self) -> bool:
        return str(self.sidebar) in [str(p) for p in self.outer_paned.panes()]

    def _remember_sidebar_size(self) -> None:
        try:
            if self._sidebar_shown():
                w = self.sidebar.winfo_width()
                if w > 90:
                    self.ctl.settings.folders_sidebar_width = w
        except tk.TclError:
            pass

    def layout_sidebar(self) -> None:
        s = self.ctl.settings
        for w in (self.sidebar, self.paned):
            try:
                self.outer_paned.forget(w)
            except tk.TclError:
                pass
        if self.v_sidebar.get():
            self.sidebar.refresh_roots(force=True)
            self.outer_paned.add(self.sidebar, minsize=130, width=max(150, s.folders_sidebar_width), stretch="never")
        self.outer_paned.add(self.paned, minsize=200, stretch="always")

    # ---- filters / bookmarks -----------------------------------------------

    def refresh_filters(self) -> None:
        s = self.ctl.settings
        names = [f["name"] for f in s.filters] or ["All"]
        self.cb_filter.configure(values=[_(n) if n in DEFAULT_FILTER_NAMES else n for n in names])
        self._filter_names = names
        cur = s.current_filter if s.current_filter in names else names[0]
        s.current_filter = cur
        self.cb_filter.current(names.index(cur))

    def _filter_changed(self, _e=None) -> None:
        self.ctl.settings.current_filter = self._filter_names[self.cb_filter.current()]
        self.run_search()
        self.entry.focus_set()

    def add_filter(self) -> None:
        name = ask_text(self, _("Add to filters"), _("Filter name:"))
        if not name:
            return
        f = self.flags()
        self.ctl.set_filters(
            self.ctl.settings.filters + [{"name": name, "search": self.query_text(), "macro": "", "case": f.case, "ww": f.ww, "path": f.path, "regex": f.regex}]
        )

    def add_bookmark(self) -> None:
        cur_q = self.query_text()
        name = ask_text(self, _("Add to bookmarks"), _("Bookmark name:"), cur_q)
        if not name:
            return
        s = self.ctl.settings
        f = self.flags()
        self.ctl.set_bookmarks(s.bookmarks + [{
            "name": name, "search": cur_q, "filter": s.current_filter, "case": f.case, "ww": f.ww,
            "path": f.path, "regex": f.regex, "sort": s.sort_key, "asc": s.sort_ascending,
        }])

    def apply_bookmark(self, b: dict) -> None:
        s = self.ctl.settings
        self.v_case.set(b.get("case", False)); self.v_ww.set(b.get("ww", False))
        self.v_path.set(b.get("path", False)); self.v_regex.set(b.get("regex", False))
        s.sort_key, s.sort_ascending = b.get("sort", s.sort_key), b.get("asc", s.sort_ascending)
        if b.get("filter") and s.find_filter(b["filter"]):
            s.current_filter = b["filter"]
            self.refresh_filters()
        self._cancel_ime()
        self.var.set(b.get("search", ""))
        self.apply_flags()

    def rebuild_bookmark_menu(self) -> None:
        m = self.bookmark_menu
        m.delete(0, "end")
        m.add_command(label=_("Add to Bookmarks..."), command=self.add_bookmark, accelerator="Ctrl+D")
        m.add_command(label=_("Organize Bookmarks..."), command=lambda: organize_bookmarks(self))
        bms = self.ctl.settings.bookmarks
        if bms:
            m.add_separator()
        for b in bms:
            m.add_command(label=b["name"], command=lambda b=b: self.apply_bookmark(b))

    def quick_dupe_search(self, expr: str, sort_col: str = "name", asc: bool = True) -> None:
        cur = self.query_text().strip()
        # Strip previous bare dupe tokens so switching duplicate modes is clean
        cleaned = " ".join(w for w in cur.split() if w.lower() not in ("dupe:", "sizedupe:", "dmdupe:", "namepartdupe:", "unique:"))
        self._cancel_ime()
        self.var.set(f"{cleaned} {expr}".strip())
        self.set_sort(sort_col, asc)

    # ---- selection / actions --------------------------------------------------

    def _paths(self) -> list[str]:
        idx = self.engine.index
        return [idx.full_path(i) for i in self.list.selected_ids()]

    def selection_changed(self) -> None:
        self._schedule_preview()
        self.update_left_label()

    def update_left_label(self) -> None:
        n, sel = len(self.list.ids), len(self.list.sel)
        if self.error:
            self.lbl_left.configure(text=self.error)
        elif sel:
            idx = self.engine.index
            s = self.ctl.settings
            sel_ids = self.list.selected_ids()[:50000]
            known_bytes = sum(idx.size[i] for i in sel_ids if i < len(idx) and idx.size[i] > 0 and (not idx.is_dir(i) or s.show_folder_sizes))
            sz_txt = f"  ({format_size(known_bytes, 'auto')})" if known_bytes > 0 else ""
            self.lbl_left.configure(text=f"{sel:,} / {n:,} " + _("objects selected") + sz_txt)
        else:
            self.lbl_left.configure(text=f"{n:,} " + _("objects"))

    def _schedule_preview(self) -> None:
        if self._preview_after is not None:
            self.after_cancel(self._preview_after)
        self._preview_after = self.after(120, self._update_preview)

    def _update_preview(self) -> None:
        self._preview_after = None
        if not self.v_preview.get():
            return
        ids = self.list.selected_ids()
        if not ids:
            self.preview.clear()
        elif len(ids) > 1:
            self.preview.clear(f"{len(ids):,} " + _("objects selected"))
        else:
            self.preview.show_file(self.engine.index.full_path(ids[0]))

    def toggle_preview_key(self) -> None:
        self.v_preview.set(not self.v_preview.get())
        self.toggle_preview()

    def toggle_preview(self) -> None:
        self._remember_preview_size()
        self.ctl.settings.show_preview = self.v_preview.get()
        self.layout_preview()
        if self.v_preview.get():
            self.preview.path = ""
            self._update_preview()

    def set_preview_pos(self) -> None:
        """View > Preview Pane > Bottom / Right / Left."""
        self._remember_preview_size()
        s = self.ctl.settings
        s.preview_pos = self.v_ppos.get()
        s.show_preview = True
        self.v_preview.set(True)
        self.layout_preview()
        self.preview.path = ""
        self._update_preview()

    def _preview_shown(self) -> bool:
        return str(self.preview) in [str(p) for p in self.paned.panes()]

    def _remember_preview_size(self) -> None:
        try:
            if not self._preview_shown():
                return
            s = self.ctl.settings
            if str(self.paned.cget("orient")) == "horizontal":
                w = self.preview.winfo_width()
                if w > 100:
                    s.preview_width = w
            else:
                h = self.preview.winfo_height()
                if h > 60:
                    s.preview_height = h
        except tk.TclError:
            pass

    def layout_preview(self) -> None:
        """(Re)build the split between the result list and the preview pane."""
        s = self.ctl.settings
        for w in (self.list, self.preview):
            try:
                self.paned.forget(w)
            except tk.TclError:
                pass
        pos = self.v_ppos.get()
        side = pos in ("left", "right")
        self.paned.configure(orient="horizontal" if side else "vertical")
        if not s.show_preview:
            self.paned.add(self.list, minsize=80, stretch="always")
            return
        size = {"width": max(160, s.preview_width)} if side else {"height": max(80, s.preview_height)}
        pane_kw = dict(minsize=150 if side else 60, stretch="never", **size)
        if pos == "left":
            self.paned.add(self.preview, **pane_kw)
            self.paned.add(self.list, minsize=120, stretch="always")
        else:
            self.paned.add(self.list, minsize=120 if side else 80, stretch="always")
            self.paned.add(self.preview, **pane_kw)

    def open_selected(self) -> None:
        paths = self._paths()
        if len(paths) > 10 and not messagebox.askyesno(_("Confirm open"), _("Are you sure you want to open this many items?") + f" ({len(paths)})", parent=self):
            return
        for p in paths:
            try:
                winshell.open_item(p)
                self.engine.record_run(p)
            except OSError as e:
                messagebox.showerror("M-Finder", f"{p}\n\n{e}", parent=self)
                break

    def open_path(self) -> None:
        for p in self._paths()[:10]:
            winshell.reveal(p)

    def open_in_terminal(self) -> None:
        paths = self._paths()
        if paths:
            winshell.open_terminal(paths[0])

    def properties_selected(self) -> None:
        for p in self._paths()[:5]:
            winshell.show_properties(p)

    def _clip(self, text: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)

    def copy_files(self) -> None:
        paths = self._paths()
        if paths and not winshell.clipboard_files(paths, cut=False):
            self.copy_full_path()

    def cut_files(self) -> None:
        paths = self._paths()
        if paths:
            winshell.clipboard_files(paths, cut=True)

    def copy_full_path(self) -> None:
        self._clip("\r\n".join(self._paths()))

    def copy_name(self) -> None:
        idx = self.engine.index
        self._clip("\r\n".join(idx.names[i] for i in self.list.selected_ids()))

    def copy_parent_path(self) -> None:
        idx = self.engine.index
        self._clip("\r\n".join(idx.parent_path(i) for i in self.list.selected_ids()))

    def _copy_delimited(self, delimiter: str) -> None:
        ids = self.list.selected_ids()
        if not ids:
            return
        idx = self.engine.index
        s = self.ctl.settings
        cols = self.list.active_cols()
        show_dir_sizes = s.show_folder_sizes and idx.folder_sizes_ready
        rh = self.engine.run_history if s.run_history_enabled else None
        folder_lbl = _("Folder")
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=delimiter, lineterminator="\r\n")
        writer.writerow([_(t) for _k, t, _a in cols])
        for i in ids:
            is_d = idx.is_dir(i)
            row = [idx.names[i]]
            for key, _t, _a in cols[1:]:
                row.append(self.list._cell_value(idx, i, key, is_d, show_dir_sizes, s.size_format, folder_lbl, rh))
            writer.writerow(row)
        self._clip(buf.getvalue().rstrip("\r\n"))

    def copy_as_csv(self) -> None:
        self._copy_delimited(",")

    def copy_as_tsv(self) -> None:
        self._copy_delimited("\t")

    def _copy_shortcut(self) -> None:
        try:
            f = self.focus_get()
        except (KeyError, tk.TclError):
            f = None
        if f is self.entry:
            self.entry.event_generate("<<Copy>>")
        elif f is not None and str(f).startswith(str(self.preview)) and isinstance(f, tk.Text) and f.tag_ranges("sel"):
            f.event_generate("<<Copy>>")  # copy the text selected in the preview
        else:
            self.copy_full_path()

    def rename_selected(self) -> None:
        ids = self.list.selected_ids()
        if not ids:
            return
        if len(ids) > 1:
            BatchRenameDialog(self, ids)
            return
        entry_id = ids[0]
        idx = self.engine.index
        old_name = idx.names[entry_id]
        full = idx.full_path(entry_id)
        new_name = ask_text(self, _("Rename"), _("New name:"), old_name)
        if not new_name or new_name == old_name:
            return
        if any(ch in '<>:"/\\|?*' for ch in new_name) or new_name in (".", ".."):
            messagebox.showerror(_("Rename"), _("Invalid file name:") + f" {new_name!r}", parent=self)
            return
        dst = os.path.join(os.path.dirname(full), new_name)
        if os.path.exists(dst) and dst.lower() != full.lower():
            messagebox.showerror(_("Rename"), _("Target already exists:") + f"\n{dst}", parent=self)
            return
        try:
            os.rename(full, dst)
            idx.relocate(entry_id, new_name, idx.parent[entry_id])
            self.run_search(keep_view=True)
        except OSError as e:
            messagebox.showerror(_("Rename"), f"{full}\n\n{e}", parent=self)

    def batch_rename_selected(self) -> None:
        ids = self.list.selected_ids()
        if ids:
            BatchRenameDialog(self, ids)

    def copy_to_folder(self) -> None:
        self._transfer_selected(move=False)

    def move_to_folder(self) -> None:
        self._transfer_selected(move=True)

    def _transfer_selected(self, move: bool) -> None:
        ids = self.list.selected_ids()
        if not ids:
            return
        dest = filedialog.askdirectory(parent=self, title=_("Move to Folder") if move else _("Copy to Folder"))
        if not dest:
            return
        dest = os.path.normpath(dest)
        idx = self.engine.index
        paths = [idx.full_path(i) for i in ids]
        try:
            ok = winshell.copy_or_move(paths, dest, move=move)
        except OSError as e:
            messagebox.showerror("M-Finder", str(e), parent=self)
            return
        if ok and move:
            dest_id = idx.resolve(dest)
            for i, p in zip(ids, paths):
                if not os.path.lexists(p):
                    if dest_id is not None:
                        idx.relocate(i, os.path.basename(p.rstrip("\\/")), dest_id)
                    else:
                        idx.remove(i)
            self.run_search(keep_view=True)

    def omit_selected(self) -> None:
        paths = self._paths()
        if paths:
            self.engine.omit_paths(paths)
            self.run_search(keep_view=True)

    def clear_omissions(self) -> None:
        self.engine.clear_omissions()
        self.run_search(keep_view=True)

    def delete_selected(self) -> None:
        ids = self.list.selected_ids()
        if not ids:
            return
        idx = self.engine.index
        paths = [idx.full_path(i) for i in ids]
        winshell.recycle(paths)
        for i, p in zip(ids, paths):
            if not os.path.lexists(p):
                idx.remove(i)
        self.run_search(keep_view=True)

    def delete_permanently_selected(self) -> None:
        ids = self.list.selected_ids()
        if not ids:
            return
        idx = self.engine.index
        paths = [idx.full_path(i) for i in ids]
        winshell.delete_permanently(paths)
        for i, p in zip(ids, paths):
            if not os.path.lexists(p):
                idx.remove(i)
        self.run_search(keep_view=True)

    def export(self) -> None:
        f = filedialog.asksaveasfilename(
            parent=self, title=_("Export results"), defaultextension=".efu",
            filetypes=[("File list", "*.efu"), ("CSV", "*.csv"), ("Text", "*.txt")],
        )
        if not f:
            return
        try:
            filelist.export_results(self.engine.index, self.list.selected_ids() or self.list.ids, f)
        except OSError as e:
            messagebox.showerror("M-Finder", f"{e}", parent=self)

    def open_filelist(self) -> None:
        f = filedialog.askopenfilename(parent=self, filetypes=[("File list", "*.efu *.csv *.txt"), ("All", "*.*")])
        if f:
            self.ctl.add_filelist(os.path.normpath(f), self)

    def show_context_menu(self, x: int, y: int) -> None:
        m = tk.Menu(self, tearoff=0)
        st = "normal" if self.list.sel else "disabled"
        m.add_command(label=_("Open"), command=self.open_selected, state=st)
        m.add_command(label=_("Open Path"), command=self.open_path, state=st, accelerator="F6")
        m.add_command(label=_("Open in Terminal"), command=self.open_in_terminal, state=st)
        m.add_separator()
        m.add_command(label=_("Copy Files"), command=self.copy_files, state=st, accelerator="Ctrl+Shift+X")
        m.add_command(label=_("Cut Files"), command=self.cut_files, state=st)
        m.add_command(label=_("Copy Full Path to Clipboard"), command=self.copy_full_path, state=st, accelerator="Ctrl+Shift+C")
        m.add_command(label=_("Copy Name to Clipboard"), command=self.copy_name, state=st)
        m.add_command(label=_("Copy Path to Clipboard"), command=self.copy_parent_path, state=st)
        m.add_command(label=_("Copy as CSV"), command=self.copy_as_csv, state=st)
        m.add_command(label=_("Copy as TSV"), command=self.copy_as_tsv, state=st)
        m.add_separator()
        m.add_command(label=_("Copy to Folder..."), command=self.copy_to_folder, state=st)
        m.add_command(label=_("Move to Folder..."), command=self.move_to_folder, state=st)
        m.add_command(label=_("Rename..."), command=self.rename_selected, state=st, accelerator="F2")
        m.add_command(label=_("Omit Result"), command=self.omit_selected, state=st)
        m.add_separator()
        m.add_command(label=_("Delete (Recycle Bin)"), command=self.delete_selected, state=st, accelerator="Del")
        m.add_command(label=_("Delete Permanently"), command=self.delete_permanently_selected, state=st, accelerator="Shift+Del")
        m.add_separator()
        m.add_command(label=_("Properties"), command=self.properties_selected, state=st, accelerator="Alt+Enter")
        m.tk_popup(x, y)

    # ---- menus (kept strictly at 7 top-level cascades) --------------------------

    def _build_menu(self) -> None:
        ctl = self.ctl
        if theme.current == "dark":
            bar = theme.MenuBar(self)
            bar.pack(fill="x")
            self._menubar = bar
            add_menu = bar.add_menu
        else:
            native_mb = tk.Menu(self)
            self._menubar = native_mb

            def add_menu(label: str) -> tk.Menu:
                m = tk.Menu(native_mb, tearoff=0)
                native_mb.add_cascade(label=label, menu=m)
                return m

        f = add_menu(_("File"))
        f.add_command(label=_("New Search Window"), command=ctl.new_window, accelerator="Ctrl+N")
        f.add_command(label=_("Open File List..."), command=self.open_filelist)
        f.add_separator()
        f.add_command(label=_("Open"), command=self.open_selected, accelerator="Enter")
        f.add_command(label=_("Open Path"), command=self.open_path, accelerator="F6")
        f.add_command(label=_("Open in Terminal"), command=self.open_in_terminal)
        f.add_command(label=_("Properties"), command=self.properties_selected, accelerator="Alt+Enter")
        f.add_separator()
        f.add_command(label=_("Export..."), command=self.export)
        f.add_separator()
        f.add_command(label=_("Close"), command=self.on_close, accelerator="Ctrl+W")
        f.add_command(label=_("Exit"), command=ctl.quit, accelerator="Esc")

        e = add_menu(_("Edit"))
        e.add_command(label=_("Copy Files"), command=self.copy_files, accelerator="Ctrl+Shift+X")
        e.add_command(label=_("Cut Files"), command=self.cut_files)
        e.add_command(label=_("Copy Full Path"), command=self.copy_full_path, accelerator="Ctrl+Shift+C")
        e.add_command(label=_("Copy Name"), command=self.copy_name)
        e.add_command(label=_("Copy Path"), command=self.copy_parent_path)
        e.add_command(label=_("Copy as CSV"), command=self.copy_as_csv)
        e.add_command(label=_("Copy as TSV"), command=self.copy_as_tsv)
        e.add_separator()
        e.add_command(label=_("Copy to Folder..."), command=self.copy_to_folder)
        e.add_command(label=_("Move to Folder..."), command=self.move_to_folder)
        e.add_command(label=_("Rename..."), command=self.rename_selected, accelerator="F2")
        e.add_command(label=_("Advanced Rename..."), command=self.batch_rename_selected, accelerator="Ctrl+F2")
        e.add_separator()
        e.add_command(label=_("Select All"), command=lambda: self.list.select_all(), accelerator="Ctrl+A")
        e.add_command(label=_("Invert Selection"), command=lambda: self.list.invert_selection())
        e.add_separator()
        e.add_command(label=_("Omit Result"), command=self.omit_selected)
        e.add_command(label=_("Delete (Recycle Bin)"), command=self.delete_selected, accelerator="Del")
        e.add_command(label=_("Delete Permanently"), command=self.delete_permanently_selected, accelerator="Shift+Del")

        v = add_menu(_("View"))
        v.add_checkbutton(label=_("Status Bar"), variable=self.v_status, command=self.toggle_status)
        v.add_checkbutton(label=_("Folders Sidebar"), variable=self.v_sidebar, command=self.toggle_sidebar, accelerator="Alt+D")
        pm = tk.Menu(v, tearoff=0)
        pm.add_checkbutton(label=_("Show Preview Pane"), variable=self.v_preview, command=self.toggle_preview, accelerator="F4")
        pm.add_separator()
        for value, title in (("bottom", "Bottom"), ("right", "Right"), ("left", "Left")):
            pm.add_radiobutton(label=_(title), variable=self.v_ppos, value=value, command=self.set_preview_pos)
        v.add_cascade(label=_("Preview Pane"), menu=pm)
        cm = tk.Menu(v, tearoff=0)
        for key, title, _a in ALL_COLS:
            cm.add_checkbutton(
                label=_(title),
                state="disabled" if key == "name" else "normal",
                variable=self.col_vars[key],
                command=lambda k=key: self.toggle_column(k),
            )
        cm.add_separator()
        cm.add_command(label=_("Size All Columns to Fit"), command=lambda: self.list.auto_fit_all_columns())
        v.add_cascade(label=_("Columns"), menu=cm)
        szm = tk.Menu(v, tearoff=0)
        for val, lbl in (("kb", _("Kilobytes (KB)")), ("auto", _("Auto (B / KB / MB / GB)")), ("bytes", _("Exact Bytes"))):
            szm.add_radiobutton(label=lbl, variable=self.v_szfmt, value=val, command=self.set_size_format)
        v.add_cascade(label=_("Size Format"), menu=szm)
        v.add_separator()
        v.add_checkbutton(label=_("Always on Top"), variable=self.v_ontop, command=self.toggle_on_top, accelerator="Ctrl+T")
        v.add_checkbutton(label=_("Alternate Row Colors"), variable=self.v_altrow, command=self.toggle_altrow)
        v.add_checkbutton(label=_("Highlight Search Terms"), variable=self.v_hl, command=self.toggle_highlight)
        v.add_checkbutton(label=_("Hide Results When Search Is Empty"), variable=self.v_hide_empty, command=self.toggle_hide_empty)
        v.add_separator()
        v.add_command(label=_("Zoom In"), command=lambda: self.zoom(1), accelerator="Ctrl++")
        v.add_command(label=_("Zoom Out"), command=lambda: self.zoom(-1), accelerator="Ctrl+-")
        v.add_command(label=_("Reset Zoom"), command=lambda: self.zoom(0), accelerator="Ctrl+0")
        v.add_separator()
        sm = tk.Menu(v, tearoff=0)
        for key, title, _a in ALL_COLS:
            sm.add_command(label=_(title), command=lambda k=key: self.set_sort(k, k in ("name", "path", "ext", "attrib")))
        sm.add_separator()
        sm.add_command(label=_("Ascending"), command=lambda: self.set_sort(self.ctl.settings.sort_key, True))
        sm.add_command(label=_("Descending"), command=lambda: self.set_sort(self.ctl.settings.sort_key, False))
        v.add_cascade(label=_("Sort By"), menu=sm)

        s = add_menu(_("Search"))
        s.add_checkbutton(label=_("Match Case"), variable=self.v_case, command=self.apply_flags, accelerator="Ctrl+I")
        s.add_checkbutton(label=_("Match Whole Word"), variable=self.v_ww, command=self.apply_flags, accelerator="Ctrl+B")
        s.add_checkbutton(label=_("Match Path"), variable=self.v_path, command=self.apply_flags, accelerator="Ctrl+U")
        s.add_checkbutton(label=_("Enable Regex"), variable=self.v_regex, command=self.apply_flags, accelerator="Ctrl+R")
        s.add_separator()
        s.add_command(label=_("Advanced Search..."), command=self.advanced_search, accelerator="Ctrl+Shift+F")
        dm = tk.Menu(s, tearoff=0)
        dm.add_command(label=_("Duplicate Names (dupe:)"), command=lambda: self.quick_dupe_search("dupe:", "name", True))
        dm.add_command(label=_("Duplicate Sizes (sizedupe:)"), command=lambda: self.quick_dupe_search("sizedupe:", "size", False))
        dm.add_command(label=_("Duplicate Dates (dmdupe:)"), command=lambda: self.quick_dupe_search("dmdupe:", "mtime", False))
        dm.add_command(label=_("Duplicate Stems (namepartdupe:)"), command=lambda: self.quick_dupe_search("namepartdupe:", "name", True))
        dm.add_separator()
        dm.add_command(label=_("Unique Names (unique:)"), command=lambda: self.quick_dupe_search("unique:", "name", True))
        s.add_cascade(label=_("Find Duplicates"), menu=dm)
        s.add_separator()
        s.add_command(label=_("Add to Filters..."), command=self.add_filter)
        s.add_command(label=_("Organize Filters..."), command=lambda: organize_filters(self))

        self.bookmark_menu = add_menu(_("Bookmarks"))

        t = add_menu(_("Tools"))
        t.add_command(label=_("Options..."), command=self.options, accelerator="Ctrl+P")
        t.add_command(label=_("Rebuild Index"), command=ctl.rebuild, accelerator="F5")
        t.add_command(label=_("Compute Folder Sizes Now"), command=ctl.compute_folder_sizes)
        t.add_command(label=_("Run History..."), command=self.show_run_history)
        t.add_command(label=_("Clear Temporary Omissions"), command=self.clear_omissions)
        t.add_command(label=_("Clear Search History"), command=self.clear_search_history)
        t.add_separator()
        t.add_checkbutton(label=_("HTTP Server"), variable=ctl.http_var, command=ctl.toggle_http)
        t.add_checkbutton(label=_("ETP/FTP Server"), variable=ctl.etp_var, command=ctl.toggle_etp)
        if not is_admin() and os.name == "nt":
            t.add_separator()
            t.add_command(label=_("Restart as Administrator"), command=ctl.restart_as_admin)

        h = add_menu(_("Help"))
        h.add_command(label=_("Search Syntax"), command=lambda: SyntaxHelpDialog(self))
        h.add_command(label=_("Statistics"), command=self.show_statistics)
        h.add_command(label=_("About M-Finder"), command=self.about)

        if theme.current != "dark":
            self.config(menu=native_mb)

    def _focus_entry(self) -> None:
        self.entry.focus_set()
        self.entry.selection_range(0, "end")

    def _focus_list(self) -> None:
        self.list.body.focus_set()
        if self.list.ids and not self.list.sel:
            self.list.sel = {0}
            self.list.cursor = self.list.anchor = 0
            self.list.redraw()
            self.selection_changed()

    def toggle_status(self) -> None:
        self.ctl.settings.show_status_bar = self.v_status.get()
        if self.v_status.get():
            self.statusbar.pack(fill="x", side="bottom")
        else:
            self.statusbar.pack_forget()

    def zoom(self, delta: int) -> None:
        s = self.ctl.settings
        s.font_size = 10 if delta == 0 else max(6, min(32, s.font_size + delta))
        for w in self.ctl.windows:
            w.entry.configure(font=("Segoe UI", s.font_size))
            w.list.set_font_size(s.font_size)
            w.preview.set_font_size(s.font_size)

    def advanced_search(self) -> None:
        AdvancedSearchDialog(self)

    def show_run_history(self) -> None:
        RunHistoryDialog(self)

    def show_statistics(self) -> None:
        StatisticsDialog(self)

    def about(self) -> None:
        messagebox.showinfo(
            _("About M-Finder"),
            f"M-Finder {__version__}\n\n" + _("Fast instant file and folder search for Windows.") + "\n"
            + _("NTFS MFT indexing, USN journal live updates, and file content search."),
            parent=self,
        )

    def options(self) -> None:
        OptionsDialog(self)

    def on_close(self) -> None:
        self._remember_sidebar_size()
        self._remember_preview_size()
        self.ctl.close_window(self)


DEFAULT_FILTER_NAMES = {"All", "Audio", "Compressed", "Document", "Executable", "Folder", "Picture", "Video"}


class Controller:
    """Owns the Tk root, the shared engine, servers, tray icon and the search windows."""

    def __init__(self, settings: Settings, query_text: str = "", minimized: bool = False, headless: bool = False) -> None:
        self.settings = settings
        self.headless = headless
        self._minimized = minimized and not headless
        i18n.init(settings.language)
        self.root = tk.Tk()
        self.root.withdraw()
        theme.apply(self.root, settings.theme)
        from .tray import ensure_icon_file

        self.icon_path = ensure_icon_file(app_dir())
        self.engine = Engine(settings)
        self.q: queue.Queue = queue.Queue()
        self.engine.on_status = lambda t: self.q.put(("status", t))
        self.windows: list[SearchWindow] = []
        self.http = None
        self.etp = None
        self.http_var = tk.BooleanVar(master=self.root, value=False)
        self.etp_var = tk.BooleanVar(master=self.root, value=False)
        self.tray = None
        self.ipc = None
        self._quitting = False
        self._startup_done = False
        self._poll_id = None

        if headless:
            self.hidden = True
        elif not minimized:
            self.hidden = False
            self.new_window(query_text)
            self.root.update_idletasks()
        threading.Thread(target=self._startup, daemon=True).start()
        self._start_ipc()
        self._start_tray()
        if minimized and not headless:
            if self.tray is not None:
                self.hidden = True
            else:
                self.hidden = False
                self.new_window(query_text)
        if settings.http_enabled:
            self.toggle_http(force=True)
        if settings.etp_enabled:
            self.toggle_etp(force=True)
        self._poll_id = self.root.after(20, self._poll)

    # ---- lifecycle ---------------------------------------------------------------

    def _startup(self) -> None:
        e = self.engine
        if e.load():
            self.q.put(("ready",))
            time.sleep(0.08)
            e.start_monitors()
            e.start_background(delay=0.8)
        else:
            e.rebuild(save=False)
            self.q.put(("ready",))

    def _start_ipc(self) -> None:
        if not self.settings.ipc_enabled or os.name != "nt":
            return
        from .queryipc import QueryIpc

        try:
            self.ipc = QueryIpc(
                self.engine, on_show=lambda q: self.q.put(("show", q)), on_quit=lambda: self.q.put(("quit",))
            )
            self.ipc.start()
        except OSError:
            self.ipc = None

    def _start_tray(self) -> None:
        s = self.settings
        if not (s.tray_icon or self._minimized or s.global_hotkey) or os.name != "nt":
            return
        from .tray import Tray

        items = [("show", _("Show M-Finder")), ("new", _("New Search Window")), ("rebuild", _("Rebuild Index")), ("-", ""), ("exit", _("Exit"))]
        t = Tray(
            "M-Finder",
            self.icon_path,
            items,
            lambda ev: self.q.put(("tray", ev)),
            show_icon=bool(s.tray_icon or self._minimized),
        )
        if t.start():
            self.tray = t
            if s.global_hotkey and not t.set_hotkey(s.global_hotkey):
                messagebox.showwarning("M-Finder", _("Could not register the global hotkey (invalid or already in use)."))
        else:
            self.tray = None

    def settings_changed(self) -> None:
        """Apply settings that can take effect without a restart."""
        s = self.settings
        for w in self.windows:
            w.refresh_filters()
            w.v_altrow.set(s.alternate_row_color)
            w.v_hl.set(s.highlight_matches)
            w.v_hide_empty.set(s.hide_empty_search)
            w.entry.configure(font=("Segoe UI", s.font_size))
            w.list.set_font_size(s.font_size)
            w.run_search(keep_view=True)
        need_tray = bool(s.tray_icon or self._minimized or s.global_hotkey)
        if need_tray and self.tray is None:
            self._start_tray()
        elif not need_tray and self.tray is not None:
            self.tray.stop()
            self.tray = None
        elif self.tray is not None:
            self.tray.set_show_icon(bool(s.tray_icon or self._minimized))
            if s.global_hotkey:
                if not self.tray.set_hotkey(s.global_hotkey):
                    messagebox.showwarning("M-Finder", _("Could not register the global hotkey (invalid or already in use)."))
            else:
                self.tray.set_hotkey("")
        if self.http and self.http.running:
            self.toggle_http(force=True, restart=True)
        if self.etp and self.etp.running:
            self.toggle_etp(force=True, restart=True)

    def _poll(self) -> None:
        try:
            try:
                while True:
                    kind, *rest = self.q.get_nowait()
                    if kind == "ready":
                        self._startup_done = True
                        for w in self.windows:
                            if w.v_sidebar.get():
                                w.sidebar.refresh_roots(force=True)
                            w.run_search()
                    elif kind == "show":
                        self.show_or_open(rest[0])
                    elif kind == "tray":
                        self._on_tray(rest[0])
                    elif kind == "quit":
                        self.quit()
                        return
            except queue.Empty:
                pass
            for w in list(self.windows):
                w.poll()
        finally:
            if not self._quitting:
                self._poll_id = self.root.after(100, self._poll)

    @staticmethod
    def _win_hwnd(win: SearchWindow) -> int:
        if os.name != "nt":
            return 0
        try:
            import ctypes

            wid = win.winfo_id()
            return int(ctypes.windll.user32.GetParent(wid) or wid)
        except Exception:
            return 0

    def _is_foreground(self, win: SearchWindow) -> bool:
        try:
            if win.state() != "normal":
                return False
        except tk.TclError:
            return False
        if os.name == "nt":
            try:
                import ctypes

                fg = int(ctypes.windll.user32.GetForegroundWindow())
                hwnd = self._win_hwnd(win)
                return bool(fg and hwnd and fg == hwnd)
            except Exception:
                pass
        return win.focus_displayof() is not None

    def _bring_to_front(self, win: SearchWindow) -> None:
        win.deiconify()
        win.update_idletasks()
        if os.name == "nt":
            try:
                import ctypes

                u32 = ctypes.windll.user32
                k32 = ctypes.windll.kernel32
                hwnd = self._win_hwnd(win)
                if hwnd:
                    if u32.IsIconic(hwnd):
                        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    else:
                        u32.ShowWindow(hwnd, 5)  # SW_SHOW
                    fg = u32.GetForegroundWindow()
                    cur_tid = k32.GetCurrentThreadId()
                    fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
                    attached = bool(fg_tid and fg_tid != cur_tid and u32.AttachThreadInput(fg_tid, cur_tid, True))
                    try:
                        u32.BringWindowToTop(hwnd)
                        u32.SetForegroundWindow(hwnd)
                    finally:
                        if attached:
                            u32.AttachThreadInput(fg_tid, cur_tid, False)
            except Exception:
                pass
        keep_top = bool(win.v_ontop.get())
        try:
            win.attributes("-topmost", True)
            win.lift()
            if not keep_top:
                win.attributes("-topmost", False)
        except tk.TclError:
            win.lift()
        win.focus_force()

    def _on_tray(self, ev: str) -> None:
        if ev in ("hotkey", "toggle"):
            if self.windows and any(self._is_foreground(w) for w in self.windows):
                hide_to_tray = bool(self.settings.run_in_background and self.tray is not None and self.tray.show_icon)
                for w in self.windows:
                    if hide_to_tray:
                        w.withdraw()
                    else:
                        w.iconify()
            else:
                self.show_or_open("")
        elif ev == "show":
            self.show_or_open("")
        elif ev == "new":
            self.new_window()
        elif ev == "rebuild":
            self.rebuild()
        elif ev == "exit":
            self.quit()

    def new_window(self, query_text: str = "") -> SearchWindow:
        w = SearchWindow(self, query_text)
        self.windows.append(w)
        if self.engine.ready:
            w.run_search()
        return w

    def show_or_open(self, query_text: str) -> None:
        if not self.windows:
            w = self.new_window(query_text)
            self._bring_to_front(w)
            w._focus_entry()
            return
        w = self.windows[-1]
        self._bring_to_front(w)
        if query_text:
            w._cancel_ime()
            w.var.set(query_text)
        w._focus_entry()

    def close_window(self, win: SearchWindow) -> None:
        s = self.settings
        if len(self.windows) > 1:
            self.windows.remove(win)
            win.destroy()
        elif s.run_in_background and self.tray is not None and self.tray.show_icon:
            win.withdraw()
        elif self.headless:
            self.windows.remove(win)
            win.destroy()
            self.hidden = True
        else:
            self.quit()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        s = self.settings
        if self.windows:
            last = self.windows[-1]
            last._remember_sidebar_size()
            last._remember_preview_size()
            s.geometry = last.geometry()
        for w in self.windows:
            w.cancel.set()
            w._uninstall_ime_hook()
            try:
                w.preview.clear()
            except Exception:
                pass
            try:
                w.withdraw()
            except tk.TclError:
                pass
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass
        if self._poll_id is not None:
            try:
                self.root.after_cancel(self._poll_id)
            except tk.TclError:
                pass
            self._poll_id = None
        try:
            s.save()
        except OSError:
            pass
        if self.tray:
            self.tray.stop()
        if self.ipc:
            self.ipc.stop()
        if self.http:
            self.http.stop()
        if self.etp:
            self.etp.stop()
        self.engine.shutdown()
        self.root.destroy()

    # ---- shared actions ------------------------------------------------------------

    def rebuild(self) -> None:
        if self.engine.building:
            return

        def work() -> None:
            self.engine.rebuild(save=False)
            self.q.put(("ready",))

        threading.Thread(target=work, daemon=True).start()

    def compute_folder_sizes(self) -> None:
        def work() -> None:
            self.engine.index.ensure_meta(range(len(self.engine.index)))
            self.engine.index.compute_folder_sizes()
            self.engine.index.touch()

        threading.Thread(target=work, daemon=True).start()

    def add_filelist(self, path: str, parent) -> None:
        if path not in self.settings.filelists:
            self.settings.filelists.append(path)
            self.settings.save()
        if messagebox.askyesno("M-Finder", _("Rebuild the index now to include this file list?"), parent=parent):
            self.rebuild()

    def set_bookmarks(self, items: list[dict]) -> None:
        self.settings.bookmarks = items
        for w in self.windows:
            w.rebuild_bookmark_menu()

    def set_filters(self, items: list[dict]) -> None:
        self.settings.filters = items
        for w in self.windows:
            w.refresh_filters()
            w.run_search(keep_view=True)

    def _set_server(self, service, var: tk.BooleanVar, title: str, force: bool = False, restart: bool = False) -> None:
        if restart:
            service.stop()
        want = True if force else var.get()
        if service.running and not want:
            service.stop()
        elif want and not service.running:
            try:
                service.start()
            except OSError as e:
                messagebox.showerror(title, str(e))
        var.set(service.running)

    def toggle_http(self, force: bool = False, restart: bool = False) -> None:
        if self.http is None:
            from .httpserver import HttpService

            self.http = HttpService(self.engine)
        self._set_server(self.http, self.http_var, "HTTP Server", force, restart)

    def toggle_etp(self, force: bool = False, restart: bool = False) -> None:
        if self.etp is None:
            from .etp import EtpService

            self.etp = EtpService(self.engine)
        self._set_server(self.etp, self.etp_var, "ETP/FTP Server", force, restart)

    def restart_as_admin(self) -> None:
        if winshell.relaunch_as_admin("gui --new-instance"):
            self.quit()


def run(
    settings: Settings, query_text: str = "", minimized: bool = False, new_instance: bool = False, headless: bool = False
) -> int:
    if os.name == "nt" and not headless and settings.run_on_startup:
        try:
            winshell.set_run_on_startup(True)
        except OSError:
            pass
    if os.name == "nt" and settings.single_instance and not new_instance:
        from . import queryipc

        if queryipc.running():
            if headless:
                return 0
            try:
                queryipc.request({"op": "show", "query": query_text})
                return 0
            except OSError:
                pass
    Controller(settings, query_text, minimized, headless).root.mainloop()
    return 0

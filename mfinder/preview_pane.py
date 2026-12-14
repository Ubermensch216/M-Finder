"""The preview pane of a search window: picks the viewer for the selected file's format."""

from __future__ import annotations

import os
import queue
import re
import threading
import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING

from . import preview, theme, viewers
from .i18n import _
from .theme import COLORS
from .viewers import markdown as md_viewer, rhwp as rhwp_viewer, widgets

if TYPE_CHECKING:  # pragma: no cover
    from .gui import SearchWindow

_HTML_EXTS = frozenset({".html", ".htm"})
_MD_EXTS = md_viewer.MD_EXTS
_TOGGLE_EXTS = _HTML_EXTS | _MD_EXTS


class PreviewPane(tk.Frame):
    """Header (name, match counter, mode toggle, TOC, ◀ ▶, zoom) above the viewer that fits the file type."""

    def __init__(self, master, app: "SearchWindow") -> None:
        super().__init__(master, bg=COLORS["window"])
        self.app = app
        self.font_size = app.ctl.settings.font_size
        self.seq = 0
        self.q: queue.Queue = queue.Queue()
        self.path = ""
        self.active = None
        self.views: dict = {}
        self.loading = False
        self._load_job = None
        self.html_mode = "page"  # "page" | "code"
        self.md_mode = "preview"  # "preview" | "source"
        self._mode_hover = ""
        self._toc_items: list = []

        bar = tk.Frame(self, bg=COLORS["header_bg"])
        bar.pack(fill="x")
        self.lbl = tk.Label(bar, text="", anchor="w", bg=COLORS["header_bg"], fg=COLORS["fg"])
        self.lbl.pack(side="left", fill="x", expand=True, padx=6)

        # Mode toggle bar (Preview / Source) for Markdown and HTML files
        self.mode_bar = tk.Frame(bar, bg=COLORS["header_bg"])
        self.html_mode_bar = self.mode_bar  # backward-compatible alias
        self._mode_btns: dict[str, tk.Label] = {}
        for mode, label_key in (("source", "Source"), ("preview", "Preview")):
            lbl = tk.Label(
                self.mode_bar, text=_(label_key), bg=COLORS["header_bg"], fg=COLORS["dim"],
                padx=6, pady=1, cursor="hand2", relief="flat", bd=1,
            )
            lbl.pack(side="right", padx=1, pady=1)
            lbl.bind("<Button-1>", lambda e, m=mode: self._set_view_mode(m))
            lbl.bind("<Enter>", lambda e, m=mode: self._hover_mode(m))
            lbl.bind("<Leave>", lambda e: self._hover_mode(""))
            self._mode_btns[mode] = lbl
        self._draw_mode_buttons()

        # TOC dropdown button (shown for Markdown preview when headings exist)
        self.toc_btn = tk.Label(
            bar, text=_("TOC") + " ▾", bg=COLORS["header_bg"], fg=COLORS["fg"],
            padx=6, pady=1, cursor="hand2", relief="flat", bd=1,
        )
        self.toc_btn.bind("<Button-1>", self._show_toc_menu)
        self.toc_btn.bind("<Enter>", lambda e: self.toc_btn.configure(bg=COLORS["button"]))
        self.toc_btn.bind("<Leave>", lambda e: self.toc_btn.configure(bg=COLORS["header_bg"]))

        self._right_anchor = None
        for text, cmd in (("▶", lambda: self.step(1)), ("◀", lambda: self.step(-1)),
                          ("+", lambda: self.zoom(1)), ("−", lambda: self.zoom(-1))):
            btn = ttk.Button(bar, text=text, width=3, command=cmd)
            btn.pack(side="right", padx=1, pady=1)
            self._right_anchor = btn
        self.lbl_hits = tk.Label(bar, text="", bg=COLORS["header_bg"], fg=COLORS["dim"])
        self.lbl_hits.pack(side="right", padx=6)
        self.container = tk.Frame(self, bg=COLORS["bg"])
        self.container.pack(fill="both", expand=True)
        self.msg = tk.Label(self.container, text="", bg=COLORS["bg"], fg=COLORS["dim"], justify="center",
                            wraplength=420)

    # ---- viewer management -------------------------------------------------------------

    def _view(self, kind: str):
        v = self.views.get(kind)
        if v is None:
            cls = {"text": widgets.TextView, "rich": widgets.RichView, "sheet": widgets.SheetView,
                   "pdf": widgets.PdfView, "image": widgets.ImageView,
                   "hwppages": widgets.RhwpView}[kind]
            v = self.views[kind] = cls(self.container, self)
            if kind == "text":
                v.apply_theme(COLORS)
        return v

    def _activate(self, view) -> None:
        if self.active is view:
            return
        self._deactivate()
        if view is not None:
            view.frame.pack(fill="both", expand=True)
        self.active = view

    def _deactivate(self) -> None:
        if self.active is not None:
            self.active.frame.pack_forget()
            self.active = None
        self.msg.pack_forget()

    def _message(self, text: str) -> None:
        if self.active is not None:
            # free the heavy document (PDF handle, table widgets) of the previous file
            self.active.clear()
        self._deactivate()
        self.msg.configure(text=text)
        self.msg.pack(fill="both", expand=True)
        self.lbl_hits.configure(text="")

    def set_font_size(self, size: int) -> None:
        self.font_size = size
        v = self.views.get("text")
        if v is not None:
            v.set_font_size(size)

    def zoom(self, d: int) -> None:
        if self.active is not None:
            self.active.zoom_by(d)

    def _current_ext(self) -> str:
        return os.path.splitext(self.path)[1].lower() if self.path else ""

    def _active_toggle_mode(self) -> str:
        ext = self._current_ext()
        if ext in _HTML_EXTS:
            return "source" if self.html_mode == "code" else "preview"
        return self.md_mode

    def _draw_mode_buttons(self) -> None:
        cur = self._active_toggle_mode()
        for mode, lbl in self._mode_btns.items():
            active = mode == cur
            hovered = mode == self._mode_hover
            bg = COLORS["sel"] if active else (COLORS["button"] if hovered else COLORS["header_bg"])
            fg = COLORS["fg"] if active or hovered else COLORS["dim"]
            relief = "solid" if active else "flat"
            lbl.configure(bg=bg, fg=fg, relief=relief)

    def _hover_mode(self, mode: str) -> None:
        if self._mode_hover != mode:
            self._mode_hover = mode
            self._draw_mode_buttons()

    def _set_view_mode(self, mode: str) -> None:
        ext = self._current_ext()
        if ext in _HTML_EXTS:
            self._set_html_mode("code" if mode == "source" else "page")
        else:
            self._set_md_mode(mode)

    def _set_html_mode(self, mode: str) -> None:
        if mode == self.html_mode:
            return
        self.html_mode = mode
        self._draw_mode_buttons()
        if self.path:
            self.show_file(self.path, force=True)

    def _set_md_mode(self, mode: str) -> None:
        if mode not in ("preview", "source") or mode == self.md_mode:
            return
        self.md_mode = mode
        self._draw_mode_buttons()
        if self.path:
            self.show_file(self.path, force=True)

    def _update_toc_button(self, items: list) -> None:
        # Match M-md's TOC depth limit (H1..H4)
        self._toc_items = [it for it in items if getattr(it, "level", 99) <= 4]
        if self._toc_items and self._current_ext() in _MD_EXTS and self.md_mode == "preview":
            self.toc_btn.pack(side="right", after=self.mode_bar, padx=(2, 4), pady=1)
        else:
            self.toc_btn.pack_forget()

    def _show_toc_menu(self, event=None) -> None:
        if not self._toc_items or not isinstance(self.active, widgets.RichView):
            return
        menu = tk.Menu(self, tearoff=0)
        min_lvl = min(it.level for it in self._toc_items)
        for it in self._toc_items:
            indent = "  " * (it.level - min_lvl)
            title = it.text if len(it.text) <= 48 else it.text[:47] + "…"
            menu.add_command(
                label=f"{indent}{title}",
                command=lambda slug=it.slug: isinstance(self.active, widgets.RichView) and self.active.scroll_to_anchor(slug),
            )
        try:
            x = self.toc_btn.winfo_rootx()
            y = self.toc_btn.winfo_rooty() + self.toc_btn.winfo_height()
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    # ---- loading -----------------------------------------------------------------------

    def clear(self, msg: str = "") -> None:
        self.seq += 1
        if self._load_job is not None:
            self._load_job.cancel()
            self._load_job = None
        self.path = ""
        self._toc_items = []
        self.toc_btn.pack_forget()
        self.mode_bar.pack_forget()
        self.lbl.configure(text="")
        self._message(msg)

    def show_file(self, path: str, force: bool = False) -> None:
        """Parse ``path`` in a worker thread (big or odd files must not freeze the UI)."""
        if path == self.path and not force:
            return
        self.seq += 1
        seq = self.seq
        if self._load_job is not None:
            self._load_job.cancel()
        job = self._load_job = rhwp_viewer.Job()
        self.path = path
        self._toc_items = []
        self.toc_btn.pack_forget()
        if os.path.splitext(path)[1].lower() in _TOGGLE_EXTS:
            self.mode_bar.pack(side="right", after=self._right_anchor, padx=(4, 4), pady=1)
            self._draw_mode_buttons()
        else:
            self.mode_bar.pack_forget()
        self.lbl.configure(text=os.path.basename(path))
        self._message(_("Loading..."))
        st = self.app.ctl.settings
        rhwp_viewer.configure(st.rhwp_path, st.rhwp_webfonts, st.rhwp_enabled)
        h_mode = self.html_mode
        m_mode = self.md_mode
        is_dark = theme.current == "dark"

        def work() -> None:
            self.q.put((seq, path, viewers.load(path, html_mode=h_mode, md_mode=m_mode, rhwp_job=job, dark=is_dark)))

        threading.Thread(target=work, daemon=True).start()
        if not self.loading:
            self.loading = True
            self.after(40, self._poll)

    def _poll(self) -> None:
        try:
            while True:
                seq, path, loaded = self.q.get_nowait()
                if seq == self.seq:
                    self.loading = False
                    self._display(path, loaded)
                    return
                if loaded.kind == "hwppages" and loaded.model is not None:
                    try:
                        loaded.model.close()
                    except Exception:
                        pass
        except queue.Empty:
            pass
        self.after(40, self._poll)

    def _display(self, path: str, ld: "viewers.Loaded") -> None:
        name = os.path.basename(path)
        head = f"{name}  [{ld.label}]" if ld.label else name
        if ld.error:
            msgs = {
                "binary": _("This file has no text to preview (binary file)."),
                "folder": _("Folders have no preview."),
                "encrypted": _("This document is encrypted; its text cannot be previewed."),
                "unreadable": _("This file could not be read."),
                "nopdf": _("PDF preview needs the PyMuPDF library (pip install pymupdf)."),
                "toolarge": _("This picture is too large to preview."),
            }
            self.lbl.configure(text=head)
            self._message(msgs.get(ld.error, ld.error))
            return
        view = self._view(ld.kind)
        try:
            self._activate(view)
            self.update_idletasks()
            if ld.kind == "text":
                view.show(ld.model, syntax=ld.syntax)
            else:
                view.show(ld.model)
        except ValueError as e:
            self.lbl.configure(text=head)
            self._message(msgs_for(str(e)))
            return
        except Exception as e:  # a viewer bug must not break the window
            self.lbl.configure(text=head)
            self._message(_("This file could not be read.") + f"\n({type(e).__name__}: {e})")
            return
        self._update_toc_button(getattr(ld.model, "toc", []) if ld.kind == "rich" else [])
        info = getattr(view, "info", "")
        self.lbl.configure(text=f"{head}  {info}" if info else head)
        self.highlight()

    # ---- matches ---------------------------------------------------------------------------

    def _regex(self):
        q = self.app.query_text() if hasattr(self.app, "query_text") else self.app.var.get()
        terms = preview.search_terms(q)
        if not terms:
            return None, False
        fl = self.app.flags()
        alts = [t if fl.regex else re.escape(t) for t in terms]
        try:
            return re.compile("|".join(f"(?:{a})" for a in alts), 0 if fl.case else re.IGNORECASE), True
        except re.error:
            return None, True

    def pdf_terms(self) -> list[str]:
        q = self.app.query_text() if hasattr(self.app, "query_text") else self.app.var.get()
        return [] if self.app.flags().regex else preview.search_terms(q)

    def case_sensitive(self) -> bool:
        return bool(self.app.flags().case)

    def highlight(self) -> None:
        v = self.active
        if v is None or not self.path:
            return
        if isinstance(v, widgets.ImageView):  # nothing to search in a picture
            self.lbl_hits.configure(text="")
            return
        rx, wanted = self._regex()
        n = v.highlight(rx)
        if isinstance(v, widgets.PdfView):
            self.lbl_hits.configure(text=_("Searching...") if rx is not None and v.pdf_pending() else "")
            return
        if n:
            self.step(1)
        else:
            self.lbl_hits.configure(text=_("No matches") if wanted else "")

    def render_done(self, view) -> None:
        """A time-sliced viewer finished drawing: now matches can be marked."""
        if view is self.active:
            self.highlight()

    def hits_ready(self, view) -> None:
        if view is self.active:
            if view.hits:
                self.step(1)
            else:
                self.lbl_hits.configure(text=_("No matches"))

    def step(self, d: int) -> None:
        v = self.active
        if v is None:
            return
        cur, total = v.step(d)
        self.lbl_hits.configure(text=f"{cur:,} / {total:,}" if total else "")


def msgs_for(code: str) -> str:
    return {
        "encrypted": _("This document is encrypted; its text cannot be previewed."),
        "binary": _("This file has no text to preview (binary file)."),
    }.get(code, _("This file could not be read.") + (f"\n({code})" if code else ""))

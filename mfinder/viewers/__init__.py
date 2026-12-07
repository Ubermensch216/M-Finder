"""Format-aware file viewers for the preview pane.

``load(path)`` runs off the UI thread and returns a :class:`Loaded` describing *what* to show;
the Tk widgets in :mod:`mfinder.viewers.widgets` then display it.
"""

from __future__ import annotations

import importlib.util
import os
import zipfile
from dataclasses import dataclass
from typing import Any

from .. import preview

HAVE_PDF = importlib.util.find_spec("pymupdf") is not None

#: extensions that get a dedicated, formatted viewer
RICH_EXTS = {
    ".hwpx": "HWPX", ".hwp": "HWP", ".docx": "Word", ".xlsx": "Excel", ".pdf": "PDF",
    ".md": "Markdown", ".markdown": "Markdown", ".mdown": "Markdown", ".mkd": "Markdown", ".mkdn": "Markdown",
    ".html": "HTML", ".htm": "HTML", ".txt": "Text",
}


@dataclass
class Loaded:
    kind: str = ""  # text | rich | sheet | pdf | image | hwppages
    model: Any = None
    label: str = ""
    error: str = ""  # binary | folder | encrypted | unreadable | nopdf | <message>
    syntax: str = ""  # optional syntax mode for TextView (e.g. "markdown")


def _text(path: str, label: str = "", syntax: str = "") -> Loaded:
    pv = preview.load(path)
    if pv.error:
        return Loaded(error=pv.error, label=pv.kind or label)
    return Loaded("text", (pv.text, pv.truncated), label or pv.kind, syntax=syntax)


def load(path: str, html_mode: str = "page", md_mode: str = "preview", rhwp_job: Any = None,
         dark: bool | None = None) -> Loaded:
    """Parse ``path`` for display. Never raises."""
    from . import docx, html as html_viewer, hwp, hwpx, image, markdown, rhwp, xlsx

    ext = os.path.splitext(path)[1].lower()
    label = RICH_EXTS.get(ext, "")
    try:
        if os.path.isdir(path):
            return Loaded(error="folder")
        if ext == ".pdf":
            if not HAVE_PDF:
                return Loaded(error="nopdf", label=label)
            return Loaded("pdf", path, label)
        if ext in image.EXTS:
            try:
                return Loaded("image", image.read(path), image.EXTS[ext])
            except image.ImageError as e:
                return Loaded(error="toolarge" if str(e) == "too large" else "unreadable", label=image.EXTS[ext])
            except OSError as e:
                return Loaded(error=str(e) or "unreadable", label=image.EXTS[ext])
        if ext == ".txt":
            return _text(path, label)
        if ext in (".html", ".htm") and html_mode in ("code", "source"):
            return _text(path, label)
        if ext in markdown.MD_EXTS and md_mode in ("source", "code"):
            return _text(path, label, syntax="markdown")
        if ext in rhwp.EXTS and HAVE_PDF:  # exact page rendering by rhwp + PyMuPDF
            doc = rhwp.open_doc(path, job=rhwp_job)
            if doc is not None:
                return Loaded("hwppages", doc, label)
            if rhwp_job is not None and rhwp_job.cancelled:
                return Loaded(error="cancelled", label=label)
        try:
            if ext == ".docx":
                return Loaded("rich", docx.read(path), label)
            if ext == ".hwpx":
                return Loaded("rich", hwpx.read(path), label)
            if ext == ".hwp":
                return Loaded("rich", hwp.read(path), label)
            if ext in markdown.MD_EXTS:
                is_dark = dark
                if is_dark is None:
                    from .. import theme

                    is_dark = theme.current == "dark"
                return Loaded("rich", markdown.read(path, dark=is_dark), label)
            if ext in (".html", ".htm"):
                return Loaded("rich", html_viewer.read(path), label)
            if ext == ".xlsx":
                return Loaded("sheet", xlsx.read(path), label)
        except hwp.ViewerError as e:
            return Loaded(error=str(e), label=label)
        except (zipfile.BadZipFile, KeyError, ValueError, TypeError, AttributeError, IndexError, OSError, RecursionError):
            # unreadable as that format: show whatever text can be extracted
            alt = _text(path, label)
            if not alt.error:
                alt.label = f"{label} (text only)"
            else:
                alt.error = alt.error if alt.error != "binary" else "unreadable"
            return alt
        return _text(path)
    except OSError as e:
        return Loaded(error=str(e) or "unreadable")
    except Exception as e:  # a parser bug must never take the UI down
        return Loaded(error=f"unreadable: {type(e).__name__}")

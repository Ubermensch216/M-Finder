"""Display formatting helpers."""

from __future__ import annotations

import time


_TIME_CACHE: dict[int, str] = {}


def format_size(size: int, mode: str = "kb") -> str:
    """File size formatted as KB (default), auto units, or exact bytes."""
    if size < 0:
        return ""
    if mode == "bytes":
        return f"{size:,} B"
    if mode == "auto":
        if size < 1024:
            return f"{size} B"
        for unit, shift in (("KB", 10), ("MB", 20), ("GB", 30)):
            if size < (1 << (shift + 10)):
                val = size / (1 << shift)
                return f"{val:,.1f} {unit}" if val < 100 else f"{val:,.0f} {unit}"
        return f"{size / (1 << 40):,.2f} TB"
    if size == 0:
        return "0 KB"
    return f"{(size + 1023) >> 10:,} KB"


def format_time(epoch: float) -> str:
    if epoch <= 0:
        return ""
    m = int(epoch) // 60
    s = _TIME_CACHE.get(m)
    if s is not None:
        return s
    try:
        s = time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch))
    except (OverflowError, OSError, ValueError):
        return ""
    if len(_TIME_CACHE) > 32768:
        _TIME_CACHE.clear()
    _TIME_CACHE[m] = s
    return s


_ATTR_LETTERS = (
    (0x1, "R"), (0x2, "H"), (0x4, "S"), (0x10, "D"), (0x20, "A"),
    (0x100, "T"), (0x400, "L"), (0x800, "C"), (0x1000, "O"), (0x2000, "I"), (0x4000, "E"),
)


def format_attribs(attrs: int) -> str:
    if not attrs:
        return ""
    return "".join(ch for bit, ch in _ATTR_LETTERS if attrs & bit)


def split_ext(name: str) -> str:
    dot = name.rfind(".")
    return name[dot + 1 :].lower() if dot > 0 else ""


def split_stem(name: str) -> str:
    dot = name.rfind(".")
    return name[:dot] if dot > 0 else name

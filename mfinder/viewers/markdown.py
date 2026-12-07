"""Markdown (.md/.markdown/.mdown/.mkd/.mkdn) reader -> ``model.Doc``.

Benchmarked against M-md's rendering pipeline:
- Light/Dark theme palette matching M-md's ``themes.css``
- YAML front matter summary card (``문서 정보``)
- GitHub Alerts (``[!NOTE]``, ``[!TIP]``, ``[!IMPORTANT]``, ``[!WARNING]``, ``[!CAUTION]``)
- Syntax-highlighted fenced code blocks with language badge & copy header
- Mermaid diagram blocks & LaTeX inline/display math formatting
- GFM tables (header + zebra striping), task lists, footnotes, definition lists, ``<details>``
- Inline ``<kbd>``, ``<mark>``/``==mark==``, ``<sup>``/``<sub>``, HTML tags, ``:emoji:``, images
- Heading slugs, Table of Contents (``Doc.toc``), and reading statistics (``Doc.info``)
"""

from __future__ import annotations

import html as _html
import os
import re

from . import common as C
from .md_syntax import MD_THEMES, format_math_runs, highlight_code_line, normalize_lang
from .model import Cell, CodeHeader, Doc, Image, Para, Run, Table, TocItem

MD_EXTS = frozenset({".md", ".markdown", ".mdown", ".mkd", ".mkdn"})
MAX_BYTES = 4 << 20
HEADING_SIZE = {1: 2.0, 2: 1.5, 3: 1.25, 4: 1.08, 5: 1.0, 6: 0.9}
CODE_BG = MD_THEMES["light"]["code_bg"]
LINK = MD_THEMES["light"]["link"]

ALERT_META: dict[str, tuple[str, str]] = {
    "note": ("ℹ", "참고"),
    "tip": ("💡", "팁"),
    "important": ("❗", "중요"),
    "warning": ("⚠", "주의"),
    "caution": ("🛑", "경고"),
}

_EMOJI: dict[str, str] = {
    "smile": "😄", "grinning": "😀", "joy": "😂", "wink": "😉", "blush": "😊", "thinking": "🤔",
    "thumbsup": "👍", "+1": "👍", "thumbsdown": "👎", "-1": "👎", "clap": "👏", "pray": "🙏",
    "heart": "❤️", "fire": "🔥", "sparkles": "✨", "star": "⭐", "star2": "🌟", "zap": "⚡",
    "rocket": "🚀", "tada": "🎉", "bulb": "💡", "memo": "📝", "book": "📖", "bookmark": "🔖",
    "link": "🔗", "pushpin": "📌", "paperclip": "📎", "wrench": "🔧", "hammer": "🔨", "gear": "⚙️",
    "lock": "🔒", "key": "🔑", "mag": "🔍", "bug": "🐛", "warning": "⚠️", "x": "❌",
    "white_check_mark": "✅", "heavy_check_mark": "✔️", "check": "✔️", "question": "❓",
    "exclamation": "❗", "info": "ℹ️", "information_source": "ℹ️", "no_entry": "⛔",
    "construction": "🚧", "hourglass": "⏳", "clock": "🕒", "calendar": "📅", "folder": "📁",
    "page_facing_up": "📄", "chart_with_upwards_trend": "📈", "package": "📦", "bell": "🔔",
    "eyes": "👀", "point_right": "👉", "arrow_right": "➡️", "100": "💯", "art": "🎨",
    "computer": "💻", "keyboard": "⌨️", "globe_with_meridians": "🌐", "shield": "🛡️",
}

_INLINE = re.compile(
    r"(?P<code>`+)(?P<codetext>.+?)(?P=code)"
    r"|(?P<math>(?<!\\)\$(?!\s)(?P<mathtext>[^$\n]+?)(?<!\s)\$)"
    r"|!\[(?P<alt>[^\]]*)\]\((?P<src><[^>]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\)"
    r"|\[(?P<ltext>[^\]]+)\]\((?P<href><[^>]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\)"
    r"|\[\^(?P<fn>[^\]\s]+)\]"
    r"|<(?P<auto>https?://[^>\s]+)>"
    r"|<(?P<mailto>[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})>"
    r"|<br\s*/?>"
    r"|<img\s+(?P<imgattrs>[^>]+?)/?>"
    r"|<a\s+(?P<aattrs>[^>]+?)>(?P<atext>.*?)</a>"
    r"|<kbd>(?P<kbd>.*?)</kbd>"
    r"|<mark>(?P<hmark>.*?)</mark>"
    r"|<sup>(?P<sup>.*?)</sup>"
    r"|<sub>(?P<sub>.*?)</sub>"
    r"|<(?:b|strong)>(?P<hb>.*?)</(?:b|strong)>"
    r"|<(?:i|em)>(?P<hi>.*?)</(?:i|em)>"
    r"|<u>(?P<hu>.*?)</u>"
    r"|<(?:s|del|strike)>(?P<hs>.*?)</(?:s|del|strike)>"
    r"|<code>(?P<hcode>.*?)</code>"
    r"|==(?P<mark>[^=\n]+?)=="
    r"|(?P<bi>\*\*\*|___)(?P<bitext>.+?)(?P=bi)"
    r"|(?P<b>\*\*|__)(?P<btext>.+?)(?P=b)"
    r"|(?P<s>~~)(?P<stext>.+?)(?P=s)"
    r"|(?<![\w*])(?P<i>[*_])(?P<itext>[^\s*_][^*_]*?)(?P=i)(?![\w*])"
    r"|:(?P<emoji>[a-z0-9_+-]{1,32}):"
    r"|(?P<url>https?://[^\s<>)\]]+)",
    re.I,
)

_ATTR_RE = re.compile(r'([A-Za-z_:][\w:.-]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))')

_style = C.style_run
_load_image = C.load_local_image


def _palette(dark: bool = False) -> dict[str, str]:
    return MD_THEMES["dark" if dark else "light"]


def _parse_attrs(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _ATTR_RE.finditer(raw):
        out[m.group(1).lower()] = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else m.group(4))
    return out


def _unescape(s: str) -> str:
    s = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|>~<$=])", r"\1", s)
    if "&" in s:
        s = _html.unescape(s)
    return s


def _strip_angle(u: str) -> str:
    u = u.strip()
    return u[1:-1].strip() if u.startswith("<") and u.endswith(">") else u


def _is_external(href: str) -> bool:
    return bool(re.match(r"^(?:https?:|mailto:|tel:)", href, re.I))


class _Slugger:
    """GitHub-compatible heading slugger (keeps Unicode/Hangul letters)."""

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}

    def slug(self, text: str) -> str:
        s = text.strip().lower()
        s = re.sub(r"[^\w\s-]", "", s, flags=re.U)
        s = re.sub(r"\s+", "-", s).strip("-") or "section"
        n = self._seen.get(s, 0)
        self._seen[s] = n + 1
        return s if n == 0 else f"{s}-{n}"


# ---- YAML front matter (M-md extractFrontMatter + renderMeta) -------------------------

_FM_RE = re.compile(r"^---[ \t]*\n(.*?)\n(?:---|\.\.\.)[ \t]*(?:\n|$)", re.S)


def extract_front_matter(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Extract leading YAML front matter as ``[(key, formatted_value)]``.

    Returns ``(body, items)``; if the block is not valid YAML key/value pairs,
    returns the original text unchanged.
    """
    src = text.lstrip("\ufeff")
    m = _FM_RE.match(src)
    if not m:
        return src, []
    raw_lines = m.group(1).splitlines()
    items: list[tuple[str, str]] = []
    i, n = 0, len(raw_lines)
    while i < n:
        ln = raw_lines[i]
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        km = re.match(r"^([A-Za-z0-9_.\-\uac00-\ud7a3]+)\s*:\s*(.*)$", ln)
        if not km:
            return src, []
        key, val = km.group(1).strip(), km.group(2).strip()
        i += 1
        if not val:
            # Collect indented list or mapping continuation lines
            sub: list[str] = []
            while i < n and (raw_lines[i].startswith((" ", "\t")) or not raw_lines[i].strip()):
                s = raw_lines[i].strip()
                if s and not s.startswith("#"):
                    sub.append(s[2:].strip() if s.startswith("- ") else s)
                i += 1
            val = ", ".join(_clean_yaml_scalar(x) for x in sub)
        else:
            val = _format_yaml_value(val)
        items.append((key, val))
    if not items:
        return src, []
    return src[m.end() :], items


def _clean_yaml_scalar(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
        return v[1:-1]
    return v


def _format_yaml_value(val: str) -> str:
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return ""
        parts = [_clean_yaml_scalar(p) for p in inner.split(",")]
        return ", ".join(p for p in parts if p)
    return _clean_yaml_scalar(val)


# ---- Document statistics (M-md computeStats) ------------------------------------------

def compute_stats(text: str) -> dict[str, int]:
    """Return ``{lines, words, chars, minutes}`` matching M-md's calculation."""
    plain = re.sub(r"```[\s\S]*?```|~~~[\s\S]*?~~~", " ", text)
    words = len(re.findall(r"[\w][\w'’_-]*", plain, re.U))
    chars = len(re.sub(r"\s+", "", plain))
    lines = 1 if not text else len(text.split("\n"))
    minutes = max(1, round(words / 220)) if words else 0
    return {"lines": lines, "words": words, "chars": chars, "minutes": minutes}


# ---- Footnote extraction --------------------------------------------------------------

_FN_DEF_RE = re.compile(r"^\[\^([^\]\s]+)\]:\s*(.*)$")


def _extract_footnotes(lines: list[str]) -> tuple[list[str], dict[str, str]]:
    """Strip ``[^id]: text`` definitions (outside code fences) and return them separately."""
    out: list[str] = []
    defs: dict[str, str] = {}
    i, n = 0, len(lines)
    in_fence = ""
    while i < n:
        ln = lines[i]
        fm = re.match(r"^\s*(```+|~~~+)", ln)
        if fm:
            f = fm.group(1)
            if not in_fence:
                in_fence = f
            elif f[0] == in_fence[0] and len(f) >= len(in_fence) and not ln.strip()[len(f) :].strip():
                in_fence = ""
            out.append(ln)
            i += 1
            continue
        if not in_fence:
            m = _FN_DEF_RE.match(ln)
            if m:
                fid = m.group(1)
                body = [m.group(2).strip()]
                i += 1
                while i < n and (lines[i].startswith("  ") or lines[i].startswith("\t")):
                    body.append(lines[i].strip())
                    i += 1
                defs[fid] = " ".join(p for p in body if p)
                continue
        out.append(ln)
        i += 1
    return out, defs


# ---- Inline parser --------------------------------------------------------------------

def inline(
    text: str,
    base: Run,
    base_dir: str,
    out: list,
    depth: int = 0,
    pal: dict[str, str] | None = None,
    fn_defs: dict[str, str] | None = None,
    fn_order: list[str] | None = None,
) -> None:
    pal = pal or MD_THEMES["light"]
    pos = 0
    text = text.replace("\\\n", "\n")
    for m in _INLINE.finditer(text):
        if m.start() > pos:
            out.append(_style(base, text=_unescape(text[pos : m.start()])))
        pos = m.end()
        g = m.groupdict()
        raw = m.group(0)
        if raw.lower().startswith("<br"):
            out.append(_style(base, text="\n"))
        elif g["codetext"] is not None:
            out.append(
                _style(base, text=g["codetext"].strip(), mono=True, bg=pal["code_inline_bg"], color=pal["code_inline_fg"])
            )
        elif g["hcode"] is not None:
            out.append(
                _style(base, text=_unescape(g["hcode"]), mono=True, bg=pal["code_inline_bg"], color=pal["code_inline_fg"])
            )
        elif g["mathtext"] is not None:
            out.extend(format_math_runs(g["mathtext"], base, display=False))
        elif g["src"] is not None:
            src = _strip_angle(g["src"])
            _emit_image(src, g["alt"] or "", base, base_dir, pal, out)
        elif g["imgattrs"] is not None:
            attrs = _parse_attrs(g["imgattrs"])
            _emit_image(attrs.get("src", ""), attrs.get("alt", ""), base, base_dir, pal, out)
        elif g["href"] is not None:
            href = _strip_angle(g["href"])
            inline(
                g["ltext"],
                _style(base, color=pal["link"], underline=True, link=href),
                base_dir, out, depth + 1, pal, fn_defs, fn_order,
            )
            if _is_external(href):
                out.append(_style(base, text="↗", size=(base.size or 10.5) * 0.78, color=pal["fg_faint"], link=href))
        elif g["aattrs"] is not None:
            attrs = _parse_attrs(g["aattrs"])
            href = attrs.get("href", "")
            lbase = _style(base, color=pal["link"], underline=True, link=href or None)
            inline(g["atext"], lbase, base_dir, out, depth + 1, pal, fn_defs, fn_order)
            if href and _is_external(href):
                out.append(_style(base, text="↗", size=(base.size or 10.5) * 0.78, color=pal["fg_faint"], link=href))
        elif g["fn"] is not None:
            fid = g["fn"]
            if fn_defs is not None and fid in fn_defs and fn_order is not None:
                if fid not in fn_order:
                    fn_order.append(fid)
                num = fn_order.index(fid) + 1
                out.append(_style(base, text=f"[{num}]", sup=1, color=pal["link"], link=f"#fn-{num}"))
            else:
                out.append(_style(base, text=raw))
        elif g["auto"] is not None or g["url"] is not None:
            u = g["auto"] or g["url"]
            out.append(_style(base, text=u, color=pal["link"], underline=True, link=u))
            out.append(_style(base, text="↗", size=(base.size or 10.5) * 0.78, color=pal["fg_faint"], link=u))
        elif g["mailto"] is not None:
            addr = g["mailto"]
            out.append(_style(base, text=addr, color=pal["link"], underline=True, link=f"mailto:{addr}"))
        elif g["kbd"] is not None:
            out.append(_style(base, text=f" {_unescape(g['kbd'])} ", mono=True, bg=pal["kbd_bg"], color=pal["fg"]))
        elif g["hmark"] is not None or g["mark"] is not None:
            txt = g["hmark"] if g["hmark"] is not None else g["mark"]
            inline(txt, _style(base, bg=pal["mark_bg"]), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["sup"] is not None and depth < 4:
            inline(g["sup"], _style(base, sup=1), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["sub"] is not None and depth < 4:
            inline(g["sub"], _style(base, sup=-1), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["hb"] is not None and depth < 4:
            inline(g["hb"], _style(base, bold=True), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["hi"] is not None and depth < 4:
            inline(g["hi"], _style(base, italic=True), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["hu"] is not None and depth < 4:
            inline(g["hu"], _style(base, underline=True), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["hs"] is not None and depth < 4:
            inline(g["hs"], _style(base, strike=True), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["bitext"] is not None and depth < 4:
            inline(g["bitext"], _style(base, bold=True, italic=True), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["btext"] is not None and depth < 4:
            inline(g["btext"], _style(base, bold=True), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["stext"] is not None and depth < 4:
            inline(g["stext"], _style(base, strike=True, color=pal["fg_muted"]), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["itext"] is not None and depth < 4:
            inline(g["itext"], _style(base, italic=True), base_dir, out, depth + 1, pal, fn_defs, fn_order)
        elif g["emoji"] is not None:
            em = _EMOJI.get(g["emoji"].lower())
            out.append(_style(base, text=em if em is not None else raw))
        else:
            out.append(_style(base, text=raw))
    if pos < len(text):
        out.append(_style(base, text=_unescape(text[pos:])))


def _emit_image(src: str, alt: str, base: Run, base_dir: str, pal: dict[str, str], out: list) -> None:
    img = _load_image(src, base_dir)
    if img:
        img.alt = alt
        out.append(img)
    else:
        label = f"[{alt or 'image'}]"
        out.append(_style(base, text=label, color=pal["fg_faint"], italic=True))


def _table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _plain_runs_text(runs: list) -> str:
    return "".join(r.text for r in runs if isinstance(r, Run) and r.text != "↗").strip()


# ---- Public entry points --------------------------------------------------------------

def read(path: str, dark: bool = False) -> Doc:
    with open(path, "rb") as fh:
        raw = fh.read(MAX_BYTES + 1)
    big = len(raw) > MAX_BYTES
    from .. import preview

    res = preview.decode_text(raw[:MAX_BYTES])
    if res is None:
        raise ValueError("binary")
    text = res[0].replace("\r\n", "\n").replace("\r", "\n")
    return parse(text, os.path.dirname(path), C.truncated_note() if big else "", dark=dark)


def parse(text: str, base_dir: str = "", note: str = "", dark: bool = False) -> Doc:
    pal = _palette(dark)
    stats = compute_stats(text)
    body, fm_items = extract_front_matter(text)
    lines = body.split("\n")
    lines, fn_defs = _extract_footnotes(lines)
    fn_order: list[str] = []
    slugger = _Slugger()
    toc: list[TocItem] = []
    bar_seq = [0]

    blocks: list = []
    if fm_items:
        blocks.extend(_build_front_matter_blocks(fm_items, pal))

    blocks.extend(_parse_blocks(lines, base_dir, pal, slugger, toc, fn_defs, fn_order, bar_seq))

    if fn_order:
        blocks.append(Para(rule=True, before=12, after=6))
        blocks.append(Para(runs=[Run(text="각주", bold=True, size=9.5, color=pal["fg_muted"])], after=4))
        for idx, fid in enumerate(fn_order, 1):
            runs: list = [Run(text=f"{idx}. ", bold=True, size=9.0, color=pal["fg_muted"])]
            inline(fn_defs[fid], Run(size=9.0, color=pal["fg_muted"]), base_dir, runs, 0, pal, fn_defs, fn_order)
            blocks.append(Para(runs=runs, left=14, first=-14, after=3, line=1.35, anchor=f"fn-{idx}"))

    info = f"{stats['lines']:,}줄 · {stats['words']:,}단어"
    if stats["minutes"]:
        info += f" · ~{stats['minutes']}분"

    return Doc(
        blocks=blocks,
        base_size=10.5,
        note=note,
        bg=pal["bg"],
        fg=pal["fg"],
        rule_color=pal["border"],
        grid_color=pal["border"],
        accent_soft=pal["accent_soft"],
        toc=toc,
        info=info,
    )


def _build_front_matter_blocks(items: list[tuple[str, str]], pal: dict[str, str]) -> list:
    out: list = [
        Para(
            runs=[Run(text="▾ 문서 정보", bold=True, size=9.2, color=pal["fg_muted"])],
            bg=pal["bg_subtle"],
            left=8,
            before=0,
            after=2,
            pad_bg=True,
        )
    ]
    rows: list[list[Cell]] = []
    for k, v in items:
        kc = Cell(
            blocks=[Para(runs=[Run(text=k, bold=True, size=9.2, color=pal["fg_muted"])], after=1)],
            bg=pal["bg_subtle"],
            width=95.0,
            border=True,
        )
        vc = Cell(
            blocks=[Para(runs=[Run(text=v, size=9.2, color=pal["fg"])], after=1)],
            bg=pal["bg_subtle"],
            border=True,
        )
        rows.append([kc, vc])
    out.append(Table(rows=rows, col_widths=[95.0, None], border=True))
    out.append(Para(after=6))
    return out


def _parse_blocks(
    lines: list[str],
    base_dir: str,
    pal: dict[str, str],
    slugger: _Slugger,
    toc: list[TocItem],
    fn_defs: dict[str, str],
    fn_order: list[str],
    bar_seq: list[int],
    collect_toc: bool = True,
) -> list:
    blocks: list = []
    i, n = 0, len(lines)
    para_buf: list[str] = []
    base = Run(color=pal["fg"])

    def flush_para() -> None:
        if not para_buf:
            return
        runs: list = []
        inline("\n".join(para_buf), base, base_dir, runs, 0, pal, fn_defs, fn_order)
        # Center standalone image paragraphs (like M-md's `p:has(> img:only-child)`)
        non_ws = [r for r in runs if isinstance(r, Image) or (isinstance(r, Run) and r.text.strip())]
        align = "center" if len(non_ws) == 1 and isinstance(non_ws[0], Image) else "left"
        blocks.append(Para(runs=runs, align=align, after=8, line=1.45))
        para_buf.clear()

    while i < n:
        line = lines[i]
        s = line.strip()

        # Fenced code / Mermaid / Math block
        m = re.match(r"^(\s*)(```+|~~~+)\s*([^\n]*)$", line)
        if m:
            flush_para()
            fence = m.group(2)
            info_str = m.group(3).strip()
            lang_raw = re.split(r"[\s{]", info_str, maxsplit=1)[0] if info_str else ""
            lang_norm = normalize_lang(info_str)
            i += 1
            code: list[str] = []
            while i < n:
                cl = lines[i].strip()
                if cl.startswith(fence[0] * len(fence)) and not cl[len(fence) :].strip(fence[0]).strip():
                    break
                code.append(lines[i])
                i += 1
            i += 1
            if lang_raw.lower() in ("math", "latex", "tex"):
                expr = "\n".join(code).strip()
                if expr:
                    mruns = format_math_runs(expr, Run(size=10.5, color=pal["fg"]), display=True)
                    blocks.append(Para(runs=mruns, align="center", bg=pal["bg_subtle"], before=6, after=10, line=1.4, pad_bg=True))
                continue
            code_lines = code or [""]
            raw_code = "\n".join(code)
            header_lang = "mermaid (다이어그램)" if lang_norm == "mermaid" else (lang_raw.lower() or "text")
            code_hdr = CodeHeader(
                lang=header_lang,
                code=raw_code,
                bg=pal["bg_head"],
                fg=pal["fg_muted"],
                border=pal["border"],
                copied_fg=pal["tip"],
            )
            for k, cl in enumerate(code_lines):
                runs = highlight_code_line(cl, lang_norm or lang_raw, pal, size=9.5)
                blocks.append(
                    Para(
                        runs=runs,
                        bg=pal["code_bg"],
                        left=10,
                        before=4 if k == 0 else 0,
                        after=8 if k == len(code_lines) - 1 else 0,
                        line=1.35,
                        code_header=code_hdr if k == 0 else None,
                        pad_bg=True,
                    )
                )
            continue

        # Display math block $$ ... $$
        if s.startswith("$$"):
            flush_para()
            if len(s) > 4 and s.endswith("$$"):
                expr = s[2:-2].strip()
                i += 1
            else:
                math_lines: list[str] = []
                rest = s[2:].strip()
                if rest:
                    math_lines.append(rest)
                i += 1
                while i < n:
                    ml = lines[i].strip()
                    if ml.endswith("$$"):
                        tail = ml[:-2].strip()
                        if tail:
                            math_lines.append(tail)
                        i += 1
                        break
                    math_lines.append(lines[i])
                    i += 1
                expr = "\n".join(math_lines).strip()
            if expr:
                mruns = format_math_runs(expr, Run(size=10.5, color=pal["fg"]), display=True)
                blocks.append(Para(runs=mruns, align="center", bg=pal["bg_subtle"], before=6, after=10, line=1.4, pad_bg=True))
            continue

        # Blank line
        if not s:
            flush_para()
            i += 1
            continue

        # HTML comment <!-- ... -->
        if s.startswith("<!--"):
            flush_para()
            while i < n and "-->" not in lines[i]:
                i += 1
            i += 1
            continue

        # <details> ... </details>
        if re.match(r"^<details\b", s, re.I):
            flush_para()
            inner: list[str] = []
            summary_text = "세부 정보"
            i += 1
            while i < n and not re.match(r"^</details>", lines[i].strip(), re.I):
                sm = re.match(r"^\s*<summary>(.*?)</summary>\s*$", lines[i], re.I)
                if sm:
                    summary_text = _unescape(re.sub(r"<[^>]+>", "", sm.group(1)).strip()) or summary_text
                else:
                    inner.append(lines[i])
                i += 1
            if i < n:
                i += 1
            bar_seq[0] += 1
            gid = bar_seq[0]
            blocks.append(
                Para(
                    runs=[Run(text=f"▾ {summary_text}", bold=True, color=pal["fg"])],
                    left=12,
                    before=4,
                    after=4,
                    bg=pal["bg_subtle"],
                    bar=pal["border_strong"],
                    bar_group=gid,
                )
            )
            sub = _parse_blocks(inner, base_dir, pal, slugger, toc, fn_defs, fn_order, bar_seq, collect_toc=False)
            for b in sub:
                if isinstance(b, Para):
                    b.left += 12
                    b.bar = pal["border_strong"]
                    b.bar_group = gid
                    if not b.bg:
                        b.bg = pal["bg_subtle"]
                blocks.append(b)
            continue

        # ATX Heading (# .. ######)
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if m:
            flush_para()
            lvl = len(m.group(1))
            hcolor = pal["fg_muted"] if lvl == 6 else pal["fg"]
            runs: list = []
            inline(m.group(2), Run(bold=True, size=10.5 * HEADING_SIZE[lvl], color=hcolor), base_dir, runs, 0, pal, fn_defs, fn_order)
            plain_title = _plain_runs_text(runs)
            slug = slugger.slug(plain_title)
            if collect_toc and plain_title:
                toc.append(TocItem(level=lvl, slug=slug, text=plain_title))
            blocks.append(Para(runs=runs, before=12 if lvl <= 2 else 8, after=4 if lvl <= 2 else 5, anchor=slug))
            if lvl <= 2:
                blocks.append(Para(rule=True, after=6))
            i += 1
            continue

        # Setext heading (=== / ---)
        if para_buf and len(para_buf) == 1 and re.match(r"^(=+|-+)\s*$", s):
            lvl = 1 if s[0] == "=" else 2
            runs = []
            inline(para_buf.pop(), Run(bold=True, size=10.5 * HEADING_SIZE[lvl], color=pal["fg"]), base_dir, runs, 0, pal, fn_defs, fn_order)
            plain_title = _plain_runs_text(runs)
            slug = slugger.slug(plain_title)
            if collect_toc and plain_title:
                toc.append(TocItem(level=lvl, slug=slug, text=plain_title))
            blocks.append(Para(runs=runs, before=12, after=4, anchor=slug))
            blocks.append(Para(rule=True, after=6))
            i += 1
            continue

        # Horizontal rule
        if re.match(r"^(\*\s*){3,}$|^(-\s*){3,}$|^(_\s*){3,}$", s):
            flush_para()
            blocks.append(Para(rule=True, before=6, after=6))
            i += 1
            continue

        # GFM Table
        if "|" in line and i + 1 < n and re.match(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$", lines[i + 1]):
            flush_para()
            head = _table_row(line)
            aligns = [
                "center" if c.strip().startswith(":") and c.strip().endswith(":")
                else ("right" if c.strip().endswith(":") else "left")
                for c in _table_row(lines[i + 1])
            ]
            rows = [head]
            i += 2
            while i < n and "|" in lines[i] and lines[i].strip():
                rows.append(_table_row(lines[i]))
                i += 1
            ncol = len(head)
            trs: list[list[Cell]] = []
            for ri, r in enumerate(rows):
                tr: list[Cell] = []
                row_bg = pal["bg_subtle"] if ri == 0 else (pal["table_stripe"] if ri % 2 == 0 else pal["bg"])
                for ci in range(ncol):
                    runs = []
                    inline(
                        r[ci] if ci < len(r) else "",
                        Run(bold=(ri == 0), color=pal["fg"], size=9.8),
                        base_dir, runs, 0, pal, fn_defs, fn_order,
                    )
                    p = Para(runs=runs, align=aligns[ci] if ci < len(aligns) else "left", line=1.35)
                    tr.append(Cell(blocks=[p], bg=row_bg, border=True))
                trs.append(tr)
            blocks.append(Table(rows=trs, col_widths=[None] * ncol, border=True))
            blocks.append(Para(after=8))
            continue

        # Blockquote / GitHub Alert (> [!NOTE|TIP|IMPORTANT|WARNING|CAUTION])
        if s.startswith(">"):
            flush_para()
            q: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            bar_seq[0] += 1
            gid = bar_seq[0]
            am = re.match(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\s+(.*))?$", q[0].strip(), re.I) if q else None
            if am:
                kind = am.group(1).lower()
                icon, default_title = ALERT_META[kind]
                title = (am.group(2) or "").strip() or default_title
                accent = pal[kind]
                tint = pal[f"{kind}_bg"]
                blocks.append(
                    Para(
                        runs=[Run(text=f"{icon}  {title}", bold=True, size=10.2, color=accent)],
                        left=14,
                        before=2,
                        after=4,
                        bg=tint,
                        bar=accent,
                        bar_group=gid,
                    )
                )
                body_q = q[1:]
                sub = _parse_blocks(body_q, base_dir, pal, slugger, toc, fn_defs, fn_order, bar_seq, collect_toc=False)
                for b in sub:
                    if isinstance(b, Para):
                        b.left += 14
                        b.bar = accent
                        b.bar_group = gid
                        if not b.bg:
                            b.bg = tint
                    blocks.append(b)
            else:
                sub = _parse_blocks(q, base_dir, pal, slugger, toc, fn_defs, fn_order, bar_seq, collect_toc=False)
                for b in sub:
                    if isinstance(b, Para):
                        b.left += 14
                        b.bar = b.bar or pal["quote_bar"]
                        if b.bar_group is None:
                            b.bar_group = gid
                        if not b.bg:
                            b.bg = pal["quote_bg"]
                        for r in b.runs:
                            if isinstance(r, Run) and r.color in (None, pal["fg"]):
                                r.color = pal["fg_muted"]
                    blocks.append(b)
            continue

        # List item (unordered, ordered, GFM task list)
        m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", line)
        if m:
            flush_para()
            indent = len(m.group(1).replace("\t", "    "))
            marker, body_first = m.group(2), m.group(3)
            body_lines = [body_first]
            i += 1
            while (
                i < n
                and lines[i].strip()
                and not re.match(r"^\s*([-*+]|\d+[.)])\s+", lines[i])
                and (lines[i].startswith("  ") or lines[i].startswith("\t"))
            ):
                body_lines.append(lines[i].strip())
                i += 1
            label = "•" if marker in "-*+" else marker
            if marker in "-*+" and indent >= 2:
                label = "◦" if indent < 4 else "▪"
            task = re.match(r"^\[([ xX])\]\s+(.*)$", body_lines[0])
            checked = False
            if task:
                checked = task.group(1) in "xX"
                label = "☑" if checked else "☐"
                body_lines[0] = task.group(2)
            marker_color = pal["accent"] if (task and checked) else pal["fg_faint"]
            item_base = Run(color=pal["fg_muted"] if checked else pal["fg"])
            runs = [Run(text=label + "\xa0", color=marker_color, bold=bool(task))]
            inline(" ".join(body_lines), item_base, base_dir, runs, 0, pal, fn_defs, fn_order)
            lvl_left = 18 + indent * 7
            blocks.append(Para(runs=runs, left=lvl_left, first=-14, after=4, line=1.38))
            continue

        # Definition list: single term line followed by `: definition`
        if not para_buf and i + 1 < n and re.match(r"^:\s+\S", lines[i + 1]):
            dt_runs: list = []
            inline(s, Run(bold=True, color=pal["fg"]), base_dir, dt_runs, 0, pal, fn_defs, fn_order)
            blocks.append(Para(runs=dt_runs, before=4, after=2, line=1.35))
            i += 1
            while i < n and re.match(r"^:\s+", lines[i]):
                dd_runs: list = []
                inline(re.sub(r"^:\s+", "", lines[i]), base, base_dir, dd_runs, 0, pal, fn_defs, fn_order)
                blocks.append(Para(runs=dd_runs, left=16, after=4, line=1.4))
                i += 1
            continue

        # Regular paragraph line
        para_buf.append(line.rstrip())
        i += 1

    flush_para()
    return blocks

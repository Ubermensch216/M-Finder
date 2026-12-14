"""Search syntax: parser, compiler and sorter.

Syntax:
  space = AND, ``|`` = OR, ``!`` = NOT, ``< >`` = grouping, ``"..."`` = quoting
  ``*`` / ``?`` wildcards (match the whole name), ``\\`` in a term matches the full path
  modifiers   case: nocase: regex: noregex: wholeword: ww: path: nopath: wfn:
              startwith: endwith: prefix: suffix: diacritics: nodiacritics:
              ignorepunc: nopunc: ignorews: nows: wildcards: nowildcards:
  functions   file: folder: ext: noext: size: dm: dc: da: rc: len: pathlen:
              parent: infolder: subfolders: depth: parents: root: empty: attrib:
              child: childcount: childfilecount: childfoldercount:
              stem: pathpart: dupe: sizedupe: dmdupe: dcdupe: dadupe: attribdupe:
              namepartdupe: unique: runcount: daterun: frn: filelistfilename:
              content: utf8content: utf16content: utf16becontent: ansicontent:
  macros      audio: video: pic: doc: zip: exe: (+ custom filter macros)
"""

from __future__ import annotations

import bisect
import dataclasses
import math
import os
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Callable, Optional

from . import preview
from .fmt import split_ext, split_stem
from .index import FILE_ATTRIBUTE_DIRECTORY, Index

if TYPE_CHECKING:  # pragma: no cover
    from .runhistory import RunHistory

DIR = FILE_ATTRIBUTE_DIRECTORY


class QueryError(ValueError):
    pass


@dataclasses.dataclass(frozen=True)
class Flags:
    case: bool = False
    ww: bool = False
    path: bool = False
    regex: bool = False
    wfn: bool = False
    start: bool = False
    end: bool = False
    nodiacritics: bool = False
    nopunc: bool = False
    nows: bool = False
    no_wild: bool = False


MACROS = {
    "audio": "mp3;wav;flac;aac;ogg;wma;m4a;opus;aiff;mid;midi;ape",
    "video": "mp4;mkv;avi;mov;wmv;flv;webm;m4v;mpg;mpeg;3gp;ts",
    "pic": "jpg;jpeg;png;gif;bmp;tif;tiff;webp;ico;svg;heic;raw;psd",
    "picture": "jpg;jpeg;png;gif;bmp;tif;tiff;webp;ico;svg;heic;raw;psd",
    "doc": "doc;docx;xls;xlsx;ppt;pptx;pdf;txt;rtf;odt;ods;odp;md;csv;hwp;hwpx",
    "document": "doc;docx;xls;xlsx;ppt;pptx;pdf;txt;rtf;odt;ods;odp;md;csv;hwp;hwpx",
    "zip": "zip;rar;7z;tar;gz;bz2;xz;cab;iso;tgz;zst",
    "compressed": "zip;rar;7z;tar;gz;bz2;xz;cab;iso;tgz;zst",
    "exe": "exe;bat;cmd;com;msi;scr;ps1",
    "executable": "exe;bat;cmd;com;msi;scr;ps1",
}

# name -> (flag attribute, value) for modifiers usable bare (affect following terms)
MODIFIERS = {
    "case": ("case", True), "matchcase": ("case", True), "nocase": ("case", False),
    "regex": ("regex", True), "matchregex": ("regex", True), "noregex": ("regex", False),
    "wholeword": ("ww", True), "wholewords": ("ww", True), "matchwholewords": ("ww", True), "ww": ("ww", True),
    "nowholeword": ("ww", False), "nowholewords": ("ww", False), "noww": ("ww", False),
    "path": ("path", True), "matchpath": ("path", True),
    "nopath": ("path", False), "nomatchpath": ("path", False),
    "wfn": ("wfn", True), "wholefilename": ("wfn", True), "exact": ("wfn", True),
    "nowfn": ("wfn", False), "nowholefilename": ("wfn", False),
    "startwith": ("start", True), "startswith": ("start", True), "prefix": ("start", True), "matchprefix": ("start", True),
    "nostartwith": ("start", False), "nostartswith": ("start", False), "noprefix": ("start", False),
    "endwith": ("end", True), "endswith": ("end", True), "suffix": ("end", True), "matchsuffix": ("end", True),
    "noendwith": ("end", False), "noendswith": ("end", False), "nosuffix": ("end", False),
    "diacritics": ("nodiacritics", False), "matchdiacritics": ("nodiacritics", False),
    "nodiacritics": ("nodiacritics", True),
    "ignorepunc": ("nopunc", True), "ignorepunctuation": ("nopunc", True), "nopunc": ("nopunc", True),
    "noignorepunc": ("nopunc", False), "noignorepunctuation": ("nopunc", False),
    "ignorews": ("nows", True), "ignorewhitespace": ("nows", True), "nows": ("nows", True),
    "noignorews": ("nows", False), "noignorewhitespace": ("nows", False),
    "wildcards": ("no_wild", False), "nowildcards": ("no_wild", True),
}

_CONTENT_ENCODINGS = {
    "content": None,
    "utf8content": "utf-8",
    "utf16content": "utf-16-le",
    "utf16lecontent": "utf-16-le",
    " wcharcontent".strip(): "utf-16-le",
    "utf16becontent": "utf-16-be",
    "ansicontent": "mbcs",
}

_DUPE_KINDS = {
    "dupe": "name", "namedupe": "name", "dupename": "name",
    "namepartdupe": "stem", "stemdupe": "stem",
    "sizedupe": "size", "dupesize": "size",
    "dmdupe": "mtime", "datemodifieddupe": "mtime", "dupedm": "mtime",
    "dcdupe": "ctime", "datecreateddupe": "ctime", "dupedc": "ctime",
    "dadupe": "atime", "dateaccesseddupe": "atime", "dupeda": "atime",
    "attribdupe": "attrib", "attributedupe": "attrib", "dupeattrib": "attrib",
}

FUNCS = {
    "file", "files", "folder", "folders", "ext", "noext", "size",
    "dm", "datemodified", "dc", "datecreated", "da", "dateaccessed", "rc", "recentchange",
    "len", "pathlen", "fullpathlen",
    "parent", "infolder", "nosubfolders", "subfolders", "under",
    "depth", "parents", "root", "empty", "attrib", "attributes",
    "child", "childcount", "child-count", "childfilecount", "child-file-count",
    "childfoldercount", "child-folder-count",
    "stem", "basename", "pathpart", "path-part",
    "unique", "isunique", "distinct",
    "filelistfilename", "filelist-filename", "frn",
    "runcount", "run-count", "daterun", "dr",
} | set(MACROS) | set(_CONTENT_ENCODINGS) | set(_DUPE_KINDS)


# ---------------------------------------------------------------------------
# Lexer / parser -> AST
# ---------------------------------------------------------------------------

_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9_-]*:")
_FUNC_IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


def tokenize(text: str) -> list[tuple]:
    toks: list[tuple] = []
    i, n, depth = 0, len(text), 0
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c == "|":
            toks.append(("or",)); i += 1
        elif c == "!":
            toks.append(("not",)); i += 1
        elif c == "<":
            toks.append(("open",)); depth += 1; i += 1
        elif c == ">" and depth > 0:
            toks.append(("close",)); depth -= 1; i += 1
        else:
            buf: list[str] = []
            inq = False
            while i < n:
                c = text[i]
                if c == '"':
                    inq = not inq
                    i += 1
                    continue
                if not inq:
                    if c.isspace() or c == "|":
                        break
                    if c == ">" and depth > 0 and not _PREFIX.fullmatch("".join(buf)):
                        break
                buf.append(c)
                i += 1
            word = "".join(buf)
            if word:
                toks.append(("word", word))
    return toks


class _Parser:
    def __init__(
        self,
        toks: list[tuple],
        flags: Flags,
        custom_macros: Optional[dict[str, str]] = None,
        _seen_macros: frozenset[str] = frozenset(),
    ) -> None:
        self.toks = toks
        self.pos = 0
        self.flags = flags
        self.custom_macros = {k.lower(): v for k, v in (custom_macros or {}).items() if k and v}
        self._seen_macros = _seen_macros

    def peek(self) -> Optional[str]:
        return self.toks[self.pos][0] if self.pos < len(self.toks) else None

    def parse(self):
        node = self.or_expr()
        if self.pos < len(self.toks):
            raise QueryError("Unexpected '>'")
        return node

    def or_expr(self):
        parts = [self.and_expr()]
        while self.peek() == "or":
            self.pos += 1
            parts.append(self.and_expr())
        return parts[0] if len(parts) == 1 else ("or", parts)

    def and_expr(self):
        items = []
        while self.peek() not in (None, "or", "close"):
            items.append(self.unary())
        items = [x for x in items if x != ("true",)]
        if not items:
            return ("true",)
        return items[0] if len(items) == 1 else ("and", items)

    def unary(self):
        kind = self.peek()
        if kind == "not":
            self.pos += 1
            if self.peek() in (None, "or", "close"):
                return ("true",)
            return ("not", self.unary())
        if kind == "open":
            self.pos += 1
            node = self.or_expr()
            if self.peek() == "close":
                self.pos += 1
            return node
        word = self.toks[self.pos][1]
        self.pos += 1
        return self.word(word)

    def word(self, word: str):
        name, sep, value = word.partition(":")
        lname = name.lower()
        if sep and len(name) >= 2 and _FUNC_IDENT.fullmatch(name):
            if lname in MODIFIERS:
                attr, val = MODIFIERS[lname]
                if value == "":
                    self.flags = dataclasses.replace(self.flags, **{attr: val})
                    return ("true",)
                return ("text", value, dataclasses.replace(self.flags, **{attr: val}))
            if lname in self.custom_macros and lname not in self._seen_macros:
                sub_ast = _Parser(
                    tokenize(self.custom_macros[lname]),
                    self.flags,
                    self.custom_macros,
                    self._seen_macros | {lname},
                ).parse()
                if value:
                    return ("and", [sub_ast, ("text", value, self.flags)])
                return sub_ast
            if lname in FUNCS:
                return self.func(lname, value)
        return ("text", word, self.flags)

    def func(self, name: str, value: str):
        if name in ("file", "files", "folder", "folders"):
            node = ("isdir",) if name.startswith("folder") else ("isfile",)
            if value:
                return ("and", [node, ("text", value, self.flags)])
            return node
        if name in MACROS:
            node = ("ext", frozenset(MACROS[name].split(";")))
            if value:
                return ("and", [node, ("text", value, self.flags)])
            return node
        if name == "ext":
            exts = frozenset(e.strip().lstrip(".").lower() for e in value.split(";") if e.strip())
            return ("ext", exts)
        if name == "noext":
            return ("noext",)
        if name == "empty":
            return ("empty",)
        if name == "root":
            if value:
                return ("and", [("root",), ("text", value, self.flags)])
            return ("root",)
        if name in _DUPE_KINDS:
            dk = _DUPE_KINDS[name]
            base = ("dupe", dk)
            if not value:
                return base
            if dk == "size":
                return ("and", [base, _num_node("size", value, _size_atom)])
            if dk in ("mtime", "ctime", "atime"):
                return ("and", [base, _date_node(dk, value)])
            if dk == "attrib":
                return ("and", [base, ("attrib", _attrib_mask(value))])
            if dk == "stem":
                return ("and", [base, ("stem", value, self.flags)])
            return ("and", [base, ("text", value, self.flags)])
        if name in ("unique", "isunique", "distinct"):
            base = ("unique",)
            return ("and", [base, ("text", value, self.flags)]) if value else base
        if name == "child":
            return ("child", value, self.flags)
        if name in ("filelistfilename", "filelist-filename"):
            return ("filelist", value, self.flags)
        if not value:
            raise QueryError(f"'{name}:' needs a value")
        if name == "size":
            return _num_node("size", value, _size_atom)
        if name in _DATE_FUNCS:
            return _date_node(_DATE_FUNCS[name], value)
        if name in ("rc", "recentchange"):
            return _num_node("recentchange", value, _date_atom)
        if name in _CONTENT_ENCODINGS:
            return ("content", value, self.flags, _CONTENT_ENCODINGS[name])
        if name == "len":
            return _num_node("len", value, _int_atom)
        if name in ("pathlen", "fullpathlen"):
            return _num_node("pathlen", value, _int_atom)
        if name in ("depth", "parents"):
            return _num_node("depth", value, _int_atom)
        if name in ("childcount", "child-count"):
            return _num_node("childcount", value, _int_atom)
        if name in ("childfilecount", "child-file-count"):
            return _num_node("childfilecount", value, _int_atom)
        if name in ("childfoldercount", "child-folder-count"):
            return _num_node("childfoldercount", value, _int_atom)
        if name in ("parent", "infolder", "nosubfolders"):
            return ("parent", value.replace("/", "\\").rstrip("\\").lower())
        if name in ("subfolders", "under"):
            return ("subfolders", value.replace("/", "\\").rstrip("\\").lower())
        if name in ("stem", "basename"):
            return ("stem", value, self.flags)
        if name in ("pathpart", "path-part"):
            return ("pathpart", value, self.flags)
        if name in ("attrib", "attributes"):
            return ("attrib", _attrib_mask(value))
        if name == "frn":
            return ("frn", _parse_frns(value))
        if name in ("runcount", "run-count"):
            return _num_node("runcount", value, _int_atom)
        if name in ("daterun", "dr"):
            return _num_node("daterun", value, _date_atom)
        raise QueryError(f"Unknown function '{name}:'")


_DATE_FUNCS = {
    "dm": "mtime", "datemodified": "mtime", "dc": "ctime", "datecreated": "ctime",
    "da": "atime", "dateaccessed": "atime",
}


def _num_node(kind: str, value: str, atom: Callable):
    v = value.strip()
    if v.startswith("!="):
        return ("not", (kind, atom(v[2:])))
    return (kind, _numeric(v, atom))


def _date_node(field: str, value: str):
    v = value.strip()
    if v.startswith("!="):
        return ("not", ("date", field, atom := _date_atom(v[2:])))  # noqa: F841
    return ("date", field, _numeric(v, _date_atom))


def parse(text: str, flags: Flags = Flags(), custom_macros: Optional[dict[str, str]] = None):
    return _Parser(tokenize(text), flags, custom_macros).parse()


# ---------------------------------------------------------------------------
# Numeric / date helpers
# ---------------------------------------------------------------------------

_SIZE_UNITS = {
    "": 1, "b": 1, "k": 1 << 10, "kb": 1 << 10, "kib": 1 << 10, "m": 1 << 20, "mb": 1 << 20,
    "mib": 1 << 20, "g": 1 << 30, "gb": 1 << 30, "gib": 1 << 30, "t": 1 << 40, "tb": 1 << 40,
}
_SIZE_CONST = {
    "empty": (0, 0), "tiny": (1, 10 << 10), "small": ((10 << 10) + 1, 100 << 10),
    "medium": ((100 << 10) + 1, 1 << 20), "large": ((1 << 20) + 1, 16 << 20),
    "huge": ((16 << 20) + 1, 128 << 20), "gigantic": ((128 << 20) + 1, math.inf),
    "unknown": (-1, -1),
}


def _int_atom(s: str):
    try:
        v = int(s.strip())
    except ValueError:
        raise QueryError(f"Invalid number '{s}'") from None
    return v, v


def _parse_frns(s: str) -> frozenset[int]:
    out = set()
    for part in s.split(";"):
        p = part.strip()
        if not p:
            continue
        try:
            out.add(int(p, 16) if p.lower().startswith("0x") else int(p))
        except ValueError:
            raise QueryError(f"Invalid FRN '{p}'") from None
    if not out:
        raise QueryError("'frn:' needs a value")
    return frozenset(out)


def _size_atom(s: str):
    s = s.strip().lower()
    if s in _SIZE_CONST:
        return _SIZE_CONST[s]
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([a-z]*)", s)
    if not m or m.group(2) not in _SIZE_UNITS:
        raise QueryError(f"Invalid size '{s}'")
    v = int(float(m.group(1)) * _SIZE_UNITS[m.group(2)])
    return v, v


_DATE_RE = re.compile(
    r"(\d{4})(?:[-/](\d{1,2})(?:[-/](\d{1,2})(?:[ T](\d{1,2})(?::(\d{2})(?::(\d{2}))?)?)?)?)?"
)
_LAST_RE = re.compile(r"(?:last|past)(\d*)(second|minute|hour|day|week|month|year)s?")
_UNIT_SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800, "month": 2592000, "year": 31536000}


def _add_months(d: datetime, months: int) -> datetime:
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    return d.replace(year=y, month=m + 1)


def _date_atom(s: str, now: Optional[datetime] = None):
    """Return the [start, end) interval (as epoch seconds) a date expression denotes."""
    s = s.strip().lower()
    now = now or datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def span(a: datetime, b: datetime):
        return a.timestamp(), math.nextafter(b.timestamp(), -math.inf)

    if s == "today":
        return span(today, today + timedelta(days=1))
    if s == "yesterday":
        return span(today - timedelta(days=1), today)
    week = today - timedelta(days=today.weekday())
    if s == "thisweek":
        return span(week, week + timedelta(days=7))
    if s == "lastweek":
        return span(week - timedelta(days=7), week)
    month = today.replace(day=1)
    if s == "thismonth":
        return span(month, _add_months(month, 1))
    if s == "lastmonth":
        return span(_add_months(month, -1), month)
    year = today.replace(month=1, day=1)
    if s == "thisyear":
        return span(year, year.replace(year=year.year + 1))
    if s == "lastyear":
        return span(year.replace(year=year.year - 1), year)
    m = _LAST_RE.fullmatch(s)
    if m:
        n_units = int(m.group(1)) if m.group(1) else 1
        return now.timestamp() - n_units * _UNIT_SECONDS[m.group(2)], now.timestamp()
    m = _DATE_RE.fullmatch(s)
    if m:
        parts = [int(g) if g else None for g in m.groups()]
        y, mo, d, hh, mi, ss = parts
        try:
            if mo is None:
                a = datetime(y, 1, 1); b = datetime(y + 1, 1, 1)
            elif d is None:
                a = datetime(y, mo, 1); b = _add_months(a, 1)
            elif hh is None:
                a = datetime(y, mo, d); b = a + timedelta(days=1)
            elif mi is None:
                a = datetime(y, mo, d, hh); b = a + timedelta(hours=1)
            elif ss is None:
                a = datetime(y, mo, d, hh, mi); b = a + timedelta(minutes=1)
            else:
                a = datetime(y, mo, d, hh, mi, ss); b = a + timedelta(seconds=1)
        except ValueError:
            raise QueryError(f"Invalid date '{s}'") from None
        return span(a, b)
    raise QueryError(f"Invalid date '{s}'")


def _numeric(value: str, atom: Callable) -> tuple[float, float]:
    """Parse a comparison/range expression into an inclusive (lo, hi) interval."""
    v = value.strip()
    if ".." in v:
        a, _, b = v.partition("..")
        lo = atom(a)[0] if a.strip() else -math.inf
        hi = atom(b)[1] if b.strip() else math.inf
        return lo, hi
    # Support date/number hyphen range when both sides parse cleanly without breaking ISO dates like 2024-05
    for op in (">=", "<=", ">", "<", "="):
        if v.startswith(op):
            lo, hi = atom(v[len(op):])
            if op == ">=": return lo, math.inf
            if op == "<=": return -math.inf, hi
            if op == ">": return math.nextafter(hi, math.inf), math.inf
            if op == "<": return -math.inf, math.nextafter(lo, -math.inf)
            return lo, hi
    return atom(v)


_ATTR_BITS = {"R": 0x1, "H": 0x2, "S": 0x4, "D": 0x10, "A": 0x20, "T": 0x100, "L": 0x400, "C": 0x800, "O": 0x1000, "I": 0x2000, "E": 0x4000}


def _attrib_mask(letters: str) -> int:
    mask = 0
    for ch in letters.upper():
        if ch not in _ATTR_BITS:
            raise QueryError(f"Unknown attribute '{ch}'")
        mask |= _ATTR_BITS[ch]
    return mask


# ---------------------------------------------------------------------------
# Compiler: AST -> predicate(i)
# ---------------------------------------------------------------------------


class Cancelled(Exception):
    pass


_PUNC_RE = re.compile(r"[^\w\s]|_", re.UNICODE)


def _fold_string(s: str, flags: Flags) -> str:
    if not flags.case:
        s = s.lower()
    if flags.nodiacritics and not s.isascii():
        s = "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")
    if flags.nopunc:
        s = _PUNC_RE.sub("", s)
    if flags.nows:
        s = "".join(s.split())
    return s


class _Ctx:
    def __init__(
        self,
        index: Index,
        cancel: Optional[threading.Event] = None,
        content_max: int = 64 << 20,
        run_history: Optional["RunHistory"] = None,
    ) -> None:
        self.index = index
        self.cancel = cancel
        self.content_max = content_max
        self.run_history = run_history
        self._dirs: dict[int, str] = {}
        self._low_dirs: dict[int, str] = {}
        self._dups: dict[str, set] = {}

    def dir_path(self, d: int) -> str:
        p = self._dirs.get(d)
        if p is None:
            idx = self.index
            par = idx.parent[d]
            p = idx.names[d] if par < 0 else self.dir_path(par) + "\\" + idx.names[d]
            self._dirs[d] = p
        return p

    def low_dir_path(self, d: int) -> str:
        p = self._low_dirs.get(d)
        if p is None:
            p = self.dir_path(d).lower()
            self._low_dirs[d] = p
        return p

    def full(self, i: int) -> str:
        idx = self.index
        par = idx.parent[i]
        if par < 0:
            n = idx.names[i]
            return n + "\\" if len(n) == 2 and n[1] == ":" else n
        return self.dir_path(par) + "\\" + idx.names[i]

    def run_info(self, i: int) -> tuple[int, float]:
        if self.run_history is None or not self.run_history.nonempty():
            return 0, 0.0
        return self.run_history.get(self.full(i))

    def dup_set(self, kind: str) -> set:
        s = self._dups.get(kind)
        if s is not None:
            return s
        idx = self.index
        n = len(idx)
        alive, parent, attrs = idx.alive, idx.parent, idx.attrs
        seen: set = set()
        dups: set = set()
        if kind == "name":
            lower = idx.lower
            for i in range(n):
                if alive[i] and parent[i] >= 0:
                    k = lower[i]
                    if k in seen:
                        dups.add(k)
                    else:
                        seen.add(k)
        elif kind == "stem":
            lower = idx.lower
            for i in range(n):
                if alive[i] and parent[i] >= 0:
                    k = lower[i] if attrs[i] & DIR else split_stem(lower[i])
                    if k in seen:
                        dups.add(k)
                    else:
                        seen.add(k)
        elif kind == "attrib":
            for i in range(n):
                if alive[i] and parent[i] >= 0:
                    k = attrs[i]
                    if k in seen:
                        dups.add(k)
                    else:
                        seen.add(k)
        elif kind == "size":
            files = [i for i in range(n) if alive[i] and parent[i] >= 0 and not (attrs[i] & DIR)]
            if not idx.ensure_meta(files, self.cancel):
                raise Cancelled()
            size = idx.size
            for i in files:
                k = size[i]
                if k >= 0:
                    if k in seen:
                        dups.add(k)
                    else:
                        seen.add(k)
        elif kind in ("mtime", "ctime", "atime"):
            live = [i for i in range(n) if alive[i] and parent[i] >= 0]
            if not idx.ensure_meta(live, self.cancel):
                raise Cancelled()
            arr = getattr(idx, kind)
            for i in live:
                v = int(arr[i])
                if v > 0:
                    if v in seen:
                        dups.add(v)
                    else:
                        seen.add(v)
        self._dups[kind] = dups
        return dups


def _wild_to_regex(term: str) -> str:
    out = []
    for ch in term:
        out.append(".*" if ch == "*" else "." if ch == "?" else re.escape(ch))
    return "".join(out)


def _compile_string_matcher(term: str, flags: Flags) -> Callable[[str], bool]:
    """Compile a string predicate (used by stem:, pathpart:, child:, filelistfilename:)."""
    is_wild = not flags.regex and not flags.no_wild and ("*" in term or "?" in term)
    reflags = 0 if flags.case else re.IGNORECASE
    need_fold = flags.nodiacritics or flags.nopunc or flags.nows
    try:
        if flags.regex:
            rx = re.compile(term, reflags)
            if need_fold:
                return lambda s: rx.search(_fold_string(s, flags)) is not None
            return lambda s: rx.search(s) is not None
        if is_wild:
            rx = re.compile(_wild_to_regex(_fold_string(term, flags) if need_fold else term), reflags | re.DOTALL)
            if need_fold:
                return lambda s: rx.fullmatch(_fold_string(s, flags)) is not None
            return lambda s: rx.fullmatch(s) is not None
    except re.error as e:
        raise QueryError(f"Invalid regular expression: {e}") from None

    t = _fold_string(term, flags)
    if flags.wfn:
        return lambda s: _fold_string(s, flags) == t
    if flags.ww:
        rx = re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)", reflags)
        return lambda s: rx.search(_fold_string(s, flags) if need_fold else s) is not None
    if flags.start:
        return lambda s: _fold_string(s, flags).startswith(t)
    if flags.end:
        return lambda s: _fold_string(s, flags).endswith(t)
    return lambda s: t in _fold_string(s, flags)


def _compile_text(term: str, flags: Flags, ctx: _Ctx) -> Callable[[int], bool]:
    idx = ctx.index
    is_wild = not flags.regex and not flags.no_wild and ("*" in term or "?" in term)
    has_sep = not flags.regex and ("\\" in term or "/" in term)
    use_path = flags.path or has_sep
    if use_path and not flags.regex:
        term = term.replace("/", "\\")
    need_fold = flags.nodiacritics or flags.nopunc or flags.nows
    if need_fold:
        raw_get = ctx.full if use_path else idx.names.__getitem__
        m = _compile_string_matcher(term, flags)
        return lambda i: m(raw_get(i))

    reflags = 0 if flags.case else re.IGNORECASE
    if use_path:
        get = ctx.full if flags.case else (lambda i: ctx.full(i).lower())
    else:
        get = idx.names.__getitem__ if flags.case else idx.lower.__getitem__

    try:
        if flags.regex:
            rx = re.compile(term, reflags)
            tgt = ctx.full if use_path else idx.names.__getitem__
            return lambda i: rx.search(tgt(i)) is not None
        if is_wild:
            rx = re.compile(_wild_to_regex(term), reflags | re.DOTALL)
            tgt = ctx.full if use_path else idx.names.__getitem__
            return lambda i: rx.fullmatch(tgt(i)) is not None
    except re.error as e:
        raise QueryError(f"Invalid regular expression: {e}") from None

    t = term if flags.case else term.lower()
    if flags.wfn:
        return lambda i: get(i) == t
    if flags.ww:
        rx = re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)", reflags)
        tgt = ctx.full if use_path else idx.names.__getitem__
        return lambda i: rx.search(tgt(i)) is not None
    if flags.start:
        return lambda i: get(i).startswith(t)
    if flags.end:
        return lambda i: get(i).endswith(t)
    return lambda i: t in get(i)


def _compile_content(term: str, flags: Flags, ctx: _Ctx, encoding: Optional[str] = None) -> Callable[[int], bool]:
    """Match file contents (auto UTF-8/UTF-16LE/ANSI, or an explicit encoding)."""
    idx = ctx.index
    attrs = idx.attrs
    rx = None
    if flags.regex:
        try:
            rx = re.compile(term, 0 if flags.case else re.IGNORECASE)
        except re.error as e:
            raise QueryError(f"Invalid regular expression: {e}") from None
    needle = term if flags.case else term.lower()
    if encoding:
        pats = set()
        try:
            pats.add(needle.encode(encoding))
        except (LookupError, UnicodeEncodeError):
            pass
    else:
        pats = {needle.encode("utf-8"), needle.encode("utf-16-le")}
        try:
            pats.add(needle.encode("mbcs"))
        except (LookupError, UnicodeEncodeError):
            pass
    if not pats:
        return lambda i: False
    keep = max(len(p) for p in pats) - 1
    case = flags.case
    structured = preview.STRUCTURED_EXTS

    def match_text(text: str) -> bool:
        if rx is not None:
            return rx.search(text) is not None
        return needle in (text if case else text.lower())

    def f(i: int) -> bool:
        if attrs[i] & DIR:
            return False
        if ctx.cancel is not None and ctx.cancel.is_set():
            raise Cancelled()
        try:
            if encoding is None and os.path.splitext(idx.names[i])[1].lower() in structured:
                # HWP / HWPX / Office / OpenDocument keep their text compressed: search the extracted text
                path = ctx.full(i)
                if os.path.getsize(path) <= ctx.content_max:
                    pv = preview.load(path)
                    if not pv.error and match_text(pv.text):
                        return True
                    if not pv.error:
                        return False
            with open(ctx.full(i), "rb") as fh:
                if os.fstat(fh.fileno()).st_size > ctx.content_max:
                    return False
                if encoding is not None:
                    raw = fh.read()
                    decoded = raw.decode(encoding, "ignore")
                    return match_text(decoded)
                if rx is not None:
                    raw = fh.read()
                    return rx.search(raw.decode("utf-8", "ignore")) is not None or rx.search(
                        raw.decode("utf-16-le", "ignore")
                    ) is not None
                tail = b""
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        return False
                    data = tail + (chunk if case else chunk.lower())
                    if any(p in data for p in pats):
                        return True
                    tail = data[-keep:] if keep else b""
        except OSError:
            return False

    return f


def _compile(node, ctx: _Ctx) -> Callable[[int], bool]:
    idx = ctx.index
    kind = node[0]
    if kind == "true":
        return lambda i: True
    if kind == "and":
        fs = [_compile(n, ctx) for n in node[1]]
        if len(fs) == 2:
            a, b = fs
            return lambda i: a(i) and b(i)
        return lambda i: all(f(i) for f in fs)
    if kind == "or":
        fs = [_compile(n, ctx) for n in node[1]]
        return lambda i: any(f(i) for f in fs)
    if kind == "not":
        f = _compile(node[1], ctx)
        return lambda i: not f(i)
    if kind == "text":
        return _compile_text(node[1], node[2], ctx)
    attrs = idx.attrs
    names = idx.names
    parent = idx.parent
    if kind == "isdir":
        return lambda i: bool(attrs[i] & DIR)
    if kind == "isfile":
        return lambda i: not attrs[i] & DIR
    if kind == "ext":
        exts = node[1]
        return lambda i: not attrs[i] & DIR and split_ext(names[i]) in exts
    if kind == "noext":
        return lambda i: not attrs[i] & DIR and split_ext(names[i]) == ""
    if kind == "empty":
        has = idx.child_flags()
        return lambda i: bool(attrs[i] & DIR) and not has[i]
    if kind == "root":
        return lambda i: parent[i] >= 0 and parent[parent[i]] < 0
    if kind == "child":
        pat, fl = node[1], node[2]
        if not pat:
            has = idx.child_flags()
            return lambda i: bool(attrs[i] & DIR) and bool(has[i])
        kids_map = idx.children_map()
        if not fl.case and not fl.regex and not fl.ww and not fl.wfn and not fl.start and not fl.end and not fl.nodiacritics and not fl.nopunc and not fl.nows and not any(c in pat for c in "*?"):
            low_pat = pat.lower()
            if fl.wfn:
                return lambda i: bool(attrs[i] & DIR) and low_pat in kids_map.get(i, {})
            return lambda i: bool(attrs[i] & DIR) and any(low_pat in cn for cn in kids_map.get(i, {}))
        m = _compile_string_matcher(pat, fl)
        return lambda i: bool(attrs[i] & DIR) and any(m(names[cid]) for cid in kids_map.get(i, {}).values())
    if kind in ("childcount", "childfilecount", "childfoldercount"):
        lo, hi = node[1]
        fc, dc = idx.child_counts()
        if kind == "childcount":
            return lambda i: bool(attrs[i] & DIR) and lo <= (fc[i] + dc[i]) <= hi
        if kind == "childfilecount":
            return lambda i: bool(attrs[i] & DIR) and lo <= fc[i] <= hi
        return lambda i: bool(attrs[i] & DIR) and lo <= dc[i] <= hi
    if kind == "dupe":
        dk = node[1]
        dups = ctx.dup_set(dk)
        if not dups:
            return lambda i: False
        if dk == "name":
            lower = idx.lower
            return lambda i: lower[i] in dups
        if dk == "stem":
            lower = idx.lower
            return lambda i: (lower[i] if attrs[i] & DIR else split_stem(lower[i])) in dups
        if dk == "attrib":
            return lambda i: attrs[i] in dups
        if dk == "size":
            size = idx.size
            return lambda i: not (attrs[i] & DIR) and size[i] in dups
        arr = getattr(idx, dk)
        return lambda i: int(arr[i]) in dups
    if kind == "unique":
        dups = ctx.dup_set("name")
        lower = idx.lower
        return lambda i: lower[i] not in dups
    if kind == "size":
        lo, hi = node[1]
        size, mtime = idx.size, idx.mtime

        def f_size(i: int) -> bool:
            if not attrs[i] & DIR and mtime[i] == 0.0:
                idx.meta(i)
            s = size[i]
            if s < 0:  # unknown (folder before sizes were computed, or failed lookup)
                return lo == -1 and hi == -1
            return lo <= s <= hi

        return f_size
    if kind == "date":
        lo, hi = node[2]
        arr = getattr(idx, node[1])
        mtime = idx.mtime

        def f_date(i: int) -> bool:
            if mtime[i] == 0.0:
                idx.meta(i)
            return lo <= arr[i] <= hi

        return f_date
    if kind == "recentchange":
        lo, hi = node[1]
        mtime, ctime = idx.mtime, idx.ctime

        def f_rc(i: int) -> bool:
            if mtime[i] == 0.0:
                idx.meta(i)
            return lo <= max(mtime[i], ctime[i]) <= hi

        return f_rc
    if kind == "content":
        enc = node[3] if len(node) > 3 else None
        return _compile_content(node[1], node[2], ctx, enc)
    if kind == "len":
        lo, hi = node[1]
        return lambda i: lo <= len(names[i]) <= hi
    if kind == "pathlen":
        lo, hi = node[1]
        return lambda i: lo <= len(ctx.full(i)) <= hi
    if kind == "depth":
        lo, hi = node[1]

        def f_depth(i: int) -> bool:
            d = 0
            while parent[i] >= 0:
                i = parent[i]
                d += 1
            return lo <= d <= hi

        return f_depth
    if kind == "parent":
        want = node[1]
        return lambda i: parent[i] >= 0 and ctx.low_dir_path(parent[i]) == want
    if kind == "subfolders":
        want = node[1]
        prefix = want + "\\"

        def f_sub(i: int) -> bool:
            p = parent[i]
            if p < 0:
                return False
            dp = ctx.low_dir_path(p)
            return dp == want or dp.startswith(prefix)

        return f_sub
    if kind == "stem":
        m = _compile_string_matcher(node[1], node[2])
        return lambda i: m(names[i] if attrs[i] & DIR else split_stem(names[i]))
    if kind == "pathpart":
        m = _compile_string_matcher(node[1], node[2])
        return lambda i: parent[i] >= 0 and m(ctx.dir_path(parent[i]))
    if kind == "filelist":
        pat, fl = node[1], node[2]
        vol_arr = idx.vol
        roots = idx.roots
        if not pat:
            fl_vols = {v for v, r in enumerate(roots) if r.get("kind") == "filelist"}
            return lambda i: vol_arr[i] in fl_vols
        m = _compile_string_matcher(pat, fl)
        fl_vols = {
            v for v, r in enumerate(roots)
            if r.get("kind") == "filelist"
            and (m(os.path.basename(r.get("source", ""))) or m(r.get("source", "")) or m(r.get("path", "")))
        }
        return lambda i: vol_arr[i] in fl_vols
    if kind == "frn":
        want_frns = node[1]
        frn = idx.frn
        return lambda i: frn[i] != 0 and (frn[i] in want_frns or (frn[i] & 0x0000FFFFFFFFFFFF) in want_frns)
    if kind == "runcount":
        lo, hi = node[1]
        return lambda i: lo <= ctx.run_info(i)[0] <= hi
    if kind == "daterun":
        lo, hi = node[1]

        def f_dr(i: int) -> bool:
            ts = ctx.run_info(i)[1]
            return ts > 0 and lo <= ts <= hi

        return f_dr
    if kind == "attrib":
        mask = node[1]
        return lambda i: attrs[i] & mask == mask
    raise QueryError(f"Internal error: unknown node {kind}")


def _plain_substring(node) -> Optional[str]:
    """Lower-cased term when node is a plain, case-insensitive name substring match."""
    if node[0] != "text":
        return None
    term, f = node[1], node[2]
    if (
        f.case or f.ww or f.path or f.regex or f.wfn or f.start or f.end
        or f.nodiacritics or f.nopunc or f.nows
    ) or not term:
        return None
    if any(c in term for c in ("\\/" if f.no_wild else "*?\\/")):
        return None
    return term.lower()


_COST = {"size": 1, "date": 1, "recentchange": 1, "dupe": 1, "unique": 1, "runcount": 1, "daterun": 1, "content": 2}
_META_KINDS = frozenset({"size", "date", "recentchange", "empty", "child", "childcount", "childfilecount", "childfoldercount", "dupe", "content"})


def query_needs_meta(text: str, flags: Flags = Flags(), custom_macros: Optional[dict[str, str]] = None) -> bool:
    if not text.strip():
        return False
    try:
        node = parse(text, flags, custom_macros)
    except QueryError:
        return False
    stack = [node]
    while stack:
        cur = stack.pop()
        k = cur[0]
        if k in _META_KINDS:
            return True
        if k in ("and", "or"):
            stack.extend(cur[1])
        elif k == "not":
            stack.append(cur[1])
    return False


def highlight_terms(text: str, flags: Flags = Flags()) -> list[str]:
    """Extract literal name/path substrings from a query for UI result highlighting."""
    if not text.strip():
        return []
    try:
        node = parse(text, flags)
    except QueryError:
        return []
    terms: list[str] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        k = cur[0]
        if k == "and":
            stack.extend(reversed(cur[1]))
        elif k == "or":
            stack.extend(reversed(cur[1]))
        elif k in ("text", "stem"):
            t, fl = cur[1], cur[2]
            if t and not fl.regex and (fl.no_wild or not any(c in t for c in "*?")):
                clean = t.replace("/", "\\").rsplit("\\", 1)[-1]
                if clean and clean.lower() not in {x.lower() for x in terms}:
                    terms.append(clean)
    return terms


def _flatten_and(*asts) -> list:
    items = []
    for a in asts:
        items.extend(a[1] if a[0] == "and" else [a])
    return [x for x in items if x != ("true",)] or [("true",)]


def search(
    index: Index,
    text: str,
    flags: Flags = Flags(),
    cancel: Optional[threading.Event] = None,
    filter_text: str = "",
    filter_flags: Optional[Flags] = None,
    content_max: int = 64 << 20,
    run_history: Optional["RunHistory"] = None,
    custom_macros: Optional[dict[str, str]] = None,
) -> Optional[list[int]]:
    """Return matching entry ids in index order, or None if cancelled.

    ``filter_text`` is an extra query (a "filter" such as ``pic:``) ANDed with ``text``.
    """
    ast = parse(text, flags, custom_macros)
    if filter_text.strip():
        ast = ("and", _flatten_and(parse(filter_text, filter_flags or Flags(), custom_macros), ast))
    with index.lock:
        n = len(index)
        alive, parent, lower = index.alive, index.parent, index.lower
        clean_sorted = index.sorted_by_name and index._sorted_rev == index.rev
        num_roots = index.num_roots if clean_sorted else 0
        if ast == ("true",) and clean_sorted:
            return list(index.name_order())
        ctx = _Ctx(index, cancel, content_max, run_history)
        items = ast[1] if ast[0] == "and" else [ast]
        sub, rest = None, items
        for k, node in enumerate(items):
            s = _plain_substring(node)
            if s is not None:
                sub, rest = s, items[:k] + items[k + 1 :]
                break
        rest = sorted(rest, key=lambda nd: _COST.get(nd[0], 0))  # cheap predicates first, file reads last

    try:
        fn = _compile(("and", rest) if len(rest) > 1 else (rest[0] if rest else ("true",)), ctx)
    except Cancelled:
        return None
    trivial = all(nd == ("true",) for nd in rest)

    CH = 16384 if clean_sorted else 8192
    start_idx = num_roots if clean_sorted else 0
    out: list[int] = []
    yield_gil = cancel is not None and n > 100000
    chunk_n = 0
    try:
        for start in range(start_idx, n, CH):
            if cancel is not None and cancel.is_set():
                return None
            if yield_gil:
                chunk_n += 1
                if (chunk_n & 3) == 0:
                    time.sleep(0)
                    if cancel.is_set():
                        return None
            end = min(n, start + CH)
            if clean_sorted:
                if sub is not None:
                    cand = [i for i in range(start, end) if sub in lower[i]]
                    out.extend(cand if trivial else [i for i in cand if fn(i)])
                elif trivial:
                    out.extend(range(start, end))
                else:
                    out.extend(i for i in range(start, end) if fn(i))
            else:
                if sub is not None:
                    cand = [i for i in range(start, end) if sub in lower[i] and alive[i] and parent[i] >= 0]
                else:
                    cand = [i for i in range(start, end) if alive[i] and parent[i] >= 0]
                out.extend(cand if trivial else [i for i in cand if fn(i)])
    except Cancelled:
        return None
    return out


# ---------------------------------------------------------------------------
# Sorting
# ---------------------------------------------------------------------------

SORT_KEYS = ("name", "path", "size", "mtime", "ctime", "atime", "ext", "attrib", "run_count", "path_len")


def sort_needs_meta(key: str) -> bool:
    return key in ("size", "mtime", "ctime", "atime")


def plain_substring_query(text: str, flags: Flags = Flags()) -> Optional[str]:
    """If ``text`` is a single plain substring query on file names, return the needle else None."""
    if not text.strip() or ":" in text:
        return None
    if flags.ww or flags.path or flags.regex or flags.wfn or flags.start or flags.end or flags.nodiacritics or flags.nopunc or flags.nows:
        return None
    try:
        ast = parse(text, flags)
    except QueryError:
        return None
    if ast[0] != "text":
        return None
    term, fl = ast[1], ast[2]
    if fl != flags:
        return None
    if not fl.no_wild and ("*" in term or "?" in term):
        return None
    if "\\" in term or "/" in term:
        return None
    return term if fl.case else term.lower()


def _drop_positions(ids: list[int], start: int, end: int, drop: list[int]) -> list[int]:
    if not drop:
        return ids[start:end]
    drop.sort()
    out: list[int] = []
    lo = start
    for p in drop:
        if p > lo:
            out.extend(ids[lo:p])
        lo = p + 1
    if lo < end:
        out.extend(ids[lo:end])
    return out


def _merge_sorted_name(base: list[int], extra: list[int], lower: list[str]) -> list[int]:
    """Merge a small sorted ``extra`` list into a large sorted ``base`` list by ``lower[i]``."""
    if not extra:
        return base
    if not base:
        return extra
    out: list[int] = []
    lo = 0
    nb = len(base)
    for item in extra:
        pos = bisect.bisect_left(base, lower[item], lo, nb, key=lower.__getitem__)
        if pos > lo:
            out.extend(base[lo:pos])
        out.append(item)
        lo = pos
    if lo < nb:
        out.extend(base[lo:])
    return out


def sort_results(
    index: Index,
    ids: list[int],
    key: str,
    ascending: bool = True,
    cancel: Optional[threading.Event] = None,
    run_history: Optional["RunHistory"] = None,
    in_index_order: bool = False,
) -> Optional[list[int]]:
    reverse = not ascending
    lower, attrs, parent = index.lower, index.attrs, index.parent
    if key == "name":
        if index.sorted_by_name and index._sorted_rev == index.rev:
            if len(ids) == len(index) - index.num_roots:
                if ascending:
                    return list(ids)
                nd = index.num_dirs
                return ids[:nd][::-1] + ids[nd:][::-1]
        if in_index_order and index.sorted_by_name and len(index._sorted_dirty) < 4096:
            sorted_len = index._sorted_len
            dir_end = index.num_roots + index.num_dirs
            dirty = index._sorted_dirty
            tail_start = bisect.bisect_left(ids, sorted_len)
            split = bisect.bisect_left(ids, dir_end, 0, tail_start)
            extra = ids[tail_start:] if tail_start < len(ids) else []
            if dirty:
                dirty_pos_d = []
                dirty_pos_f = []
                for d in dirty:
                    if d < sorted_len:
                        p = bisect.bisect_left(ids, d, 0, tail_start)
                        if p < tail_start and ids[p] == d:
                            if p < split:
                                dirty_pos_d.append(p)
                            else:
                                dirty_pos_f.append(p)
                if dirty_pos_d:
                    extra = list(extra) + [ids[p] for p in dirty_pos_d]
                    dirs_base = _drop_positions(ids, 0, split, dirty_pos_d)
                else:
                    dirs_base = ids[:split]
                if dirty_pos_f:
                    extra = list(extra) + [ids[p] for p in dirty_pos_f]
                    files_base = _drop_positions(ids, split, tail_start, dirty_pos_f)
                else:
                    files_base = ids[split:tail_start]
            else:
                dirs_base = ids[:split]
                files_base = ids[split:tail_start]
            if not extra:
                if ascending:
                    return dirs_base + files_base if dirty else list(ids)
                return dirs_base[::-1] + files_base[::-1]
            extra_dirs = [i for i in extra if attrs[i] & DIR]
            extra_files = [i for i in extra if not (attrs[i] & DIR)]
            extra_dirs.sort(key=lower.__getitem__)
            extra_files.sort(key=lower.__getitem__)
            dirs = _merge_sorted_name(dirs_base, extra_dirs, lower)
            files = _merge_sorted_name(files_base, extra_files, lower)
            if reverse:
                dirs.reverse()
                files.reverse()
            return dirs + files
        ids = list(ids)
        ids.sort(key=lower.__getitem__, reverse=reverse)
        ids.sort(key=lambda i: 0 if attrs[i] & DIR else 1)
    elif key == "path":
        ids = list(ids)
        ctx = _Ctx(index)
        lpath = ctx.low_dir_path
        ids.sort(
            key=lambda i: (lpath(parent[i]) if parent[i] >= 0 else "", lower[i]),
            reverse=reverse,
        )
    elif key == "ext":
        ids = list(ids)
        ids.sort(key=lambda i: ("" if attrs[i] & DIR else split_ext(lower[i]), lower[i]), reverse=reverse)
    elif key == "attrib":
        ids = list(ids)
        ids.sort(key=lambda i: (attrs[i], lower[i]), reverse=reverse)
    elif key == "path_len":
        ids = list(ids)
        ctx = _Ctx(index)
        ids.sort(key=lambda i: (len(ctx.full(i)), lower[i]), reverse=reverse)
    elif key == "run_count":
        ids = list(ids)
        if run_history is None or not run_history.nonempty():
            ids.sort(key=lower.__getitem__, reverse=reverse)
        else:
            ctx = _Ctx(index, run_history=run_history)
            ids.sort(key=lambda i: (ctx.run_info(i)[0], lower[i]), reverse=reverse)
    elif key in ("size", "mtime", "ctime", "atime"):
        ids = list(ids)
        if not index.ensure_meta(ids, cancel):
            return None
        arr = getattr(index, key)
        ids.sort(key=arr.__getitem__, reverse=reverse)
    else:
        raise QueryError(f"Unknown sort key '{key}'")
    return ids

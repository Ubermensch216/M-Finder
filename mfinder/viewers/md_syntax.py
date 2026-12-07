"""Zero-dependency syntax highlighting and LaTeX math formatting for Markdown preview.

Benchmarked against M-md's curated language aliases, Light/Dark syntax palettes,
Mermaid highlighting, and KaTeX-like readable math presentation.
"""

from __future__ import annotations

import re
from .model import Run

# ---- M-md theme palettes (from M-md src/styles/themes.css) ----------------------------

MD_THEMES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#ffffff",
        "bg_subtle": "#f5f7fa",
        "bg_head": "#eef1f6",
        "fg": "#1f2329",
        "fg_muted": "#5c6470",
        "fg_faint": "#8a929d",
        "border": "#e1e5eb",
        "border_strong": "#cfd5de",
        "accent": "#3b5bdb",
        "accent_soft": "#e8edfd",
        "link": "#2f54d8",
        "code_bg": "#f5f7fa",
        "code_inline_bg": "#eef1f5",
        "code_inline_fg": "#c0315e",
        "mark_bg": "#fff1a8",
        "quote_bar": "#d3d9e2",
        "quote_bg": "#f9fafc",
        "table_stripe": "#f9fafb",
        "kbd_bg": "#f0f2f5",
        # GitHub alert accents + 7% tinted backgrounds on #ffffff
        "note": "#2f6fdb",
        "note_bg": "#f0f5fd",
        "tip": "#1f883d",
        "tip_bg": "#eff7f1",
        "important": "#8250df",
        "important_bg": "#f6f2fd",
        "warning": "#9a6700",
        "warning_bg": "#fdf8ed",
        "caution": "#cf222e",
        "caution_bg": "#fcf0f1",
        # Syntax tokens (M-md themes.css)
        "syn_heading": "#1d39a8",
        "syn_code": "#c0315e",
        "syn_quote": "#5c6470",
        "syn_url": "#1c7ed6",
        "syn_keyword": "#8250df",
        "syn_string": "#0a7b3e",
        "syn_number": "#b35900",
        "syn_comment": "#8a929d",
        "syn_fn": "#2f54d8",
        "syn_type": "#0b7285",
        "syn_tag": "#116329",
        "syn_attr": "#0550ae",
        "syn_diff_add": "#1f883d",
        "syn_diff_add_bg": "#e6ffec",
        "syn_diff_del": "#cf222e",
        "syn_diff_del_bg": "#ffebe9",
    },
    "dark": {
        "bg": "#16181d",
        "bg_subtle": "#1f2329",
        "bg_head": "#232832",
        "fg": "#e3e6eb",
        "fg_muted": "#a0a8b4",
        "fg_faint": "#6f7783",
        "border": "#2c3038",
        "border_strong": "#3a404a",
        "accent": "#7b96ff",
        "accent_soft": "#252d46",
        "link": "#8aa4ff",
        "code_bg": "#1d2128",
        "code_inline_bg": "#272c35",
        "code_inline_fg": "#f08ab0",
        "mark_bg": "#5c4d10",
        "quote_bar": "#3a404a",
        "quote_bg": "#1b1e24",
        "table_stripe": "#1a1d22",
        "kbd_bg": "#272c35",
        # GitHub alert accents + subtle tinted backgrounds on #16181d
        "note": "#5c9dff",
        "note_bg": "#1b2330",
        "tip": "#3fb950",
        "tip_bg": "#19261f",
        "important": "#a371f7",
        "important_bg": "#231e30",
        "warning": "#d29922",
        "warning_bg": "#272219",
        "caution": "#f85149",
        "caution_bg": "#2b1c1f",
        # Syntax tokens (M-md themes.css)
        "syn_heading": "#91a7ff",
        "syn_code": "#f08ab0",
        "syn_quote": "#8f98a6",
        "syn_url": "#74c0fc",
        "syn_keyword": "#c594ff",
        "syn_string": "#7ee787",
        "syn_number": "#ffa657",
        "syn_comment": "#6f7783",
        "syn_fn": "#79c0ff",
        "syn_type": "#56d4dd",
        "syn_tag": "#7ee787",
        "syn_attr": "#79c0ff",
        "syn_diff_add": "#3fb950",
        "syn_diff_add_bg": "#162b1d",
        "syn_diff_del": "#f85149",
        "syn_diff_del_bg": "#311b1e",
    },
}


# ---- language normalization (from M-md src/render/highlight.ts) -----------------------

LANG_ALIASES: dict[str, str] = {
    "js": "javascript", "mjs": "javascript", "cjs": "javascript",
    "ts": "typescript", "mts": "typescript", "cts": "typescript",
    "jsx": "tsx",
    "json5": "jsonc",
    "less": "scss", "sass": "scss",
    "c++": "cpp", "cc": "cpp", "cxx": "cpp", "hpp": "cpp", "h": "c",
    "c#": "csharp", "cs": "csharp",
    "sh": "bash", "shell": "bash", "zsh": "bash", "console": "bash", "shellsession": "bash",
    "ps": "powershell", "ps1": "powershell", "pwsh": "powershell",
    "cmd": "bat", "batch": "bat",
    "py": "python", "py3": "python",
    "yml": "yaml",
    "md": "markdown",
    "rs": "rust",
    "rb": "ruby",
    "kt": "kotlin", "kts": "kotlin",
    "golang": "go",
    "htm": "html", "xhtml": "html",
    "svg": "xml",
    "dockerfile": "docker",
    "make": "makefile",
    "properties": "ini", "conf": "ini", "cfg": "ini",
    "text": "", "txt": "", "plain": "", "plaintext": "",
}


def normalize_lang(info: str) -> str:
    raw = re.split(r"[\s{]", (info or "").strip(), maxsplit=1)[0].lower()
    if not raw:
        return ""
    return LANG_ALIASES.get(raw, raw)


# ---- keyword tables -------------------------------------------------------------------

_KW_COMMON_C = {
    "if", "else", "for", "while", "do", "switch", "case", "default", "break", "continue",
    "return", "struct", "union", "enum", "typedef", "const", "static", "extern", "void",
    "sizeof", "volatile", "inline", "goto", "true", "false", "null", "NULL", "nullptr",
}

_KEYWORDS: dict[str, set[str]] = {
    "python": {
        "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class",
        "continue", "def", "del", "elif", "else", "except", "finally", "for", "from",
        "global", "if", "import", "in", "is", "lambda", "nonlocal", "not", "or", "pass",
        "raise", "return", "try", "while", "with", "yield", "match", "case", "self", "cls",
    },
    "javascript": {
        "async", "await", "break", "case", "catch", "class", "const", "continue", "debugger",
        "default", "delete", "do", "else", "export", "extends", "false", "finally", "for",
        "from", "function", "if", "import", "in", "instanceof", "let", "new", "null", "of",
        "return", "static", "super", "switch", "this", "throw", "true", "try", "typeof",
        "undefined", "var", "void", "while", "with", "yield",
    },
    "typescript": {
        "abstract", "any", "as", "async", "await", "boolean", "break", "case", "catch",
        "class", "const", "continue", "declare", "default", "delete", "do", "else", "enum",
        "export", "extends", "false", "finally", "for", "from", "function", "get", "if",
        "implements", "import", "in", "infer", "instanceof", "interface", "is", "keyof",
        "let", "module", "namespace", "never", "new", "null", "number", "object", "of",
        "override", "private", "protected", "public", "readonly", "return", "satisfies",
        "set", "static", "string", "super", "switch", "symbol", "this", "throw", "true",
        "try", "type", "typeof", "undefined", "unknown", "var", "void", "while", "yield",
    },
    "rust": {
        "as", "async", "await", "break", "const", "continue", "crate", "dyn", "else", "enum",
        "extern", "false", "fn", "for", "if", "impl", "in", "let", "loop", "match", "mod",
        "move", "mut", "pub", "ref", "return", "self", "Self", "static", "struct", "super",
        "trait", "true", "type", "unsafe", "use", "where", "while",
    },
    "go": {
        "break", "case", "chan", "const", "continue", "default", "defer", "else", "fallthrough",
        "false", "for", "func", "go", "goto", "if", "import", "interface", "map", "nil",
        "package", "range", "return", "select", "struct", "switch", "true", "type", "var",
    },
    "java": _KW_COMMON_C | {
        "abstract", "boolean", "byte", "catch", "char", "class", "extends", "final",
        "finally", "float", "double", "implements", "import", "instanceof", "int",
        "interface", "long", "new", "package", "private", "protected", "public", "short",
        "super", "synchronized", "this", "throw", "throws", "try", "var", "record", "sealed",
    },
    "kotlin": {
        "abstract", "as", "break", "by", "catch", "class", "companion", "const", "continue",
        "data", "do", "else", "enum", "false", "final", "finally", "for", "fun", "if",
        "import", "in", "init", "interface", "internal", "is", "lateinit", "null", "object",
        "open", "override", "package", "private", "protected", "public", "return", "sealed",
        "super", "suspend", "this", "throw", "true", "try", "typealias", "val", "var",
        "when", "where", "while",
    },
    "c": _KW_COMMON_C | {"int", "long", "short", "char", "float", "double", "unsigned", "signed", "auto", "register"},
    "cpp": _KW_COMMON_C | {
        "alignas", "alignof", "auto", "bool", "catch", "char", "class", "co_await",
        "co_return", "co_yield", "concept", "constexpr", "delete", "double", "explicit",
        "float", "friend", "int", "long", "mutable", "namespace", "new", "noexcept",
        "operator", "override", "private", "protected", "public", "requires", "short",
        "signed", "template", "this", "throw", "try", "typename", "unsigned", "using",
        "virtual",
    },
    "csharp": _KW_COMMON_C | {
        "abstract", "as", "async", "await", "base", "bool", "byte", "catch", "char", "class",
        "decimal", "delegate", "double", "event", "finally", "float", "foreach", "in", "int",
        "interface", "internal", "is", "lock", "long", "namespace", "new", "object", "out",
        "override", "params", "partial", "private", "protected", "public", "readonly",
        "record", "ref", "sealed", "short", "string", "this", "throw", "try", "uint",
        "ulong", "using", "var", "virtual", "where", "yield",
    },
    "ruby": {
        "BEGIN", "END", "alias", "and", "begin", "break", "case", "class", "def", "defined?",
        "do", "else", "elsif", "end", "ensure", "false", "for", "if", "in", "module", "next",
        "nil", "not", "or", "redo", "rescue", "retry", "return", "self", "super", "then",
        "true", "undef", "unless", "until", "when", "while", "yield", "require", "include",
    },
    "php": {
        "abstract", "and", "array", "as", "break", "case", "catch", "class", "const",
        "continue", "default", "do", "echo", "else", "elseif", "enum", "extends", "false",
        "final", "finally", "fn", "for", "foreach", "function", "if", "implements", "include",
        "interface", "match", "namespace", "new", "null", "or", "private", "protected",
        "public", "readonly", "require", "return", "static", "switch", "throw", "trait",
        "true", "try", "use", "var", "while", "yield",
    },
    "swift": {
        "actor", "as", "async", "await", "break", "case", "catch", "class", "continue",
        "default", "defer", "do", "else", "enum", "extension", "false", "for", "func",
        "guard", "if", "import", "in", "init", "internal", "is", "let", "nil", "open",
        "override", "private", "protocol", "public", "repeat", "return", "self", "Self",
        "static", "struct", "super", "switch", "throw", "throws", "true", "try", "typealias",
        "var", "where", "while",
    },
    "bash": {
        "if", "then", "else", "elif", "fi", "case", "esac", "for", "select", "while",
        "until", "do", "done", "in", "function", "time", "export", "local", "readonly",
        "return", "exit", "break", "continue", "set", "unset", "shift", "source", "echo",
        "printf", "cd", "pwd", "test", "true", "false",
    },
    "powershell": {
        "function", "param", "begin", "process", "end", "if", "elseif", "else", "switch",
        "for", "foreach", "while", "do", "until", "break", "continue", "return", "try",
        "catch", "finally", "throw", "class", "enum", "using", "filter", "in", "true", "false",
    },
    "sql": {
        "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "OUTER", "FULL", "ON",
        "AS", "AND", "OR", "NOT", "IN", "IS", "NULL", "LIKE", "BETWEEN", "EXISTS", "INSERT",
        "INTO", "VALUES", "UPDATE", "SET", "DELETE", "CREATE", "TABLE", "INDEX", "VIEW",
        "DROP", "ALTER", "ADD", "PRIMARY", "KEY", "FOREIGN", "REFERENCES", "UNIQUE",
        "DEFAULT", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT", "OFFSET",
        "UNION", "ALL", "DISTINCT", "CASE", "WHEN", "THEN", "ELSE", "END", "COUNT", "SUM",
        "AVG", "MIN", "MAX", "WITH", "RECURSIVE", "TRUE", "FALSE",
    },
    "mermaid": {
        "flowchart", "graph", "sequenceDiagram", "classDiagram", "stateDiagram",
        "stateDiagram-v2", "erDiagram", "gantt", "pie", "gitGraph", "mindmap", "timeline",
        "journey", "quadrantChart", "xychart-beta", "subgraph", "end", "participant",
        "actor", "note", "Note", "over", "loop", "alt", "else", "opt", "par", "and",
        "activate", "deactivate", "class", "classDef", "style", "linkStyle", "click",
        "direction", "TB", "TD", "BT", "RL", "LR", "title", "section",
    },
    "docker": {
        "FROM", "RUN", "CMD", "LABEL", "MAINTAINER", "EXPOSE", "ENV", "ADD", "COPY",
        "ENTRYPOINT", "VOLUME", "USER", "WORKDIR", "ARG", "ONBUILD", "STOPSIGNAL",
        "HEALTHCHECK", "SHELL", "AS",
    },
    "css": {
        "@media", "@import", "@keyframes", "@supports", "@layer", "@font-face",
        "important", "from", "to", "none", "auto", "inherit", "initial", "unset",
    },
}
_KEYWORDS["tsx"] = _KEYWORDS["typescript"]
_KEYWORDS["scss"] = _KEYWORDS["css"]

_HASH_COMMENT_LANGS = {"python", "bash", "ruby", "yaml", "toml", "ini", "makefile", "docker", "powershell"}
_SLASH_COMMENT_LANGS = {
    "javascript", "typescript", "tsx", "c", "cpp", "csharp", "java", "kotlin",
    "go", "rust", "php", "swift", "css", "scss", "jsonc",
}
_DASH_COMMENT_LANGS = {"sql"}

_TOKEN_RE = re.compile(
    r"(?P<str>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)"
    r"|(?P<dec>@[A-Za-z_][\w.]*)"
    r"|(?P<num>\b(?:0[xXbBoO][0-9a-fA-F_]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\b)"
    r"|(?P<id>[A-Za-z_$][A-Za-z0-9_$-]*)"
)

_HTML_TAG_RE = re.compile(
    r"(?P<comment><!--.*?-->)"
    r"|(?P<tag></?[A-Za-z][\w:-]*|/?>)"
    r"|(?P<attr>\b[A-Za-z_:][\w:.-]*(?=\s*=))"
    r"|(?P<str>\"[^\"]*\"|'[^']*')"
)

_YAML_KV_RE = re.compile(r"^(\s*(?:-\s+)?)([A-Za-z0-9_.-]+)(\s*:\s*)(.*)$")
_MERMAID_ARROW_RE = re.compile(r"(==>|-.->|-->|---|-\.-|<-->|<==>|->|--x|--o|o--o|x--x|->>|-->>)")


def _make_run(text: str, color: str | None, size: float, bold: bool = False, italic: bool = False,
              bg: str | None = None) -> Run:
    return Run(text=text, mono=True, size=size, color=color, bold=bold, italic=italic, bg=bg)


def highlight_code_line(line: str, lang: str, pal: dict[str, str], size: float = 9.5) -> list[Run]:
    """Tokenize a single code line into styled monospace Runs."""
    text = line.replace("\t", "    ")
    if not text:
        return [_make_run(" ", pal["fg"], size)]

    norm = normalize_lang(lang)
    fg = pal["fg"]

    if norm == "diff":
        if text.startswith("+") and not text.startswith("+++"):
            return [_make_run(text, pal["syn_diff_add"], size, bg=pal["syn_diff_add_bg"])]
        if text.startswith("-") and not text.startswith("---"):
            return [_make_run(text, pal["syn_diff_del"], size, bg=pal["syn_diff_del_bg"])]
        if text.startswith("@@"):
            return [_make_run(text, pal["syn_keyword"], size, bold=True)]
        if text.startswith(("+++", "---", "diff ", "index ")):
            return [_make_run(text, pal["syn_comment"], size)]
        return [_make_run(text, fg, size)]

    if norm in ("html", "xml", "vue"):
        return _highlight_markup(text, pal, size)

    if norm in ("yaml", "toml", "ini"):
        return _highlight_config(text, norm, pal, size)

    if norm == "json" or norm == "jsonc":
        return _highlight_json(text, norm == "jsonc", pal, size)

    if norm == "mermaid":
        return _highlight_mermaid(text, pal, size)

    if not norm:
        return [_make_run(text, fg, size)]

    # Split trailing line comment first (respecting quoted strings)
    code_part, comment_part = _split_comment(text, norm)
    runs: list[Run] = []
    kws = _KEYWORDS.get(norm, set())
    ci_kw = norm in ("sql", "powershell", "docker")
    pos = 0
    for m in _TOKEN_RE.finditer(code_part):
        if m.start() > pos:
            runs.append(_make_run(code_part[pos : m.start()], fg, size))
        pos = m.end()
        tok = m.group(0)
        if m.group("str") is not None:
            runs.append(_make_run(tok, pal["syn_string"], size))
        elif m.group("dec") is not None:
            runs.append(_make_run(tok, pal["syn_type"], size))
        elif m.group("num") is not None:
            runs.append(_make_run(tok, pal["syn_number"], size))
        else:
            check = tok.upper() if norm in ("sql", "docker") else (tok.lower() if ci_kw else tok)
            if check in kws:
                runs.append(_make_run(tok, pal["syn_keyword"], size))
            elif pos < len(code_part) and code_part[pos : pos + 1] == "(":
                runs.append(_make_run(tok, pal["syn_fn"], size))
            elif tok[:1].isupper() and any(c.islower() for c in tok[1:]):
                runs.append(_make_run(tok, pal["syn_type"], size))
            elif norm == "powershell" and tok.startswith("$"):
                runs.append(_make_run(tok, pal["syn_type"], size))
            else:
                runs.append(_make_run(tok, fg, size))
    if pos < len(code_part):
        runs.append(_make_run(code_part[pos:], fg, size))
    if comment_part:
        runs.append(_make_run(comment_part, pal["syn_comment"], size, italic=True))
    return runs or [_make_run(" ", fg, size)]


def _split_comment(line: str, norm: str) -> tuple[str, str]:
    quote = ""
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if quote:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        if norm in _HASH_COMMENT_LANGS and ch == "#":
            return line[:i], line[i:]
        if norm in _SLASH_COMMENT_LANGS and ch == "/" and i + 1 < n and line[i + 1] == "/":
            return line[:i], line[i:]
        if norm in _DASH_COMMENT_LANGS and ch == "-" and i + 1 < n and line[i + 1] == "-":
            return line[:i], line[i:]
        if norm == "mermaid" and ch == "%" and i + 1 < n and line[i + 1] == "%":
            return line[:i], line[i:]
        if norm == "bat" and i == 0 and line.lstrip().lower().startswith(("rem ", "::")):
            return "", line
        i += 1
    return line, ""


def _highlight_markup(text: str, pal: dict[str, str], size: float) -> list[Run]:
    runs: list[Run] = []
    pos = 0
    for m in _HTML_TAG_RE.finditer(text):
        if m.start() > pos:
            runs.append(_make_run(text[pos : m.start()], pal["fg"], size))
        pos = m.end()
        tok = m.group(0)
        if m.group("comment") is not None:
            runs.append(_make_run(tok, pal["syn_comment"], size, italic=True))
        elif m.group("tag") is not None:
            runs.append(_make_run(tok, pal["syn_tag"], size))
        elif m.group("attr") is not None:
            runs.append(_make_run(tok, pal["syn_attr"], size))
        else:
            runs.append(_make_run(tok, pal["syn_string"], size))
    if pos < len(text):
        runs.append(_make_run(text[pos:], pal["fg"], size))
    return runs


def _highlight_config(text: str, norm: str, pal: dict[str, str], size: float) -> list[Run]:
    code_part, comment = _split_comment(text, norm)
    runs: list[Run] = []
    if norm in ("toml", "ini") and re.match(r"^\s*\[[^\]]+\]\s*$", code_part):
        runs.append(_make_run(code_part, pal["syn_heading"], size, bold=True))
    elif norm == "yaml":
        m = _YAML_KV_RE.match(code_part)
        if m:
            if m.group(1):
                runs.append(_make_run(m.group(1), pal["accent"], size))
            runs.append(_make_run(m.group(2), pal["syn_attr"], size))
            runs.append(_make_run(m.group(3), pal["fg_muted"], size))
            val = m.group(4)
            if val:
                runs.extend(_highlight_scalar(val, pal, size))
        else:
            runs.extend(_highlight_scalar(code_part, pal, size))
    else:
        m = re.match(r"^(\s*)([A-Za-z0-9_.-]+)(\s*=\s*)(.*)$", code_part)
        if m:
            if m.group(1):
                runs.append(_make_run(m.group(1), pal["fg"], size))
            runs.append(_make_run(m.group(2), pal["syn_attr"], size))
            runs.append(_make_run(m.group(3), pal["fg_muted"], size))
            if m.group(4):
                runs.extend(_highlight_scalar(m.group(4), pal, size))
        elif code_part:
            runs.append(_make_run(code_part, pal["fg"], size))
    if comment:
        runs.append(_make_run(comment, pal["syn_comment"], size, italic=True))
    return runs or [_make_run(" ", pal["fg"], size)]


def _highlight_scalar(val: str, pal: dict[str, str], size: float) -> list[Run]:
    s = val.strip()
    if not s:
        return [_make_run(val, pal["fg"], size)]
    if s in ("true", "false", "null", "True", "False", "None", "~"):
        return [_make_run(val, pal["syn_keyword"], size)]
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", s):
        return [_make_run(val, pal["syn_number"], size)]
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return [_make_run(val, pal["syn_string"], size)]
    return [_make_run(val, pal["fg"], size)]


def _highlight_json(text: str, allow_comments: bool, pal: dict[str, str], size: float) -> list[Run]:
    code_part, comment = _split_comment(text, "jsonc") if allow_comments else (text, "")
    runs: list[Run] = []
    pos = 0
    for m in re.finditer(r'(?P<str>"(?:\\.|[^"\\])*")(?P<colon>\s*:)?|(?P<lit>\b(?:true|false|null)\b)|(?P<num>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)', code_part):
        if m.start() > pos:
            runs.append(_make_run(code_part[pos : m.start()], pal["fg"], size))
        pos = m.end()
        if m.group("str") is not None:
            if m.group("colon") is not None:
                runs.append(_make_run(m.group("str"), pal["syn_attr"], size))
                runs.append(_make_run(m.group("colon"), pal["fg_muted"], size))
            else:
                runs.append(_make_run(m.group("str"), pal["syn_string"], size))
        elif m.group("lit") is not None:
            runs.append(_make_run(m.group("lit"), pal["syn_keyword"], size))
        else:
            runs.append(_make_run(m.group("num"), pal["syn_number"], size))
    if pos < len(code_part):
        runs.append(_make_run(code_part[pos:], pal["fg"], size))
    if comment:
        runs.append(_make_run(comment, pal["syn_comment"], size, italic=True))
    return runs or [_make_run(" ", pal["fg"], size)]


def _highlight_mermaid(text: str, pal: dict[str, str], size: float) -> list[Run]:
    code_part, comment = _split_comment(text, "mermaid")
    runs: list[Run] = []
    pos = 0
    kws = _KEYWORDS["mermaid"]
    pat = re.compile(
        r'(?P<str>"(?:\\.|[^"\\])*")'
        r"|(?P<arrow>==>|-.->|-->|---|-\.-|<-->|<==>|->|--x|--o|o--o|x--x|->>|-->>)"
        r"|(?P<id>[A-Za-z_][A-Za-z0-9_-]*)"
    )
    for m in pat.finditer(code_part):
        if m.start() > pos:
            runs.append(_make_run(code_part[pos : m.start()], pal["fg"], size))
        pos = m.end()
        tok = m.group(0)
        if m.group("str") is not None:
            runs.append(_make_run(tok, pal["syn_string"], size))
        elif m.group("arrow") is not None:
            runs.append(_make_run(tok, pal["accent"], size, bold=True))
        elif tok in kws:
            runs.append(_make_run(tok, pal["syn_keyword"], size, bold=True))
        else:
            runs.append(_make_run(tok, pal["syn_fn"], size))
    if pos < len(code_part):
        runs.append(_make_run(code_part[pos:], pal["fg"], size))
    if comment:
        runs.append(_make_run(comment, pal["syn_comment"], size, italic=True))
    return runs or [_make_run(" ", pal["fg"], size)]


# ---- LaTeX math -> clean typographic Unicode + sup/sub Runs ---------------------------

_MATH_SYMBOLS: dict[str, str] = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ",
    "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π",
    "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "infty": "∞", "pm": "±", "mp": "∓", "times": "×", "div": "÷", "cdot": "·", "cdots": "⋯",
    "ldots": "…", "dots": "…", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠",
    "ne": "≠", "approx": "≈", "equiv": "≡", "sim": "∼", "propto": "∝", "ll": "≪", "gg": "≫",
    "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "supset": "⊃", "subseteq": "⊆",
    "supseteq": "⊇", "cup": "∪", "cap": "∩", "emptyset": "∅", "varnothing": "∅",
    "forall": "∀", "exists": "∃", "nexists": "∄", "neg": "¬", "land": "∧", "lor": "∨",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "leftrightarrow": "↔",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔", "iff": "⇔", "mapsto": "↦",
    "sum": "∑", "prod": "∏", "int": "∫", "iint": "∬", "oint": "∮", "partial": "∂",
    "nabla": "∇", "angle": "∠", "perp": "⊥", "parallel": "∥", "degree": "°",
    "therefore": "∴", "because": "∵", "star": "★", "circ": "∘", "bullet": "•",
    "quad": "  ", "qquad": "    ", ",": " ", ";": " ", "!": "", " ": " ",
    "left": "", "right": "", "big": "", "Big": "", "bigg": "", "Bigg": "",
    "langle": "⟨", "rangle": "⟩", "lceil": "⌈", "rceil": "⌉", "lfloor": "⌊", "rfloor": "⌋",
    "{": "{", "}": "}", "%": "%", "_": "_", "&": "&",
}


def _read_braced(s: str, i: int) -> tuple[str, int]:
    """Read `{...}` starting at index `i`, handling nested braces."""
    if i >= len(s):
        return "", i
    if s[i] != "{":
        if s[i] == "\\":
            m = re.match(r"\\([A-Za-z]+|.)", s[i:])
            if m:
                return m.group(0), i + len(m.group(0))
        return s[i], i + 1
    depth = 0
    start = i + 1
    j = i
    while j < len(s):
        if s[j] == "\\" and j + 1 < len(s):
            j += 2
            continue
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return s[start:j], j + 1
        j += 1
    return s[start:], len(s)


def format_math_runs(expr: str, base: Run, display: bool = False) -> list[Run]:
    """Convert a LaTeX math expression into readable Runs (Unicode + sup/sub)."""
    out: list[Run] = []
    size = (base.size or 10.5) * (1.12 if display else 1.02)

    def emit(text: str, sup: int = 0, italic: bool = False, bold: bool = False) -> None:
        if not text:
            return
        if out and out[-1].sup == sup and out[-1].italic == italic and out[-1].bold == bold and out[-1].size == size:
            out[-1].text += text
        else:
            out.append(Run(
                text=text, bold=bold, italic=italic, size=size,
                color=base.color, bg=base.bg, sup=sup, font="Cambria Math",
            ))

    def walk(s: str, sup: int = 0) -> None:
        i, n = 0, len(s)
        while i < n:
            ch = s[i]
            if ch in " \t\n":
                if out and not out[-1].text.endswith(" "):
                    emit(" ", sup=sup)
                i += 1
                continue
            if ch == "\\":
                m = re.match(r"\\([A-Za-z]+|.)", s[i:])
                if not m:
                    i += 1
                    continue
                cmd = m.group(1)
                i += len(m.group(0))
                if cmd == "frac" or cmd == "dfrac" or cmd == "tfrac":
                    num, i = _read_braced(s, i)
                    den, i = _read_braced(s, i)
                    emit("(", sup=sup)
                    walk(num, sup=sup)
                    emit(" / ", sup=sup)
                    walk(den, sup=sup)
                    emit(")", sup=sup)
                elif cmd == "sqrt":
                    if i < n and s[i] == "[":
                        end = s.find("]", i + 1)
                        if end != -1:
                            emit(s[i + 1 : end], sup=1)
                            i = end + 1
                    body, i = _read_braced(s, i)
                    emit("√(", sup=sup)
                    walk(body, sup=sup)
                    emit(")", sup=sup)
                elif cmd in ("text", "mathrm", "operatorname", "textrm", "mathsf"):
                    body, i = _read_braced(s, i)
                    emit(body, sup=sup, italic=False)
                elif cmd in ("mathbf", "boldsymbol", "bm"):
                    body, i = _read_braced(s, i)
                    emit(body, sup=sup, bold=True)
                elif cmd in ("mathbb", "mathcal", "mathit"):
                    body, i = _read_braced(s, i)
                    emit(body, sup=sup, italic=(cmd == "mathit"), bold=(cmd == "mathbb"))
                elif cmd == "bar" or cmd == "overline":
                    body, i = _read_braced(s, i)
                    walk(body, sup=sup)
                    emit("\u0304", sup=sup)
                elif cmd == "hat":
                    body, i = _read_braced(s, i)
                    walk(body, sup=sup)
                    emit("\u0302", sup=sup)
                elif cmd == "vec":
                    body, i = _read_braced(s, i)
                    walk(body, sup=sup)
                    emit("\u20d7", sup=sup)
                elif cmd in ("sin", "cos", "tan", "cot", "sec", "csc", "log", "ln", "exp", "lim", "max", "min", "det", "mod"):
                    emit(cmd, sup=sup, italic=False)
                elif cmd in _MATH_SYMBOLS:
                    emit(_MATH_SYMBOLS[cmd], sup=sup)
                elif cmd == "\\":
                    emit("\n", sup=sup)
                else:
                    emit(cmd, sup=sup)
                continue
            if ch == "^":
                body, i = _read_braced(s, i + 1)
                walk(body, sup=1)
                continue
            if ch == "_":
                body, i = _read_braced(s, i + 1)
                walk(body, sup=-1)
                continue
            if ch in "{}":
                i += 1
                continue
            if ch == "-":
                emit("−", sup=sup)
                i += 1
                continue
            if ch.isalpha() and ord(ch) < 128:
                emit(ch, sup=sup, italic=True)
            else:
                emit(ch, sup=sup, italic=False)
            i += 1

    walk(expr.strip())
    return out or [Run(text=expr, size=size, color=base.color, bg=base.bg)]


# ---- Markdown source view syntax highlighting (M-md CodeMirror style) -----------------

def markdown_source_spans(text: str) -> list[tuple[str, int, int]]:
    """Return ``(tag_name, start_char, end_char)`` spans for raw Markdown source."""
    spans: list[tuple[str, int, int]] = []
    lines = text.splitlines(keepends=True)
    off = 0
    in_fence = ""
    in_fm = False

    if lines and lines[0].strip() == "---":
        for k in range(1, min(len(lines), 80)):
            if lines[k].strip() in ("---", "..."):
                in_fm = True
                break

    for idx, raw_line in enumerate(lines):
        line = raw_line.rstrip("\r\n")
        n = len(line)
        if in_fm:
            spans.append(("md_meta", off, off + n))
            if idx > 0 and line.strip() in ("---", "..."):
                in_fm = False
            off += len(raw_line)
            continue

        fm = re.match(r"^(\s*)(```+|~~~+)(.*)$", line)
        if fm:
            fence = fm.group(2)
            spans.append(("md_meta", off, off + n))
            if not in_fence:
                in_fence = fence[0] * len(fence)
            elif fence[0] == in_fence[0] and len(fence) >= len(in_fence) and not fm.group(3).strip():
                in_fence = ""
            off += len(raw_line)
            continue

        if in_fence:
            spans.append(("md_code", off, off + n))
            off += len(raw_line)
            continue

        # Headings
        if re.match(r"^#{1,6}\s+", line):
            spans.append(("md_heading", off, off + n))
            off += len(raw_line)
            continue

        # Horizontal rules
        if re.match(r"^\s*(?:(\*\s*){3,}|(-\s*){3,}|(_\s*){3,})$", line):
            spans.append(("md_meta", off, off + n))
            off += len(raw_line)
            continue

        # Blockquotes / GitHub alerts
        if line.lstrip().startswith(">"):
            am = re.match(r"^(\s*>\s*)(\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\])", line, re.I)
            if am:
                spans.append(("md_quote", off, off + am.end(1)))
                spans.append(("md_keyword", off + am.start(2), off + am.end(2)))
                if am.end(2) < n:
                    spans.append(("md_quote", off + am.end(2), off + n))
            else:
                spans.append(("md_quote", off, off + n))
            off += len(raw_line)
            continue

        # List / task markers
        lm = re.match(r"^(\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?)", line)
        if lm:
            spans.append(("md_list", off, off + lm.end(1)))

        # Inline tokens
        for m in re.finditer(
            r"(?P<code>`[^`]+`)"
            r"|(?P<img_link>!?\[[^\]]+\]\([^)]+\))"
            r"|(?P<bold>\*\*[^*]+\*\*|__[^_]+__)"
            r"|(?P<strike>~~[^~]+~~)"
            r"|(?P<url>https?://[^\s<>)\]]+)",
            line,
        ):
            a, b = off + m.start(), off + m.end()
            if m.group("code") is not None:
                spans.append(("md_code", a, b))
            elif m.group("img_link") is not None:
                br = line.find("](", m.start(), m.end())
                if br != -1:
                    spans.append(("md_link", a, off + br + 1))
                    spans.append(("md_url", off + br + 1, b))
                else:
                    spans.append(("md_link", a, b))
            elif m.group("bold") is not None:
                spans.append(("md_bold", a, b))
            elif m.group("strike") is not None:
                spans.append(("md_strike", a, b))
            elif m.group("url") is not None:
                spans.append(("md_url", a, b))

        off += len(raw_line)
    return spans

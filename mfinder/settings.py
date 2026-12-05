"""Persistent user settings (JSON in %APPDATA%\\M-Finder)."""

from __future__ import annotations

import dataclasses
import json
import os
from dataclasses import dataclass, field


DEFAULT_COLUMNS = ["name", "path", "size", "mtime", "ext"]
DEFAULT_COLUMN_WIDTHS = {
    "name": 280, "path": 380, "size": 90, "mtime": 140, "ext": 80,
    "ctime": 140, "atime": 140, "attrib": 72, "run_count": 76, "path_len": 84,
}


def app_dir() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "M-Finder")


def default_filters() -> list[dict]:
    def f(name, search="", macro=""):
        return {"name": name, "search": search, "macro": macro, "case": False, "ww": False, "path": False, "regex": False}

    return [
        f("All"), f("Audio", "audio:"), f("Compressed", "zip:"), f("Document", "doc:"),
        f("Executable", "exe:"), f("Folder", "folder:"), f("Picture", "pic:"), f("Video", "video:"),
    ]


@dataclass
class Settings:
    # indexing
    roots: list[str] = field(default_factory=list)  # empty = all fixed drives
    filelists: list[str] = field(default_factory=list)  # .efu/.csv/.txt files indexed as extra roots
    use_mft: bool = True
    use_service: bool = True  # use the M-Finder service for MFT/USN access when not elevated
    monitor: bool = True
    monitor_folders: bool = True  # ReadDirectoryChangesW for non-NTFS / folder indexes
    folder_sizes: bool = True
    exclude_hidden: bool = True
    exclude_system: bool = True
    exclude_folders: list[str] = field(default_factory=list)
    exclude_patterns: list[str] = field(default_factory=list)
    db_path: str = ""
    # search
    match_case: bool = False
    match_whole_word: bool = False
    match_path: bool = False
    regex: bool = False
    sort_key: str = "name"
    sort_ascending: bool = True
    content_max_mb: int = 64
    rhwp_enabled: bool = True  # exact HWP/HWPX preview through rhwp when it is installed
    rhwp_path: str = ""  # rhwp executable for exact HWP/HWPX preview ("" = look next to the app / in %APPDATA%\M-Finder\rhwp)
    rhwp_webfonts: bool = False  # let rhwp download missing fonts (public CDN); off = installed/cached fonts only
    filters: list[dict] = field(default_factory=default_filters)
    current_filter: str = "All"
    bookmarks: list[dict] = field(default_factory=list)  # {name, search, filter, case, ww, path, regex, sort, asc}
    search_history_enabled: bool = True
    search_history: list[str] = field(default_factory=list)
    run_history_enabled: bool = True
    # view
    theme: str = "system"  # system | light | dark
    language: str = "auto"  # auto | en | ko | <locale file>
    font_size: int = 10
    size_format: str = "kb"  # kb | auto | bytes
    alternate_row_color: bool = False
    highlight_matches: bool = True
    open_path_on_dblclick: bool = True
    hide_empty_search: bool = False
    always_on_top: bool = False
    show_folders_sidebar: bool = False
    folders_sidebar_subfolders: bool = True
    folders_sidebar_width: int = 220
    confirm_large_sort: bool = True
    show_status_bar: bool = True
    show_folder_sizes: bool = True
    show_preview: bool = True
    preview_pos: str = "right"  # bottom | right | left
    preview_height: int = 260
    preview_width: int = 300
    geometry: str = "1000x640"
    visible_columns: list[str] = field(default_factory=lambda: list(DEFAULT_COLUMNS))
    column_widths: dict = field(default_factory=lambda: dict(DEFAULT_COLUMN_WIDTHS))
    # background / shell integration
    tray_icon: bool = False
    run_in_background: bool = False  # closing the window hides it to the tray
    start_minimized: bool = False
    global_hotkey: str = ""  # e.g. "ctrl+alt+f"
    run_on_startup: bool = True
    single_instance: bool = True
    # servers
    ipc_enabled: bool = True
    http_enabled: bool = False
    http_bind: str = "127.0.0.1"
    http_port: int = 8080
    http_user: str = ""
    http_password: str = ""
    etp_enabled: bool = False
    etp_bind: str = "127.0.0.1"
    etp_port: int = 2121
    etp_user: str = ""
    etp_password: str = ""
    etp_allow_download: bool = False

    @property
    def database_file(self) -> str:
        return self.db_path or os.path.join(app_dir(), "fileindex.db")

    @property
    def settings_file(self) -> str:
        return os.path.join(app_dir(), "settings.json")

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            with open(s.settings_file, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return s
        known = {f.name for f in dataclasses.fields(cls)}
        for k, v in data.items():
            if k in known:
                setattr(s, k, v)
        for col, w in DEFAULT_COLUMN_WIDTHS.items():
            s.column_widths.setdefault(col, w)
        if not s.visible_columns or "name" not in s.visible_columns:
            s.visible_columns = ["name"] + [c for c in (s.visible_columns or DEFAULT_COLUMNS) if c != "name"]
        for flt in s.filters:
            if flt.get("name") == "Everything" and not flt.get("search"):
                flt["name"] = "All"
        if s.current_filter == "Everything":
            s.current_filter = "All"
        if not s.find_filter(s.current_filter):
            s.current_filter = "All"
        return s

    def save(self) -> None:
        os.makedirs(app_dir(), exist_ok=True)
        tmp = self.settings_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dataclasses.asdict(self), f, indent=2)
        os.replace(tmp, self.settings_file)

    def find_filter(self, name: str) -> dict | None:
        for f in self.filters:
            if f.get("name") == name:
                return f
        return None

    def custom_macros(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for f in self.filters:
            m = (f.get("macro") or "").strip().rstrip(":").lower()
            q = (f.get("search") or "").strip()
            if m and q:
                out[m] = q
        return out

    def push_search_history(self, query_text: str, limit: int = 50) -> None:
        q = query_text.strip()
        if not q or not self.search_history_enabled:
            return
        self.search_history = [q] + [x for x in self.search_history if x != q][: limit - 1]

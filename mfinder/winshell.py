"""Windows shell & clipboard helpers (open, reveal, properties, CF_HDROP cut/copy, file ops)."""

from __future__ import annotations

import ctypes
import os
import shutil
import struct
import subprocess
import sys
from ctypes import wintypes

FO_MOVE = 0x1
FO_COPY = 0x2
FO_DELETE = 0x3
FOF_ALLOWUNDO = 0x40
SEE_MASK_INVOKEIDLIST = 0x0000000C
CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", ctypes.c_void_p),
        ("pTo", ctypes.c_void_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


if sys.platform == "win32":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _sh32 = ctypes.WinDLL("shell32", use_last_error=True)

    _k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _k32.GlobalAlloc.restype = ctypes.c_void_p
    _k32.GlobalLock.argtypes = [ctypes.c_void_p]
    _k32.GlobalLock.restype = ctypes.c_void_p
    _k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    _k32.GlobalUnlock.restype = wintypes.BOOL
    _k32.GlobalFree.argtypes = [ctypes.c_void_p]
    _k32.GlobalFree.restype = ctypes.c_void_p

    _u32.OpenClipboard.argtypes = [wintypes.HWND]
    _u32.OpenClipboard.restype = wintypes.BOOL
    _u32.EmptyClipboard.argtypes = []
    _u32.EmptyClipboard.restype = wintypes.BOOL
    _u32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    _u32.SetClipboardData.restype = ctypes.c_void_p
    _u32.CloseClipboard.argtypes = []
    _u32.CloseClipboard.restype = wintypes.BOOL
    _u32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    _u32.RegisterClipboardFormatW.restype = wintypes.UINT

    _sh32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    _sh32.ShellExecuteExW.restype = wintypes.BOOL


def open_item(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - opening the user's own selection is the point
    else:
        subprocess.Popen(["xdg-open", path])


def reveal(path: str) -> None:
    """Open the containing folder in Explorer with the item selected."""
    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{path}"')
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


def open_terminal(path: str) -> None:
    """Open a terminal rooted at ``path`` (or its parent directory if ``path`` is a file)."""
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if not folder or not os.path.isdir(folder):
        return
    if sys.platform == "win32":
        wt = shutil.which("wt")
        if wt:
            subprocess.Popen([wt, "-d", folder])
        else:
            subprocess.Popen(["cmd.exe", "/K", "cd", "/d", folder], creationflags=0x00000010)  # CREATE_NEW_CONSOLE
    else:
        subprocess.Popen(["x-terminal-emulator"], cwd=folder)


def show_properties(path: str) -> bool:
    """Open the native Windows file/folder Properties dialog."""
    if sys.platform != "win32" or not path:
        return False
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_INVOKEIDLIST
    sei.lpVerb = "properties"
    sei.lpFile = path
    sei.nShow = 1
    return bool(_sh32.ShellExecuteExW(ctypes.byref(sei)))


def _alloc_global(payload: bytes) -> ctypes.c_void_p:
    hmem = _k32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
    if not hmem:
        return None
    ptr = _k32.GlobalLock(hmem)
    if not ptr:
        _k32.GlobalFree(hmem)
        return None
    try:
        ctypes.memmove(ptr, payload, len(payload))
    finally:
        _k32.GlobalUnlock(hmem)
    return hmem


def clipboard_files(paths: list[str], cut: bool = False) -> bool:
    """Place ``paths`` onto the Windows clipboard as ``CF_HDROP`` (+ ``Preferred DropEffect``)."""
    if sys.platform != "win32" or not paths:
        return False
    # DROPFILES: DWORD pFiles=20, POINT pt=(0,0), BOOL fNC=0, BOOL fWide=1
    drop_payload = struct.pack("<IiiII", 20, 0, 0, 0, 1) + ("\0".join(paths) + "\0\0").encode("utf-16-le")
    effect_payload = struct.pack("<I", 2 if cut else 1)  # DROPEFFECT_MOVE=2, DROPEFFECT_COPY=1
    text_payload = ("\r\n".join(paths) + "\0").encode("utf-16-le")

    if not _u32.OpenClipboard(None):
        return False
    try:
        _u32.EmptyClipboard()
        hdrop = _alloc_global(drop_payload)
        if not hdrop:
            return False
        if not _u32.SetClipboardData(CF_HDROP, hdrop):
            _k32.GlobalFree(hdrop)
            return False
        fmt_eff = _u32.RegisterClipboardFormatW("Preferred DropEffect")
        if fmt_eff:
            heff = _alloc_global(effect_payload)
            if heff and not _u32.SetClipboardData(fmt_eff, heff):
                _k32.GlobalFree(heff)
        htxt = _alloc_global(text_payload)
        if htxt and not _u32.SetClipboardData(CF_UNICODETEXT, htxt):
            _k32.GlobalFree(htxt)
        return True
    finally:
        _u32.CloseClipboard()


def recycle(paths: list[str]) -> bool:
    """Move paths to the Recycle Bin (Explorer shows its own confirmation)."""
    if sys.platform != "win32" or not paths:
        return False
    buf = ctypes.create_unicode_buffer("\0".join(paths) + "\0\0")
    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, ctypes.c_void_p)
    op.fFlags = FOF_ALLOWUNDO
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return rc == 0 and not op.fAnyOperationsAborted


def delete_permanently(paths: list[str]) -> bool:
    """Permanently delete paths via Explorer's native confirmation dialog."""
    if sys.platform != "win32" or not paths:
        return False
    buf = ctypes.create_unicode_buffer("\0".join(paths) + "\0\0")
    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, ctypes.c_void_p)
    op.fFlags = 0
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return rc == 0 and not op.fAnyOperationsAborted


def copy_or_move(paths: list[str], dest_dir: str, move: bool = False, silent: bool = False) -> bool:
    """Copy or move ``paths`` into ``dest_dir``."""
    if not paths or not os.path.isdir(dest_dir):
        return False
    if sys.platform == "win32" and not silent:
        src_buf = ctypes.create_unicode_buffer("\0".join(paths) + "\0\0")
        dst_buf = ctypes.create_unicode_buffer(os.path.normpath(dest_dir) + "\0\0")
        op = _SHFILEOPSTRUCTW()
        op.wFunc = FO_MOVE if move else FO_COPY
        op.pFrom = ctypes.cast(src_buf, ctypes.c_void_p)
        op.pTo = ctypes.cast(dst_buf, ctypes.c_void_p)
        op.fFlags = FOF_ALLOWUNDO
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return rc == 0 and not op.fAnyOperationsAborted
    for p in paths:
        target = os.path.join(dest_dir, os.path.basename(p.rstrip("\\/")))
        if move:
            shutil.move(p, target)
        elif os.path.isdir(p):
            shutil.copytree(p, target)
        else:
            shutil.copy2(p, target)
    return True


# ---- startup registration and elevation ------------------------------------------

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "M-Finder"


def frozen() -> bool:
    """True when running from a PyInstaller-built executable."""
    return bool(getattr(sys, "frozen", False))


def package_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _source_prefix() -> str:
    code = f"import sys; sys.path.insert(0, r'{package_root()}'); from mfinder.cli import main; main(sys.argv[1:])"
    return f'-c "{code}"'


def launch_command(args: str = "", windowless: bool = True) -> str:
    """Command line that starts M-Finder (the built .exe, or this source checkout)."""
    exe = sys.executable
    if frozen():
        return f'"{exe}" {args}'.rstrip()
    if windowless and exe.lower().endswith("python.exe"):
        w = exe[:-10] + "pythonw.exe"
        exe = w if os.path.exists(w) else exe
    return f'"{exe}" {_source_prefix()} {args}'.rstrip()


def set_run_on_startup(enabled: bool) -> None:
    """Add/remove the per-user Run entry (starts minimised in the tray)."""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, launch_command("gui --minimized"))
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE)
            except FileNotFoundError:
                pass


def is_run_on_startup() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_VALUE)
            return True
    except OSError:
        return False


def relaunch_as_admin(args: str = "gui") -> bool:
    """Start a new elevated instance (shows the UAC prompt). Returns False if declined."""
    params = args if frozen() else f"{_source_prefix()} {args}"
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1)
    return rc > 32

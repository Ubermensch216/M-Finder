"""Engine: owns the index, builds/loads it and keeps it up to date."""

from __future__ import annotations

import os
import sys
import threading
import time
from typing import Callable, Optional

from . import filelist, mftparse, ntfs, query
from .index import DatabaseError, Index
from .runhistory import RunHistory
from .scanner import Excludes, scan_folder
from .settings import Settings
from .watcher import FolderWatcher


def is_admin() -> bool:
    if sys.platform != "win32":
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    import ctypes

    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


def _filelist_stamp(path: str) -> list:
    try:
        return [path, os.path.getmtime(path)]
    except OSError:
        return [path, 0]


class Engine:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.index = Index()
        self.monitors: list = []
        self.status = "Idle"
        self.building = False
        self.filling = False
        self.ready = False  # an index is loaded or built and can be searched
        self._cancel = threading.Event()
        self._fill_cancel = threading.Event()
        self._build_lock = threading.Lock()
        self._save_lock = threading.Lock()  # the fill worker, maintenance thread and shutdown all save
        self._bg_stop = threading.Event()
        self._bg_thread: Optional[threading.Thread] = None
        self._last_save_rev = -1
        self._last_save_meta_rev = -1
        self.on_status: Optional[Callable[[str], None]] = None
        self.run_history = RunHistory(os.path.join(os.path.dirname(os.path.abspath(settings.database_file)), "run_history.json"))
        self.temp_omissions: set[str] = set()
        self._omissions_rev = 0
        self._search_cache: Optional[tuple[tuple, str, list[int]]] = None

    # ---- helpers ---------------------------------------------------------

    def _set_status(self, text: str) -> None:
        self.status = text
        if self.on_status is not None:
            self.on_status(text)

    def excludes(self) -> Excludes:
        s = self.settings
        return Excludes(s.exclude_hidden, s.exclude_system, list(s.exclude_folders), list(s.exclude_patterns))

    def configured_roots(self) -> list[str]:
        return list(self.settings.roots) or ntfs.fixed_drives()

    def open_access(self, root: str):
        """Privileged volume access: direct handle if elevated, else the M-Finder service."""
        try:
            return ntfs.LocalVolume(root)
        except PermissionError:
            if not self.settings.use_service:
                raise
            from .service import ServiceVolume

            return ServiceVolume(root)

    # ---- load / build ----------------------------------------------------

    def _expected_stamps(self) -> list:
        return [_filelist_stamp(p) for p in self.settings.filelists]

    def load(self) -> bool:
        """Load the saved database. Returns False when it is missing or unusable."""
        try:
            idx = Index.load(self.settings.database_file)
        except DatabaseError as e:
            self._set_status(str(e))
            return False
        built = [r["path"].lower() for r in idx.roots if r["kind"] != "filelist"]
        if built != [r.lower() for r in self.configured_roots()] or idx.extra.get("filelists", []) != self._expected_stamps():
            self._set_status("Index locations changed")
            return False
        self.stop_monitors()
        self.index = idx
        self._last_save_rev = idx.rev
        self._last_save_meta_rev = idx.meta_rev
        self.ready = True
        self._set_status(f"{idx.live_count():,} objects (database loaded)")
        return True

    def rebuild(self, save: bool = True) -> bool:
        """Re-index every configured root and swap the result in. Blocking."""
        if not self._build_lock.acquire(blocking=False):
            return False
        self.building = True
        self._cancel.clear()
        try:
            new = Index()
            total = [0]
            excludes = self.excludes()

            def prog(n: int, label: str = "") -> None:
                self._set_status(f"Indexing {label}... {total[0] + n:,} objects")

            for root in self.configured_roots():
                if self._cancel.is_set():
                    return False
                done = False
                if self.settings.use_mft and ntfs.is_ntfs_root(root):
                    before = len(new)
                    try:
                        access = self.open_access(root)
                        try:
                            ntfs.index_volume(new, root, excludes, lambda n, r=root: prog(n, r), self._cancel, access)
                        finally:
                            access.close()
                        done = True
                    except OSError:
                        # nothing is added to the index before the MFT read succeeds
                        done = False
                    total[0] += len(new) - before
                if not done:
                    before = len(new)
                    scan_folder(new, root, excludes, lambda n, r=root: prog(n, r), self._cancel)
                    total[0] += len(new) - before
            for fl in self.settings.filelists:
                try:
                    filelist.import_filelist(new, fl, excludes)
                except OSError as e:
                    self._set_status(f"Cannot read file list {fl}: {e}")
            new.extra["filelists"] = self._expected_stamps()
            if self._cancel.is_set():
                return False
            new.sort_in_place()
            if self._cancel.is_set():
                return False
            self.stop_monitors()
            self._fill_cancel.set()
            self.index = new
            self.ready = True
            self._set_status(f"{new.live_count():,} objects")
            if save:
                self.save()
            self.start_monitors()
            self.start_background()
            return True
        finally:
            self.building = False
            self._build_lock.release()

    def cancel_build(self) -> None:
        self._cancel.set()

    def save(self, only_if_dirty: bool = False) -> None:
        with self._save_lock:
            if only_if_dirty and not self._dirty():
                return
            try:
                self.index.save(self.settings.database_file)
                self._last_save_rev = self.index.rev
                self._last_save_meta_rev = self.index.meta_rev
            except DatabaseError as e:
                self._set_status(str(e))

    # ---- background metadata / folder sizes -----------------------------------

    def start_background(self, delay: float = 0.0) -> None:
        """Fill size/date from $MFT, compute folder sizes, and keep them fresh."""
        self._fill_cancel.set()
        cancel = self._fill_cancel = threading.Event()
        threading.Thread(target=self._fill_worker, args=(self.index, cancel, delay), daemon=True, name="fill").start()
        if self._bg_thread is None or not self._bg_thread.is_alive():
            self._bg_stop.clear()
            self._bg_thread = threading.Thread(target=self._maintenance, daemon=True, name="maintenance")
            self._bg_thread.start()

    def _fill_worker(self, index: Index, cancel: threading.Event, delay: float = 0.0) -> None:
        if delay > 0 and cancel.wait(delay):
            return
        self.filling = True
        changed = index._needs_save
        try:
            for vol, r in enumerate(index.roots):
                if r["kind"] != "ntfs" or cancel.is_set():
                    continue
                mtime, v_arr, alive = index.mtime, index.vol, index.alive
                unfetched_vol = sum(1 for i in range(len(index)) if alive[i] and v_arr[i] == vol and mtime[i] == 0.0)
                if unfetched_vol <= 5000:
                    continue
                try:
                    access = self.open_access(r["path"])
                except OSError:
                    continue
                try:
                    if mftparse.fill_metadata(index, vol, cancel, access=access) > 0:
                        changed = True
                except (OSError, mftparse.MftError):
                    pass
                finally:
                    access.close()
            if cancel.is_set():
                return
            if changed or (not index.folder_sizes_ready and self.settings.folder_sizes):
                left = [i for i in range(len(index)) if index.alive[i] and index.mtime[i] == 0.0 and index.roots[index.vol[i]]["kind"] != "filelist"]
                cap = 200000 if changed else 5000
                if left and len(left) <= cap:  # records the $MFT parser skipped (extension records)
                    index.ensure_meta(left, cancel)
                    changed = True
            if self.settings.folder_sizes and not cancel.is_set() and (not index.folder_sizes_ready or changed):
                if index.compute_folder_sizes(cancel):
                    changed = True
            if changed:
                index.touch_meta()
            if index is self.index and not cancel.is_set() and (changed or not os.path.exists(self.settings.database_file)):
                self.save()
        finally:
            self.filling = False

    def _maintenance(self) -> None:
        """Every 30 s: refresh folder sizes after changes; every 10 min: persist the database."""
        last_save = time.time()
        while not self._bg_stop.wait(30):
            idx = self.index
            if self.building or self.filling:
                continue
            if self.settings.folder_sizes and idx.folder_sizes_rev != idx.rev:
                idx.compute_folder_sizes(self._bg_stop)
            if time.time() - last_save > 600 and idx.rev != self._last_save_rev and len(idx):
                self.save()
                last_save = time.time()

    # ---- live monitoring -------------------------------------------------

    def start_monitors(self) -> None:
        self.stop_monitors()
        if not self.settings.monitor:
            return
        ex = self.excludes()
        for vol, root in enumerate(self.index.roots):
            if root["kind"] == "ntfs":
                m = ntfs.UsnMonitor(self.index, vol, ex, on_stale=self._stale, open_access=self.open_access)
            elif root["kind"] == "folder" and self.settings.monitor_folders and sys.platform == "win32":
                m = FolderWatcher(self.index, vol, ex, on_stale=self._stale)
            else:
                continue
            m.start()
            self.monitors.append(m)

    def stop_monitors(self) -> None:
        for m in self.monitors:
            m.stop()
        for m in self.monitors:
            m.join(timeout=2)
        self.monitors = []

    def _stale(self, vol: int) -> None:
        # The journal wrapped / events were lost while we were away: only a re-index is safe.
        threading.Thread(target=self.rebuild, daemon=True).start()

    def shutdown(self) -> None:
        self.cancel_build()
        self._fill_cancel.set()
        self._bg_stop.set()
        self.stop_monitors()
        if len(self.index):
            self.save(only_if_dirty=True)

    def _dirty(self) -> bool:
        idx = self.index
        return (
            idx._needs_save
            or idx.rev != self._last_save_rev
            or idx.meta_rev != self._last_save_meta_rev
            or not os.path.exists(self.settings.database_file)
        )

    # ---- searching -------------------------------------------------------

    def flags(self) -> query.Flags:
        s = self.settings
        return query.Flags(case=s.match_case, ww=s.match_whole_word, path=s.match_path, regex=s.regex)

    def record_run(self, full_path: str) -> int:
        if not self.settings.run_history_enabled:
            return 0
        cnt = self.run_history.record(full_path)
        self.index.touch_meta()
        return cnt

    def omit_paths(self, paths: list[str]) -> None:
        for p in paths:
            norm = p.replace("/", "\\").rstrip("\\").lower()
            if norm:
                self.temp_omissions.add(norm)
        self._omissions_rev += 1
        self.index.touch_meta()

    def clear_omissions(self) -> None:
        if self.temp_omissions:
            self.temp_omissions.clear()
            self._omissions_rev += 1
            self.index.touch_meta()

    def _is_omitted(self, idx: Index, i: int) -> bool:
        full = idx.full_path(i).rstrip("\\").lower()
        if full in self.temp_omissions:
            return True
        for om in self.temp_omissions:
            if full.startswith(om + "\\"):
                return True
        return False

    def _filter_spec(
        self,
        filter_name: Optional[str],
        folder_scope: Optional[tuple[str, bool]],
    ) -> tuple[str, Optional[query.Flags]]:
        s = self.settings
        ftext, fflags = "", None
        name = s.current_filter if filter_name is None else filter_name
        f = s.find_filter(name) if name else None
        if f and f.get("search"):
            ftext = f["search"]
            fflags = query.Flags(case=f.get("case", False), ww=f.get("ww", False), path=f.get("path", False), regex=f.get("regex", False))
        if folder_scope and folder_scope[0]:
            fp, subf = folder_scope
            scope_expr = f'subfolders:"{fp}"' if subf else f'parent:"{fp}"'
            ftext = f"<{ftext}> {scope_expr}" if ftext else scope_expr
        return ftext, fflags

    def can_narrow_fast(
        self,
        text: str,
        flags: Optional[query.Flags] = None,
        sort_key: Optional[str] = None,
        ascending: Optional[bool] = None,
        filter_name: Optional[str] = None,
        folder_scope: Optional[tuple[str, bool]] = None,
    ) -> bool:
        cache = self._search_cache
        if cache is None or len(cache[2]) > 100000:
            return False
        s = self.settings
        eff_flags = flags or self.flags()
        needle = query.plain_substring_query(text, eff_flags)
        if needle is None or cache[1] not in needle:
            return False
        idx = self.index
        skey = sort_key or s.sort_key
        asc = s.sort_ascending if ascending is None else ascending
        ftext, fflags = self._filter_spec(filter_name, folder_scope)
        key = (id(idx), idx.rev, eff_flags, ftext, fflags, skey, asc, self._omissions_rev, idx.meta_rev if query.sort_needs_meta(skey) else 0)
        return cache[0] == key

    def search(
        self,
        text: str,
        sort_key: Optional[str] = None,
        ascending: Optional[bool] = None,
        cancel: Optional[threading.Event] = None,
        flags: Optional[query.Flags] = None,
        filter_name: Optional[str] = None,
        folder_scope: Optional[tuple[str, bool]] = None,
    ) -> Optional[list[int]]:
        s = self.settings
        ftext, fflags = self._filter_spec(filter_name, folder_scope)
        idx = self.index
        skey = sort_key or s.sort_key
        asc = s.sort_ascending if ascending is None else ascending
        eff_flags = flags or self.flags()
        rh = self.run_history if s.run_history_enabled else None
        macros = s.custom_macros()
        needle = query.plain_substring_query(text, eff_flags)
        cache_key = (
            id(idx), idx.rev, eff_flags, ftext, fflags, skey, asc,
            self._omissions_rev, idx.meta_rev if query.sort_needs_meta(skey) else 0,
        )
        cache = self._search_cache
        if needle is not None and cache is not None and cache[0] == cache_key and cache[1] in needle:
            prev_ids = cache[2]
            if needle == cache[1]:
                return list(prev_ids)
            arr = idx.names if eff_flags.case else idx.lower
            out: list[int] = []
            for start in range(0, len(prev_ids), 32768):
                if cancel is not None and cancel.is_set():
                    return None
                chunk = prev_ids[start : start + 32768]
                out.extend(i for i in chunk if needle in arr[i])
            self._search_cache = (cache_key, needle, out)
            return out

        ids = query.search(idx, text, eff_flags, cancel, ftext, fflags, s.content_max_mb << 20, rh, macros)
        if ids is None:
            return None
        if self.temp_omissions:
            ids = [i for i in ids if not self._is_omitted(idx, i)]
        if skey == "name" and asc and idx.sorted_by_name and idx._sorted_rev == idx.rev and not self.temp_omissions:
            res = ids
        else:
            res = query.sort_results(idx, ids, skey, asc, cancel, rh, in_index_order=True)
            if res is None:
                return None
        if needle is not None:
            self._search_cache = (cache_key, needle, res)
        return res

"""Persistent run history (execution count and last-run timestamp per path)."""

from __future__ import annotations

import json
import os
import threading
import time


def _norm(path: str) -> str:
    return path.replace("/", "\\").rstrip("\\").lower() if len(path) > 3 else path.replace("/", "\\").lower()


class RunHistory:
    """Thread-safe map ``lower_path -> (count, last_run_epoch, display_path)``."""

    def __init__(self, path: str = "") -> None:
        self.path = path
        self.lock = threading.RLock()
        self._loaded = False
        self._entries: dict[str, tuple[int, float, str]] = {}

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(v, list) and len(v) >= 2:
                        cnt = int(v[0])
                        ts = float(v[1])
                        disp = str(v[2]) if len(v) >= 3 else k
                        if cnt > 0:
                            self._entries[_norm(k)] = (cnt, ts, disp)
        except (OSError, ValueError, TypeError):
            pass

    def save(self) -> None:
        if not self.path:
            return
        with self.lock:
            self._ensure_loaded()
            data = {k: [cnt, ts, disp] for k, (cnt, ts, disp) in self._entries.items() if cnt > 0}
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def record(self, full_path: str, when: float | None = None) -> int:
        ts = time.time() if when is None else when
        key = _norm(full_path)
        with self.lock:
            self._ensure_loaded()
            old = self._entries.get(key)
            cnt = (old[0] if old else 0) + 1
            self._entries[key] = (cnt, ts, full_path)
        self.save()
        return cnt

    def get(self, full_path: str) -> tuple[int, float]:
        key = _norm(full_path)
        with self.lock:
            self._ensure_loaded()
            ent = self._entries.get(key)
            return (ent[0], ent[1]) if ent else (0, 0.0)

    def count(self, full_path: str) -> int:
        return self.get(full_path)[0]

    def last_run(self, full_path: str) -> float:
        return self.get(full_path)[1]

    def set_count(self, full_path: str, count: int, when: float | None = None) -> None:
        key = _norm(full_path)
        with self.lock:
            self._ensure_loaded()
            if count <= 0:
                self._entries.pop(key, None)
            else:
                old = self._entries.get(key)
                ts = (old[1] if old and when is None else (time.time() if when is None else when))
                self._entries[key] = (count, ts, old[2] if old else full_path)
        self.save()

    def clear(self) -> None:
        with self.lock:
            self._loaded = True
            self._entries.clear()
        self.save()

    def rows(self) -> list[tuple[str, int, float]]:
        """Return ``[(display_path, count, last_run), ...]`` sorted by count desc, then recent."""
        with self.lock:
            self._ensure_loaded()
            items = [(disp, cnt, ts) for cnt, ts, disp in self._entries.values() if cnt > 0]
        items.sort(key=lambda r: (-r[1], -r[2], r[0].lower()))
        return items

    def nonempty(self) -> bool:
        with self.lock:
            self._ensure_loaded()
            return bool(self._entries)

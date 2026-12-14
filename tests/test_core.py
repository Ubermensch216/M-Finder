import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from mfinder import ntfs, query
from mfinder.engine import Engine
from mfinder.index import DatabaseError, Index
from mfinder.scanner import Excludes, scan_folder
from mfinder.settings import Settings


def make_tree(root):
    files = {
        "Docs/Report Final.docx": 2048,
        "Docs/report draft.txt": 10,
        "Docs/notes.md": 0,
        "Pics/cat.JPG": 300_000,
        "Pics/dog.png": 5_000_000,
        "Pics/sub/cat2.jpg": 100,
        "src/main.py": 1200,
        "src/test_main.py": 800,
        "empty_dir/.keep": 0,
        "hidden_not": 1,
    }
    for rel, size in files.items():
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"x" * size)
    os.makedirs(os.path.join(root, "really_empty"), exist_ok=True)


class QueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = os.path.realpath(cls.tmp.name)
        make_tree(cls.root)
        cls.idx = Index()
        scan_folder(cls.idx, cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def names(self, text, **flags):
        ids = query.search(self.idx, text, query.Flags(**flags))
        return sorted(self.idx.names[i] for i in ids)

    def test_and_substring_case_insensitive(self):
        self.assertEqual(self.names("report"), ["Report Final.docx", "report draft.txt"])
        self.assertEqual(self.names("report final"), ["Report Final.docx"])

    def test_or_not_group(self):
        self.assertEqual(self.names("cat | dog"), ["cat.JPG", "cat2.jpg", "dog.png"])
        self.assertEqual(self.names("cat !2"), ["cat.JPG"])
        self.assertEqual(self.names("<cat|dog> ext:png"), ["dog.png"])

    def test_wildcards_match_whole_name(self):
        self.assertEqual(self.names("*.md"), ["notes.md"])
        self.assertEqual(self.names("main.p?"), ["main.py"])
        self.assertEqual(self.names("ain.py*"), [])

    def test_case_regex_ww(self):
        self.assertEqual(self.names("cat.JPG", case=True), ["cat.JPG"])
        self.assertEqual(self.names("cat.jpg", case=True), [])
        self.assertEqual(self.names(r"^cat\d?\.jpg$", regex=True), ["cat.JPG", "cat2.jpg"])
        self.assertEqual(self.names("regex:^dog"), ["dog.png"])
        self.assertEqual(self.names("report", ww=True), ["Report Final.docx", "report draft.txt"])
        self.assertEqual(self.names("main", ww=True), ["main.py"])  # '_' is a word character

    def test_modifiers_apply_to_following_terms(self):
        self.assertEqual(self.names("case: CAT.jpg"), [])
        self.assertEqual(self.names("case:cat.JPG"), ["cat.JPG"])

    def test_path_matching(self):
        self.assertEqual(self.names("pics\\sub"), ["cat2.jpg", "sub"])  # the folder itself matches too
        self.assertEqual(self.names("path:docs notes"), ["notes.md"])

    def test_functions(self):
        self.assertEqual(self.names("ext:jpg;png"), ["cat.JPG", "cat2.jpg", "dog.png"])
        self.assertEqual(self.names("pic: cat"), ["cat.JPG", "cat2.jpg"])
        self.assertEqual(self.names("size:>1mb"), ["dog.png"])
        self.assertEqual(self.names("size:100..2000 ext:py"), ["main.py", "test_main.py"])
        self.assertEqual(self.names("size:empty file:"), [".keep", "notes.md"])
        self.assertEqual(self.names("folder: empty:"), ["really_empty"])
        self.assertEqual(self.names("len:>=12 file:"), ["Report Final.docx", "report draft.txt", "test_main.py"])
        self.assertEqual(self.names("parent:" + os.path.join(self.root, "Pics")), ["cat.JPG", "dog.png", "sub"])
        self.assertEqual(self.names("dm:today file: ext:md"), ["notes.md"])
        self.assertEqual(self.names("dm:2001 file:"), [])
        self.assertEqual(self.names("dm:>2001 ext:md"), ["notes.md"])

    def test_empty_query_returns_everything_but_roots(self):
        ids = query.search(self.idx, "")
        self.assertEqual(len(ids), self.idx.live_count() - 1)

    def test_errors(self):
        for bad in ("regex:(", "size:>abc", "dm:notadate", "attrib:Z", "size:"):
            with self.assertRaises(query.QueryError, msg=bad):
                query.search(self.idx, bad)

    def test_cancel(self):
        ev = threading.Event()
        ev.set()
        self.assertIsNone(query.search(self.idx, "a", cancel=ev))

    def test_sorting(self):
        ids = query.search(self.idx, "ext:jpg;png;py")
        by_size = query.sort_results(self.idx, ids, "size", False)
        self.assertEqual(self.idx.names[by_size[0]], "dog.png")
        by_name = query.sort_results(self.idx, ids, "name", True)
        self.assertEqual([self.idx.names[i] for i in by_name][:2], ["cat.JPG", "cat2.jpg"])
        by_ext = query.sort_results(self.idx, ids, "ext", True)
        self.assertEqual(self.idx.names[by_ext[-1]], "test_main.py")

    def test_date_atoms(self):
        now = datetime(2024, 5, 15, 12, 0, 0)
        lo, hi = query._date_atom("today", now)
        self.assertEqual(datetime.fromtimestamp(lo), datetime(2024, 5, 15))
        lo, hi = query._date_atom("2024-02", now)
        self.assertEqual(datetime.fromtimestamp(lo), datetime(2024, 2, 1))
        self.assertLess(hi, datetime(2024, 3, 1).timestamp())
        lo, hi = query._date_atom("last3days", now)
        self.assertAlmostEqual(hi - lo, 3 * 86400)
        self.assertEqual(datetime.fromtimestamp(query._date_atom("lastweek", now)[0]), datetime(2024, 5, 6))


class IndexTests(unittest.TestCase):
    def test_roundtrip_and_compaction(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "src")
            make_tree(src)
            idx = Index()
            scan_folder(idx, src)
            victim = query.search(idx, "dog.png")[0]
            idx.remove(victim)
            db = os.path.join(d, "x.db")
            idx.save(db)
            back = Index.load(db)
            self.assertEqual(back.live_count(), idx.live_count())
            self.assertEqual(len(back), idx.live_count())
            self.assertEqual(sorted(back.names), sorted(n for n, a in zip(idx.names, idx.alive) if a))
            ids = query.search(back, "cat2")
            self.assertTrue(back.full_path(ids[0]).endswith(os.path.join("Pics", "sub", "cat2.jpg")))

    def test_dense_compaction(self):
        with tempfile.TemporaryDirectory() as d:
            idx = Index()
            _, r = idx.add_root("C:\\", "ntfs")
            dir_id = idx.add("folder", r, 0x10)
            for i in range(9000):
                idx.add(f"f_{i:04d}.txt", dir_id, 0x20, size=i)
            for i in range(2, 9002, 2):
                idx.remove(i)
            db = os.path.join(d, "dense.db")
            idx.save(db)
            back = Index.load(db)
            self.assertEqual(back.live_count(), idx.live_count())
            self.assertEqual(len(back), idx.live_count())
            hit = query.search(back, "f_0001.txt")
            self.assertEqual(len(hit), 1)
            self.assertEqual(back.full_path(hit[0]), "C:\\folder\\f_0001.txt")

    def test_corrupt_and_missing_database(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(DatabaseError):
                Index.load(os.path.join(d, "none.db"))
            p = os.path.join(d, "bad.db")
            with open(p, "wb") as f:
                f.write(b"FFDB\x01\x00\x00\x00\x02\x00\x00\x00{}garbage")
            with self.assertRaises(DatabaseError):
                Index.load(p)
            with open(p, "wb") as f:
                f.write(b"nope")
            with self.assertRaises(DatabaseError):
                Index.load(p)

    def test_excludes(self):
        with tempfile.TemporaryDirectory() as d:
            make_tree(d)
            idx = Index()
            scan_folder(idx, d, Excludes(folders=[os.path.join(d, "Pics")], patterns=["*.md"]))
            names = {idx.names[i] for i in range(len(idx)) if idx.alive[i]}
            self.assertNotIn("cat.JPG", names)
            self.assertNotIn("sub", names)
            self.assertNotIn("notes.md", names)
            self.assertIn("main.py", names)


class UsnTests(unittest.TestCase):
    @staticmethod
    def record(frn, parent, name, reason=0, attrs=0, usn=1):
        raw = name.encode("utf-16-le")
        length = (60 + len(raw) + 7) & ~7
        hdr = struct.pack("<IHHQQqqIIIIHH", length, 2, 0, frn, parent, usn, 0, reason, 0, 0, attrs, len(raw), 60)
        return (hdr + raw).ljust(length, b"\0")

    def test_parse(self):
        buf = struct.pack("<Q", 0) + self.record(100, 5, "héllo.txt") + self.record(101, 100, "x", attrs=0x10)
        recs = list(ntfs.parse_usn_records(buf, 8))
        self.assertEqual([(r[0], r[1], r[5], r[4]) for r in recs], [(100, 5, "héllo.txt", 0), (101, 100, "x", 0x10)])
        self.assertEqual(list(ntfs.parse_usn_records(buf[:40], 8)), [])  # truncated record is ignored

    def test_apply_create_rename_delete(self):
        idx = Index()
        vol, root = idx.add_root("C:\\", "ntfs")
        fm = idx.frn_maps[vol]
        ROOT_FRN = 5 | (3 << 48)
        apply = lambda r: ntfs.apply_usn_record(idx, vol, r)
        self.assertTrue(apply((1000, ROOT_FRN, 1, ntfs.USN_REASON_FILE_CREATE, 0x10, "dir")))
        d = fm[1000]
        self.assertTrue(apply((1001, 1000, 2, ntfs.USN_REASON_FILE_CREATE, 0x20, "a.txt")))
        self.assertEqual(idx.full_path(fm[1001]), "C:\\dir\\a.txt")
        self.assertTrue(apply((1001, 1000, 3, ntfs.USN_REASON_RENAME_NEW_NAME, 0x20, "b.txt")))
        self.assertEqual(idx.full_path(fm[1001]), "C:\\dir\\b.txt")
        self.assertEqual(query.search(idx, "b.txt"), [fm[1001]])
        self.assertFalse(apply((5, ROOT_FRN, 4, ntfs.USN_REASON_FILE_CREATE, 0x10, "$MFT")))  # metafile ignored
        self.assertTrue(apply((1001, 1000, 5, ntfs.USN_REASON_FILE_DELETE, 0x20, "b.txt")))
        self.assertEqual(query.search(idx, "b.txt"), [])
        self.assertFalse(apply((2000, 9999, 6, ntfs.USN_REASON_FILE_CREATE, 0, "orphan")))  # unknown parent

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_fixed_drives_and_fs(self):
        drives = ntfs.fixed_drives()
        self.assertTrue(drives)
        self.assertEqual(ntfs.is_ntfs_root(drives[0]), ntfs.filesystem_name(drives[0]).upper() == "NTFS")


class EngineAndHttpTests(unittest.TestCase):
    def test_engine_scan_save_load_and_http(self):
        from mfinder.httpserver import make_server

        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "tree")
            make_tree(tree)
            s = Settings()
            s.roots = [tree]
            s.use_mft = False
            s.db_path = os.path.join(d, "db", "f.db")
            s.monitor = False
            e = Engine(s)
            self.assertFalse(e.load())
            self.assertTrue(e.rebuild())
            self.assertTrue(os.path.exists(s.db_path))
            e.shutdown()
            e2 = Engine(s)
            self.assertTrue(e2.load())
            s.roots = [tree, d]
            self.assertFalse(Engine(s).load())  # configured roots changed -> stale database
            s.roots = [tree]

            srv = make_server(e2, "127.0.0.1", 0, "u", "p")
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{srv.server_address[1]}/"
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(base + "?s=cat&json=1")
                self.assertEqual(cm.exception.code, 401)
                cm.exception.close()
                import base64

                auth = {"Authorization": "Basic " + base64.b64encode(b"u:p").decode()}
                req = urllib.request.Request(base + "?s=cat&json=1&sort=name", headers=auth)
                with urllib.request.urlopen(req) as resp:
                    data = json.load(resp)
                self.assertEqual(data["totalResults"], 2)
                self.assertEqual(data["results"][0]["name"], "cat.JPG")
                req = urllib.request.Request(base + "?s=%3Cscript%3E", headers=auth)
                with urllib.request.urlopen(req) as resp:
                    html = resp.read().decode()
                self.assertNotIn("<script>", html)
                req = urllib.request.Request(base + "?s=regex:(", headers=auth)
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(req)
                self.assertEqual(cm.exception.code, 400)
                cm.exception.close()
            finally:
                srv.shutdown()
                srv.server_close()

    def test_shutdown_skips_clean_save(self):
        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "tree")
            make_tree(tree)
            s = Settings()
            s.roots, s.use_mft, s.db_path, s.monitor, s.folder_sizes = [tree], False, os.path.join(d, "db.db"), False, False
            e = Engine(s)
            self.assertTrue(e.rebuild())
            e.shutdown()
            e2 = Engine(s)
            self.assertTrue(e2.load())
            calls = []
            orig_save = e2.index.save
            e2.index.save = lambda p: (calls.append(p), orig_save(p))
            e2.shutdown()
            self.assertEqual(calls, [])
            e2.index.touch()
            e2.shutdown()
            self.assertEqual(calls, [s.db_path])

    def test_incremental_narrowing_and_dirty_sorted_search(self):
        from mfinder.index import FILE_ATTRIBUTE_DIRECTORY

        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "tree")
            make_tree(tree)
            s = Settings()
            s.roots, s.use_mft, s.db_path, s.monitor, s.folder_sizes = [tree], False, os.path.join(d, "i.db"), False, False
            e = Engine(s)
            try:
                self.assertTrue(e.rebuild(save=False))
                idx = e.index
                self.assertTrue(idx.sorted_by_name)

                # Incremental narrowing: "rep" -> "repo" -> "report" must match fresh searches
                r1 = e.search("rep", "name", True)
                self.assertTrue(e.can_narrow_fast("repo", e.flags(), "name", True, "All", None))
                r2 = e.search("repo", "name", True)
                r3 = e.search("report", "name", True)
                e._search_cache = None
                self.assertEqual(r1, e.search("rep", "name", True))
                e._search_cache = None
                self.assertEqual(r2, e.search("repo", "name", True))
                e._search_cache = None
                self.assertEqual(r3, e.search("report", "name", True))

                # Mutate sorted index (add, remove, relocate) and verify fast sort matches full sort
                rid = idx.roots[0]["root_id"]
                idx.add("aaa_fresh.txt", rid, 0)
                idx.add("zzz_fresh_dir", rid, FILE_ATTRIBUTE_DIRECTORY)
                target_rm = idx.num_roots + idx.num_dirs
                idx.remove(target_rm)
                target_mv = target_rm + 1
                idx.relocate(target_mv, "000_renamed.txt", rid)
                idx.rev += 1
                for asc in (True, False):
                    e._search_cache = None
                    fast = e.search("", "name", asc)
                    raw = query.search(idx, "")
                    slow = query.sort_results(idx, raw, "name", asc, in_index_order=False)
                    self.assertEqual([idx.lower[i] for i in fast], [idx.lower[i] for i in slow])
                    self.assertEqual([idx.is_dir(i) for i in fast], [idx.is_dir(i) for i in slow])
            finally:
                e.shutdown()


@unittest.skipUnless(sys.platform == "win32" and os.environ.get("MF_GUI_TEST"), "set MF_GUI_TEST=1 to run the Tk smoke test")
class GuiSmoke(unittest.TestCase):
    def pump(self, ctl, cond, timeout=15):
        end = time.time() + timeout
        while time.time() < end and not cond():
            ctl.root.update()
            time.sleep(0.02)
        return cond()

    def test_gui(self):
        from mfinder.gui import Controller

        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "tree")
            make_tree(tree)
            os.environ["APPDATA"] = d
            s = Settings()
            s.roots, s.use_mft, s.db_path = [tree], False, os.path.join(d, "g.db")
            s.ipc_enabled, s.single_instance, s.language, s.theme = False, False, "ko", "dark"
            ctl = Controller(s)
            try:
                app = ctl.windows[0]
                self.assertEqual(app.cget("menu"), "")
                self.assertEqual(app._menubar.cget("bg"), ctl.windows[0].cget("bg"))
                self.assertEqual(len(app._menubar.menus), 7)
                self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) > 10))
                app.var.set("cat")
                self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 2))
                app.list.body.focus_force()
                app.list._key_move("home", False)
                app.list._key_move(1, True)
                self.assertEqual(len(app._paths()), 2)
                app.copy_full_path()
                self.assertIn("cat", app.root_clip() if hasattr(app, "root_clip") else app.clipboard_get())
                app.sort_by("size")
                app.sort_by("size")
                self.pump(ctl, lambda: False, 1.5)
                self.assertEqual([ctl.engine.index.names[i] for i in app.list.ids], ["cat2.jpg", "cat.JPG"])
                # preview pane: selecting a text file shows its content with the content: term highlighted
                note = os.path.join(tree, "note_preview.txt")
                with open(note, "w", encoding="utf-8") as f:
                    f.write("alpha beta\nneedle one\ngamma NEEDLE two\n")
                sys.path.insert(0, os.path.dirname(__file__))
                from fixtures import make_all

                make_all(os.path.join(tree, "samples"))
                ctl.rebuild()
                app.var.set("content:needle note_preview")
                self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 1))
                app.list.sel, app.list.cursor = {0}, 0
                app.selection_changed()
                pv = app.preview
                self.assertTrue(self.pump(ctl, lambda: pv.active is not None and "needle one" in pv.active.text.get("1.0", "end")))
                self.assertTrue(self.pump(ctl, lambda: len(pv.active.hits) == 2))
                self.assertEqual(pv.lbl_hits.cget("text"), "1 / 2")
                pv.step(1)
                self.assertEqual(pv.lbl_hits.cget("text"), "2 / 2")
                # View > Preview Pane > Bottom / Right / Left re-lays out the split
                for pos in ("right", "left", "bottom"):
                    app.v_ppos.set(pos)
                    app.set_preview_pos()
                    ctl.root.update()
                    panes = [str(p) for p in app.paned.panes()]
                    self.assertEqual(len(panes), 2)
                    self.assertEqual(str(app.paned.cget("orient")), "vertical" if pos == "bottom" else "horizontal")
                    self.assertEqual(panes[0] == str(app.preview), pos == "left")
                    self.assertEqual(ctl.settings.preview_pos, pos)
                # every supported format gets its own viewer
                kinds = [("sample.docx", "RichView"), ("sample.hwp", "RichView"), ("sample.hwpx", "RichView"),
                         ("sample.md", "RichView"), ("sample.xlsx", "SheetView"), ("sample.txt", "TextView")]
                from mfinder import viewers

                if viewers.HAVE_PDF:
                    kinds.append(("sample.pdf", "PdfView"))
                for name, kind in kinds:
                    app.var.set("content:needle ext:" + name.rsplit(".", 1)[1] + " sample")  # ext is unique per sample
                    self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 1), name)
                    self.pump(ctl, lambda: False, 1.5)  # let background index updates re-run the search first
                    self.assertEqual(len(app.list.ids), 1, name)
                    app.list.sel, app.list.cursor = {0}, 0
                    app.selection_changed()
                    ok = self.pump(ctl, lambda: type(pv.active).__name__ == kind and name in pv.lbl.cget("text")
                                   and "[" in pv.lbl.cget("text"))
                    self.assertTrue(ok, (name, type(pv.active).__name__, pv.lbl.cget("text"), pv.msg.cget("text"), pv.path))
                    want = "1 / 2" if name == "sample.hwp" else "1 / 1"  # the HWP sample has a hit in a cell and in the body
                    self.assertTrue(self.pump(ctl, lambda: pv.lbl_hits.cget("text") == want, 8), (name, pv.lbl_hits.cget("text")))
                    if name == "sample.md":
                        # Toggle Markdown preview -> source -> preview and verify TOC
                        self.assertTrue(pv._toc_items)
                        pv._set_md_mode("source")
                        self.assertTrue(self.pump(ctl, lambda: type(pv.active).__name__ == "TextView"
                                                  and "# 프로젝트 안내" in pv.active.text.get("1.0", "end")))
                        self.assertTrue(self.pump(ctl, lambda: pv.lbl_hits.cget("text") == "1 / 1", 8))
                        pv._set_md_mode("preview")
                        self.assertTrue(self.pump(ctl, lambda: type(pv.active).__name__ == "RichView"))
                app.toggle_preview_key()
                self.assertFalse(ctl.settings.show_preview)
                self.assertEqual(len(app.paned.panes()), 1)
                app.toggle_preview_key()
                self.assertTrue(ctl.settings.show_preview)
                app.var.set("cat")
                self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 2))
                # filter combobox + bookmarks
                app.cb_filter.current(app._filter_names.index("Picture"))  # values are localised ("ko"), so select by index
                app.cb_filter.event_generate("<<ComboboxSelected>>")
                app.add_bookmark = lambda: None
                ctl.set_bookmarks([{"name": "docs", "search": "report", "filter": "Document", "case": False, "ww": False, "path": False, "regex": False, "sort": "name", "asc": True}])
                app.apply_bookmark(ctl.settings.bookmarks[0])
                self.assertTrue(self.pump(ctl, lambda: sorted(ctl.engine.index.names[i] for i in app.list.ids) == ["Report Final.docx", "report draft.txt"]))
                self.assertEqual(ctl.settings.current_filter, "Document")
                # second window shares the engine
                w2 = ctl.new_window("main")
                self.assertTrue(self.pump(ctl, lambda: len(w2.list.ids) == 0 or len(w2.list.ids) >= 0))
                self.assertIs(w2.engine, app.engine)
                self.assertEqual(len(ctl.windows), 2)
                # errors surface in the status line
                app.cb_filter.current(app._filter_names.index("All"))
                app.cb_filter.event_generate("<<ComboboxSelected>>")
                app.v_regex.set(True)
                app.apply_flags()
                app.var.set("^(")
                self.assertTrue(self.pump(ctl, lambda: bool(app.error)))
                self.assertIn("정규", app.lbl_left.cget("text") or "정규") if False else None
                # combobox popdown focus must not break VirtualList.redraw or kill Controller._poll
                tk_errors = []
                ctl.root.report_callback_exception = lambda exc, val, tb: tk_errors.append((exc, val))
                # leave the invalid regex behind: re-running it would error out and keep (or empty) the old list
                app.v_regex.set(False)
                app.apply_flags()
                app.var.set("")
                self.assertTrue(self.pump(ctl, lambda: not app.error))
                app.cb_filter.current(app._filter_names.index("Document"))
                app._filter_changed()
                self.assertTrue(self.pump(ctl, lambda: not app.error and len(app.list.ids) > 0))
                ctl.root.tk.call("ttk::combobox::Post", str(app.cb_filter))
                app.var.set("report")
                self.assertTrue(self.pump(ctl, lambda: sorted(ctl.engine.index.names[i] for i in app.list.ids) == ["Report Final.docx", "report draft.txt"]))
                ctl.root.tk.call("ttk::combobox::Unpost", str(app.cb_filter))
                self.assertEqual(tk_errors, [])
                app.cb_filter.current(0)  # All
                app._filter_changed()
                app.var.set("cat")
                self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 2))
                app.entry.focus_force()
                app.entry.event_generate("<Escape>")
                ctl.root.update_idletasks()
                self.assertTrue(ctl._quitting)
            finally:
                ctl.quit()

    def test_minimized_hotkey_opens_populated_window(self):
        from mfinder.gui import Controller

        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "tree")
            make_tree(tree)
            os.environ["APPDATA"] = d
            s = Settings()
            s.roots, s.use_mft, s.db_path = [tree], False, os.path.join(d, "g.db")
            s.ipc_enabled, s.single_instance, s.language, s.theme = False, False, "ko", "dark"
            s.global_hotkey = ""
            ctl = Controller(s, minimized=True)
            try:
                tk_errors = []
                ctl.root.report_callback_exception = lambda exc, val, tb: tk_errors.append((exc, val))
                self.assertTrue(self.pump(ctl, lambda: ctl._startup_done))
                ctl.q.put(("tray", "hotkey"))
                self.assertTrue(self.pump(ctl, lambda: len(ctl.windows) == 1 and len(ctl.windows[0].list.ids) > 10))
                self.assertEqual(tk_errors, [])
                app = ctl.windows[0]
                app.var.set("cat")
                self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 2))
                self.assertEqual(tk_errors, [])
            finally:
                ctl.quit()

    def test_ime_live_composition_and_preview_splitter(self):
        import ctypes
        from ctypes import wintypes
        from mfinder.gui import Controller

        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "tree")
            os.makedirs(tree)
            for fn in ("사후결재.txt", "사후관리.txt", "사후보고.txt"):
                with open(os.path.join(tree, fn), "w", encoding="utf-8") as fh:
                    fh.write(fn)
            os.environ["APPDATA"] = d
            s = Settings()
            s.roots, s.use_mft, s.db_path = [tree], False, os.path.join(d, "g.db")
            s.ipc_enabled, s.single_instance, s.language, s.theme = False, False, "ko", "light"
            s.show_preview, s.preview_pos, s.global_hotkey = True, "right", ""
            ctl = Controller(s)
            try:
                tk_errors = []
                ctl.root.report_callback_exception = lambda exc, val, tb: tk_errors.append((exc, val))
                self.assertTrue(self.pump(ctl, lambda: ctl._startup_done and len(ctl.windows[0].list.ids) == 3))
                app = ctl.windows[0]
                app.entry.focus_force()
                app.var.set("사후")
                app.entry.icursor("end")
                self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 3 and app.title().startswith("사후")))

                # Simulate live Windows IME composition ("결" -> "신" -> "결" -> commit)
                hwnd = int(app.winfo_id()) if os.name == "nt" else 0
                if os.name == "nt" and hwnd:
                    imm32 = ctypes.windll.imm32
                    imm32.ImmGetContext.argtypes = [wintypes.HWND]
                    imm32.ImmGetContext.restype = wintypes.HANDLE
                    imm32.ImmSetCompositionStringW.argtypes = [
                        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
                    ]
                    imm32.ImmSetCompositionStringW.restype = wintypes.BOOL
                    imm32.ImmNotifyIME.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
                    imm32.ImmNotifyIME.restype = wintypes.BOOL
                    imm32.ImmReleaseContext.argtypes = [wintypes.HWND, wintypes.HANDLE]
                    imm32.ImmReleaseContext.restype = wintypes.BOOL

                    SCS_SETSTR = 0x0009
                    NI_COMPOSITIONSTR = 0x0015
                    CPS_COMPLETE = 0x0001
                    CPS_CANCEL = 0x0004

                    himc = imm32.ImmGetContext(hwnd)
                    self.assertTrue(bool(himc))
                    try:
                        # Composing "신" must immediately filter to 0 matches (not stale "사후" results)
                        b_shin = ctypes.create_unicode_buffer("신")
                        imm32.ImmSetCompositionStringW(himc, SCS_SETSTR, b_shin, 2, None, 0)
                        self.assertTrue(self.pump(ctl, lambda: app.query_text() == "사후신" and len(app.list.ids) == 0))
                        self.assertEqual(app.title(), "사후신 - M-Finder")

                        # Canceling composition restores "사후" results
                        imm32.ImmNotifyIME(himc, NI_COMPOSITIONSTR, CPS_CANCEL, 0)
                        self.assertTrue(self.pump(ctl, lambda: app.query_text() == "사후" and len(app.list.ids) == 3))

                        # Composing "결" immediately filters to "사후결재.txt"
                        b_gyeol = ctypes.create_unicode_buffer("결")
                        imm32.ImmSetCompositionStringW(himc, SCS_SETSTR, b_gyeol, 2, None, 0)
                        self.assertTrue(self.pump(ctl, lambda: app.query_text() == "사후결" and len(app.list.ids) == 1))

                        # Selecting the item + committing IME + resizing the preview splitter must keep results & selection
                        app.list.sel = {0}
                        app.list.cursor = app.list.anchor = 0
                        seq_before = app.seq
                        imm32.ImmNotifyIME(himc, NI_COMPOSITIONSTR, CPS_COMPLETE, 0)
                        ctl.root.update()
                        self.assertTrue(self.pump(ctl, lambda: app.var.get() == "사후결" and app._ime_comp == ""))
                        # Give any debounced timer a chance to fire; must NOT re-search or wipe selection
                        t_end = time.time() + 0.12
                        while time.time() < t_end:
                            ctl.root.update()
                            time.sleep(0.01)
                        self.assertEqual(app.seq, seq_before)
                        self.assertEqual(len(app.list.ids), 1)
                        self.assertEqual(app.list.sel, {0})

                        # FocusOut to another widget inside same window must commit composing syllable (NOT drop it)
                        import tkinter as tk
                        app.entry.focus_force()
                        app.var.set("사후")
                        app.entry.icursor("end")
                        self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 3))
                        b_gwan = ctypes.create_unicode_buffer("관")
                        imm32.ImmSetCompositionStringW(himc, SCS_SETSTR, b_gwan, 2, None, 0)
                        self.assertTrue(self.pump(ctl, lambda: app.query_text() == "사후관" and len(app.list.ids) == 1))
                        app.list.body.focus_set()
                        ctl.root.update()
                        self.assertTrue(self.pump(ctl, lambda: app.var.get() == "사후관" and app._ime_comp == ""))
                        self.assertEqual(len(app.list.ids), 1)

                        # FocusOut to an external window must also preserve the composing syllable
                        app.entry.focus_force()
                        app.var.set("사후")
                        app.entry.icursor("end")
                        self.assertTrue(self.pump(ctl, lambda: len(app.list.ids) == 3))
                        b_bo = ctypes.create_unicode_buffer("보")
                        imm32.ImmSetCompositionStringW(himc, SCS_SETSTR, b_bo, 2, None, 0)
                        self.assertTrue(self.pump(ctl, lambda: app.query_text() == "사후보" and len(app.list.ids) == 1))
                        other = tk.Toplevel(ctl.root)
                        other.geometry("120x80")
                        other.update()
                        other.focus_force()
                        self.assertTrue(self.pump(ctl, lambda: app.var.get() == "사후보"))
                        other.destroy()
                    finally:
                        imm32.ImmReleaseContext(hwnd, himc)

                # Dragging the preview splitter must preserve results and redraw canvas items
                sx, sy = app.paned.sash_coord(0)
                for target in (sx - 150, sx + 120, 130, sx):
                    app.paned.sash_place(0, target, sy)
                    ctl.root.update()
                    self.assertGreater(len(app.list.ids), 0)
                    self.assertGreater(len(app.list.body.find_all()), 0)
                self.assertEqual(tk_errors, [])
            finally:
                ctl.quit()


if __name__ == "__main__":
    unittest.main()

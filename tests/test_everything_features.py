import importlib
import os
import pkgutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from mfinder import filelist, fmt, query, winshell
from mfinder.engine import Engine
from mfinder.gui_dialogs import build_advanced_query, compute_batch_rename
from mfinder.index import Index
from mfinder.runhistory import RunHistory
from mfinder.scanner import scan_folder
from mfinder.settings import Settings


class EverythingBenchmarkTests(unittest.TestCase):
    def test_duplicates_hierarchy_and_modifiers(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.realpath(d)
            os.makedirs(os.path.join(root, "ProjA", ".git"))
            os.makedirs(os.path.join(root, "ProjB", "sub"))
            os.makedirs(os.path.join(root, "Lonely"))

            files = {
                "ProjA/readme.md": b"hello",
                "ProjB/readme.md": b"world!",        # duplicate name with ProjA/readme.md (different size)
                "ProjA/twin_a.bin": b"1234567890",    # duplicate size (10 bytes) with twin_b.bin
                "ProjB/twin_b.bin": b"abcdefghij",
                "ProjA/Makefile": b"all:\n",          # no extension
                "ProjB/Makefile_bak": b"x",           # no extension, unique size (1 byte)
                "ProjA/report.docx": b"abc",          # duplicate stem "report" with report.pdf
                "ProjB/report.pdf": b"abcd",
                "ProjA/École-Naïve_v1.txt": "UTF16TEXT".encode("utf-16-le"),
                "ProjB/star_file.txt": b"UTF8TEXT",
            }
            for rel, content in files.items():
                p = os.path.join(root, *rel.split("/"))
                with open(p, "wb") as fh:
                    fh.write(content)
            # Align mtime on twin_a.bin and twin_b.bin for dmdupe:
            fixed_t = 1_710_000_123.0
            os.utime(os.path.join(root, "ProjA", "twin_a.bin"), (fixed_t, fixed_t))
            os.utime(os.path.join(root, "ProjB", "twin_b.bin"), (fixed_t, fixed_t))
            # Make all other files have distinct timestamps
            for k, rel in enumerate(files):
                if "twin_" not in rel:
                    t = 1_700_000_000.0 + k * 60
                    os.utime(os.path.join(root, *rel.split("/")), (t, t))

            idx = Index()
            scan_folder(idx, root)

            names = lambda q, **fl: sorted(idx.names[i] for i in query.search(idx, q, query.Flags(**fl)))

            # Duplicate & Unique functions
            self.assertEqual(names("dupe: file:"), ["readme.md", "readme.md"])
            self.assertEqual(names("sizedupe:"), ["Makefile", "readme.md", "twin_a.bin", "twin_b.bin"])  # 5-byte and 10-byte pairs
            self.assertEqual(names("sizedupe:10"), ["twin_a.bin", "twin_b.bin"])
            self.assertEqual(names("sizedupe:>100"), [])
            self.assertEqual(names("dmdupe: file:"), ["twin_a.bin", "twin_b.bin"])
            self.assertIn("report.docx", names("namepartdupe: file:"))
            self.assertIn("report.pdf", names("namepartdupe: file:"))
            self.assertNotIn("readme.md", names("unique: file:"))
            self.assertIn("Makefile", names("unique: file:"))

            # Child & hierarchy functions
            self.assertEqual(names("child:.git"), ["ProjA"])
            self.assertEqual(names("child:*.pdf"), ["ProjB"])
            self.assertEqual(names("childcount:0"), [".git", "Lonely", "sub"])
            self.assertEqual(names("childfoldercount:1 root:"), ["ProjA", "ProjB"])
            self.assertEqual(names("childfilecount:>=4"), ["ProjA", "ProjB"])
            self.assertEqual(names("root:"), ["Lonely", "ProjA", "ProjB"])
            self.assertEqual(names("parents:1"), ["Lonely", "ProjA", "ProjB"])
            self.assertIn("twin_b.bin", names(f'subfolders:"{os.path.join(root, "ProjB")}"'))
            self.assertNotIn("twin_a.bin", names(f'subfolders:"{os.path.join(root, "ProjB")}"'))

            # Extensionless, stem, pathpart, pathlen, != operator, pastNdays
            self.assertEqual(names("noext:"), ["Makefile", "Makefile_bak"])
            self.assertEqual(names("wfn: stem:report file:"), ["report.docx", "report.pdf"])
            self.assertIn("twin_a.bin", names("pathpart:proja file:"))
            self.assertEqual(names("size:!=10 twin_"), [])
            self.assertTrue(names("pathlen:>10 file:"))
            self.assertTrue(names("rc:past36500days file:"))

            # Diacritics, punctuation, whitespace, prefix, suffix, literal wildcards
            self.assertEqual(names("nodiacritics:ecole"), ["École-Naïve_v1.txt"])
            self.assertEqual(names("nodiacritics: ignorepunc: ecolenaivev1txt"), ["École-Naïve_v1.txt"])
            self.assertEqual(names("prefix:Make"), ["Makefile", "Makefile_bak"])
            self.assertEqual(names("suffix:_bak"), ["Makefile_bak"])
            self.assertEqual(names("star*file.txt"), ["star_file.txt"])  # wildcard matches '_'
            self.assertEqual(names("nowildcards:star*file.txt"), [])  # literal '*' matches nothing

            # Encoding-specific content functions
            self.assertEqual(names("utf16content:UTF16TEXT"), ["École-Naïve_v1.txt"])
            self.assertEqual(names("utf8content:UTF16TEXT"), [])
            self.assertEqual(names("utf8content:UTF8TEXT"), ["star_file.txt"])

    def test_filelistfilename_and_frn(self):
        with tempfile.TemporaryDirectory() as d:
            efu = os.path.join(d, "archive_backup.efu")
            with open(efu, "w", encoding="utf-8-sig", newline="") as f:
                f.write('Filename,Size,Date Modified,Date Created,Attributes\r\n"X:\\vault\\secret.pdf",512,,,32\r\n')
            idx = Index()
            filelist.import_filelist(idx, efu)
            vol, r = idx.add_root("C:\\", "ntfs")
            fid = idx.add("mft_item.txt", r, 0x20, size=42, frn=(3 << 48) | 0x1234, vol=vol)
            self.assertEqual(sorted(idx.names[i] for i in query.search(idx, "filelistfilename:archive")), ["secret.pdf", "vault"])
            self.assertEqual([idx.names[i] for i in query.search(idx, "filelistfilename:nope")], [])
            self.assertEqual(query.search(idx, "frn:0x1234"), [fid])

    def test_run_history_custom_macros_omissions_and_sorts(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.realpath(d)
            tree = os.path.join(root, "tree")
            os.makedirs(os.path.join(tree, "sub"))
            p1 = os.path.join(tree, "alpha.py")
            p2 = os.path.join(tree, "sub", "beta.rs")
            p3 = os.path.join(tree, "gamma.txt")
            for p, b in ((p1, b"print(1)"), (p2, b"fn main(){}"), (p3, b"notes")):
                with open(p, "wb") as fh:
                    fh.write(b)

            s = Settings()
            s.roots = [tree]
            s.use_mft = False
            s.monitor = False
            s.db_path = os.path.join(root, "idx.db")
            s.filters.append({"name": "Code", "search": "ext:py;rs", "macro": "code", "case": False, "ww": False, "path": False, "regex": False})
            # Cyclic macro guard test
            s.filters.append({"name": "Loop", "search": "loop: ext:txt", "macro": "loop"})
            e = Engine(s)
            self.assertTrue(e.rebuild())
            try:
                # Custom filter macro
                self.assertEqual(sorted(e.index.names[i] for i in e.search("code:")), ["alpha.py", "beta.rs"])
                self.assertEqual([e.index.names[i] for i in e.search("code:beta")], ["beta.rs"])
                # a self-referencing macro must not recurse forever; the inner reference is treated as literal text
                self.assertEqual([e.index.names[i] for i in e.search("loop:")], [])

                # Run history
                self.assertEqual(e.record_run(p2), 1)
                self.assertEqual(e.record_run(p2), 2)
                self.assertEqual(e.record_run(p1), 1)
                self.assertEqual([e.index.names[i] for i in e.search("runcount:>=2")], ["beta.rs"])
                self.assertEqual(sorted(e.index.names[i] for i in e.search("daterun:today")), ["alpha.py", "beta.rs"])
                by_rc = e.search("file:", sort_key="run_count", ascending=False)
                self.assertEqual([e.index.names[i] for i in by_rc], ["beta.rs", "alpha.py", "gamma.txt"])

                # Reload persistence of RunHistory
                rh2 = RunHistory(e.run_history.path)
                self.assertEqual(rh2.count(p2), 2)

                # Folder scope (recursive vs direct)
                self.assertEqual([e.index.names[i] for i in e.search("file:", folder_scope=(tree, False))], ["alpha.py", "gamma.txt"])
                self.assertEqual(sorted(e.index.names[i] for i in e.search("file:", folder_scope=(tree, True))), ["alpha.py", "beta.rs", "gamma.txt"])

                # Temporary omissions (file + folder subtree)
                e.omit_paths([p3, os.path.join(tree, "sub")])
                self.assertEqual([e.index.names[i] for i in e.search("")], ["alpha.py"])
                e.clear_omissions()
                self.assertIn("beta.rs", [e.index.names[i] for i in e.search("")])

                # Extended sort keys
                for skey in ("ctime", "atime", "attrib", "path_len"):
                    res = e.search("file:", sort_key=skey, ascending=True)
                    self.assertEqual(len(res), 3)
            finally:
                e.shutdown()

    def test_advanced_query_builder_and_batch_rename_and_fmt(self):
        q = build_advanced_query(
            all_words="annual summary",
            exact_phrase="Q4 final",
            any_words="2025 2026",
            none_words="draft temp",
            extensions=".pdf, docx",
            folder=r"C:\Docs",
            subfolders=True,
            item_type="files",
            size_min="10",
            size_max="500",
            size_unit="KB",
            date_preset="thisyear",
            content="revenue target",
            dupe_mode="sizedupe:",
        )
        self.assertIn("file:", q)
        self.assertIn('"Q4 final"', q)
        self.assertIn("<2025 | 2026>", q)
        self.assertIn("!draft !temp", q)
        self.assertIn("ext:pdf;docx", q)
        self.assertIn('subfolders:"C:\\Docs"', q)
        self.assertIn("size:10kb..500kb", q)
        self.assertIn("dm:thisyear", q)
        self.assertIn('content:"revenue target"', q)
        self.assertIn("sizedupe:", q)
        # Ensure the generated query parses cleanly!
        self.assertIsNotNone(query.parse(q))

        renamed = compute_batch_rename(
            [("IMG_001.JPG", False), ("IMG_002.JPG", False), ("Vacation Pics", True)],
            find="img_",
            replace="photo-",
            match_case=False,
            prefix="2026_",
            suffix="_ok",
            case_mode="lower",
            number=True,
            start_num=5,
        )
        self.assertEqual(renamed, ["2026_photo-001_ok_05.jpg", "2026_photo-002_ok_06.jpg", "2026_vacation pics_ok_07"])

        self.assertEqual(fmt.format_size(0, "kb"), "0 KB")
        self.assertEqual(fmt.format_size(1536, "bytes"), "1,536 B")
        self.assertEqual(fmt.format_size(1536, "auto"), "1.5 KB")
        self.assertEqual(fmt.format_attribs(0x20 | 0x02 | 0x01), "RHA")
        self.assertEqual(fmt.split_stem("archive.tar.gz"), "archive.tar")
        self.assertEqual(fmt.split_stem(".gitignore"), ".gitignore")

    def test_silent_copy_move_and_clipboard(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "src")
            dst = os.path.join(d, "dst")
            os.makedirs(src)
            os.makedirs(dst)
            f1 = os.path.join(src, "a.txt")
            with open(f1, "w") as fh:
                fh.write("hello")
            self.assertTrue(winshell.copy_or_move([f1], dst, move=False, silent=True))
            self.assertTrue(os.path.isfile(os.path.join(dst, "a.txt")))
            self.assertTrue(os.path.isfile(f1))
            dst2 = os.path.join(d, "dst2")
            os.makedirs(dst2)
            self.assertTrue(winshell.copy_or_move([f1], dst2, move=True, silent=True))
            self.assertTrue(os.path.isfile(os.path.join(dst2, "a.txt")))
            self.assertFalse(os.path.exists(f1))
            if sys.platform == "win32":
                self.assertTrue(winshell.clipboard_files([os.path.join(dst, "a.txt")], cut=False))

    def test_build_exe_exclusions_do_not_break_pymupdf_or_mfinder(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "packaging"))
        import build_exe

        blocked = set(build_exe.HEAVY) | {"unittest", "pydoc", "setuptools", "pip", "test"}

        class Blocker:
            def find_spec(self, name, path, target=None):
                for b in blocked:
                    if name == b or name.startswith(b + "."):
                        raise ModuleNotFoundError(f"Excluded by build_exe.HEAVY: {name}")
                return None

        # Clear cached pymupdf so its top-level imports are re-verified under Blocker
        saved = {k: v for k, v in sys.modules.items() if k == "pymupdf" or k.startswith("pymupdf.")}
        for k in list(saved):
            if not k.endswith(("_mupdf", "_extra")):  # C extensions cannot be unloaded
                sys.modules.pop(k, None)
        blocker = Blocker()
        sys.meta_path.insert(0, blocker)
        try:
            import pymupdf
            import mfinder

            for modinfo in pkgutil.walk_packages(mfinder.__path__, "mfinder."):
                if not modinfo.name.endswith("__main__"):
                    importlib.import_module(modinfo.name)
            doc = pymupdf.open()
            page = doc.new_page(width=64, height=64)
            page.insert_text((10, 20), "ok")
            jpg_bytes = page.get_pixmap().tobytes("jpeg")
            doc.close()

            from mfinder.viewers import image

            raster = image._mu_decode(jpg_bytes, "JPEG")
            self.assertEqual((raster.width, raster.height), (64, 64))
            ppm = raster.ppm(32, 32)
            self.assertTrue(ppm.startswith(b"P6"))
            self.assertGreaterEqual(len(ppm), 32 * 32 * 3)
        finally:
            sys.meta_path.remove(blocker)
            sys.modules.update(saved)


if __name__ == "__main__":
    unittest.main()

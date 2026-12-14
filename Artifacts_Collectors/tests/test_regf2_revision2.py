"""Round LIC registry part 2, revision 2 (0.2.47): nothing a parse made is left behind.

The review of regf2 found temporary files that outlive the parse that made them,
silently. Each is pinned here; every check runs with the temporary folder pointed at a
private one (tempfile.tempdir), so what is left is what this parse left:

1. amcacheparser's live route writes the NtSaveKeyEx export to a private snapshot file
   (amcache_live_*) and opens it with crow_regf. When the snapshot cannot be opened
   (the reviewer's repro: a file-like export holding "regf" and zeros), the error still
   surfaces, the snapshot folder is removed, and the parser's sqlite database is closed
   (the file can be deleted).
2. app_acquisition's ImageSource.close removes its folder of hive copies with
   crow_regf.remove_tree semantics: gone once the RegistryView reading them is released;
   while a view still holds one, a WARNING names the folder - never silent.
3. The offline AmCache chain (offline_AmCacheClaw.run_offline_amcache, parser_invoker's
   entry) closes its sqlite database: Target_Artifacts/amcache.db can be deleted once
   the parse returns (each case left it open in %TEMP% before).

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf2_revision2.py
"""
import contextlib
import io
import logging
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402
import regf2_capture as cap  # noqa: E402


class _FileHandle(object):
    """The shape of amcacheparser's NTFileLikeObject (the live export), over a regular file."""

    def __init__(self, path):
        self.f = open(path, "rb")
        self.max_size = os.path.getsize(path)
        self.closed = False

    def seek(self, off, whence=0):
        return self.f.seek(off, whence)

    def tell(self):
        return self.f.tell()

    def read(self, size=None):
        return self.f.read(-1 if size is None else size)

    def close(self):
        self.closed = True
        self.f.close()


class PrivateTemp(unittest.TestCase):
    """Each test gets its own temporary folder as tempfile's, and checks what is left in it."""

    def setUp(self):
        fx.crow_regf()
        self.outer = tempfile.mkdtemp(prefix="regf2_rev2_")
        self.temp = os.path.join(self.outer, "temp")
        os.makedirs(self.temp)
        self.saved = tempfile.tempdir
        tempfile.tempdir = self.temp
        self.case = cap.machine_case(os.path.join(self.outer, "case"))

    def tearDown(self):
        tempfile.tempdir = self.saved
        shutil.rmtree(self.outer, ignore_errors=True)

    def left(self, prefix):
        return sorted(n for n in os.listdir(self.temp) if n.startswith(prefix))


class AmcacheLiveSnapshot(PrivateTemp):

    def test_a_snapshot_that_cannot_be_opened_is_removed_and_said(self):
        from Artifacts_Collectors import amcacheparser as amc
        hive = os.path.join(self.case, "live_acquisition", "AmCache", "Amcache.hve")
        bad = os.path.join(self.outer, "export.bin")
        with open(bad, "wb") as handle:
            handle.write(b"regf" + b"\x00" * 8188)
        db = os.path.join(self.outer, "live.db")
        with contextlib.redirect_stdout(io.StringIO()):
            parser = amc.AmcacheParser(hive, db, offline_mode=True)
        export = _FileHandle(bad)
        parser.handle = export
        parser.offline_mode = False
        raised = None
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                parser.parse()
        except Exception as exc:                          # noqa: BLE001
            raised = exc
        finally:
            if not export.closed:
                export.close()
        self.assertIsNotNone(raised, "a snapshot that is not a hive was parsed without an error")
        self.assertTrue(str(raised).strip(), "the error says nothing")
        self.assertEqual(self.left("amcache_live_"), [], "the snapshot folder is left behind")
        if os.path.exists(db):
            os.remove(db)                                 # the parser's sqlite connection is closed


class ImageSourceClose(PrivateTemp):

    def make_source(self):
        from Artifacts_Collectors.app_acquisition import sources

        class Accessor(object):
            def close(self):
                pass
        src = object.__new__(sources.ImageSource)
        src._tmp = tempfile.mkdtemp(prefix="crow_app_hives_")
        src.accessor = Accessor()
        src.kind = "image"
        copy = os.path.join(src._tmp, "SOFTWARE")
        shutil.copyfile(os.path.join(self.case, "live_acquisition", "Registry_Hives", "SOFTWARE"), copy)
        src.hive_file = lambda rel: copy if rel.endswith("SOFTWARE") else None
        src.user_profiles = lambda: []
        return sources, src

    def test_close_is_never_silent_and_removes_the_copies_once_released(self):
        sources, src = self.make_source()
        from Artifacts_Collectors.app_acquisition.registry import RegistryView
        view = RegistryView(src)
        self.assertTrue(view.exists("SOFTWARE", "Microsoft\\Windows\\CurrentVersion\\Run"))
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("regf2.marker").warning("marker")     # assertLogs needs one record
            sources.ImageSource.close(src)
        if os.path.exists(src._tmp):
            named = [r for r in logs.records if r.levelno >= logging.WARNING and src._tmp in r.getMessage()]
            self.assertTrue(named, "the hive copies were left in %s without a warning naming the folder"
                            % src._tmp)
        view.close()
        sources.ImageSource.close(src)
        self.assertFalse(os.path.exists(src._tmp), "the hive copies outlive the released view")


class OfflineAmcacheClosesItsDatabase(PrivateTemp):

    def test_amcache_db_can_be_deleted_after_the_offline_parse(self):
        from Artifacts_Collectors.offline_parsers import offline_AmCacheClaw as oac
        with contextlib.redirect_stdout(io.StringIO()):
            result = oac.run_offline_amcache(case_path=self.case)
        self.assertTrue((result or {}).get("success"), result)
        db = os.path.join(self.case, "Target_Artifacts", "amcache.db")
        self.assertTrue(os.path.isfile(db))
        os.remove(db)                                     # PermissionError while a connection is open
        shutil.rmtree(self.case)
        self.assertFalse(os.path.exists(self.case))


if __name__ == "__main__":
    unittest.main()

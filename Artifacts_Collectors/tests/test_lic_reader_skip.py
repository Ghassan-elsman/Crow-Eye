"""Round LIC (acting TA, 12-10): a missing pinned reader skips, naming it,
and never hides a real failure.

A Python without the libyal readers Crow-Eye/requirements.txt pins (pyewf,
pyvhdi, pyvmdk, pyvsgpt, pyfsntfs, pyfsfat, pyfsext) cannot run this tree's
image chain: a blocked run's test skips and names each missing reader. A
Python whose dissect.target cannot import its container, volume and file
system modules (msgpack missing) cannot run the e19fbfe chain: the open run
skips and names the import error. What is checked here:

  present     every reader importable: the blocked run goes ahead, exactly as
              before (the child is started), and the open run is not refused
  missing     the test skips; the reason names the missing reader(s) and the
              pins, and no other reader
  broken      a reader that is there but fails to load is named with its error
  the probe   the real check, in a child started as the runs are, tells a
              module that imports from one that does not (a probe that called
              everything missing would turn every test into a skip)

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_reader_skip.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

PINS = "Crow-Eye/requirements.txt"
NO_MSGPACK = "ModuleNotFoundError: No module named 'msgpack'"


class _Ran(Exception):
    """Raised by the stand-in for subprocess.run: the run went ahead."""


def _absent(*names):
    return {n: "ModuleNotFoundError: No module named '%s'" % n for n in names}


class ABlockedRunSkipsOnlyWhenAReaderIsMissing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lic_guard_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.calls = []
        patches = [mock.patch.object(fx, "session", lambda: (self.tmp, {}, {})),
                   mock.patch.object(subprocess, "run", self._fake_run)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.what = ["image:guard-%d" % id(self)]

    def _fake_run(self, cmd, *args, **kwargs):
        self.calls.append(list(cmd))
        raise _Ran()

    def test_every_reader_importable_the_run_goes_ahead(self):
        with mock.patch.object(fx, "import_errors", lambda names: {}):
            with self.assertRaises(_Ran):
                fx.run(True, self.what)
        self.assertEqual(1, len(self.calls), "the blocked run was not started")
        self.assertIn("--block-agpl", self.calls[0])
        self.assertIn(self.what[0], self.calls[0])

    def test_a_missing_reader_skips_and_is_named(self):
        with mock.patch.object(fx, "import_errors", lambda names: _absent("pyewf")):
            with self.assertRaises(unittest.SkipTest) as cm:
                fx.run(True, self.what)
        why = str(cm.exception)
        self.assertIn("pyewf not installed", why)
        self.assertIn(PINS, why)
        for other in fx.READERS[1:]:
            self.assertNotIn(other, why)
        self.assertEqual([], self.calls, "a run was started without its reader")

    def test_every_missing_reader_is_named(self):
        with mock.patch.object(fx, "import_errors", lambda names: _absent(*names)):
            with self.assertRaises(unittest.SkipTest) as cm:
                fx.run(True, self.what)
        why = str(cm.exception)
        for name in ("pyewf", "pyvhdi", "pyvmdk", "pyvsgpt", "pyfsntfs", "pyfsfat", "pyfsext"):
            self.assertIn(name, why)
        self.assertIn("not installed", why)

    def test_a_reader_that_fails_to_load_is_named_with_its_error(self):
        broken = {"pyfsext": "ImportError: DLL load failed while importing pyfsext"}
        with mock.patch.object(fx, "import_errors", lambda names: broken):
            with self.assertRaises(unittest.SkipTest) as cm:
                fx.run(True, self.what)
        why = str(cm.exception)
        self.assertIn("pyfsext cannot be imported", why)
        self.assertIn("DLL load failed", why)
        self.assertNotIn("not installed", why)

    def test_the_readers_checked_are_the_pinned_ones(self):
        with open(os.path.join(fx.CROW_EYE, "requirements.txt"), encoding="utf-8") as fh:
            pins = fh.read()
        for name in fx.READERS:
            self.assertIn("lib%s-python==" % name[2:], pins, name)


class TheOpenRunSkipsOnlyWhenDissectCannotLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lic_guard_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tree = os.path.join(self.tmp, "snapshot", "Crow-Eye")
        os.makedirs(os.path.join(self.tree, "Artifacts_Collectors"))
        saved = fx._SESSION.pop("old_engine", None)
        self.addCleanup(self._restore, saved)
        patches = [mock.patch.object(fx, "find_old_engine", lambda: (self.tree, None)),
                   mock.patch.object(fx, "session", lambda: (self.tmp, {}, {})),
                   mock.patch.object(fx, "_check_engine", lambda tree: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def _restore(saved):
        fx._SESSION.pop("old_engine", None)
        if saved is not None:
            fx._SESSION["old_engine"] = saved

    def test_dissect_importable_the_engine_is_given(self):
        with mock.patch.object(fx, "import_errors", lambda names: {}):
            engine, why = fx.old_engine()
            fx.skip_unless_old_engine()
        self.assertIsNone(why)
        self.assertTrue(engine and os.path.isdir(os.path.join(engine, "Artifacts_Collectors")))

    def test_msgpack_missing_skips_and_names_the_import_error(self):
        fail = {n: NO_MSGPACK for n in fx.OLD_ENGINE_MODULES}
        with mock.patch.object(fx, "import_errors", lambda names: dict(fail)):
            with self.assertRaises(unittest.SkipTest) as cm:
                fx.skip_unless_old_engine()
        why = str(cm.exception)
        self.assertIn("No module named 'msgpack'", why)
        for name in ("dissect.target.container", "dissect.target.volume"):
            self.assertIn(name, why)
        self.assertNotIn("not installed", why, "dissect.target is installed: msgpack is not")
        self.assertNotIn(PINS, why, "dissect.target is the old engine's, not pinned in this tree")
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, "old-engine")),
                         "the snapshot was copied for a run that cannot import its chain")


class TheProbeTellsPresentFromMissing(unittest.TestCase):
    def test_a_module_that_imports_is_not_reported(self):
        errors = fx.import_errors(["json", "zlib", "lic_guard_no_such_module"])
        self.assertEqual(["lic_guard_no_such_module"], sorted(errors))
        self.assertTrue(fx._not_installed("lic_guard_no_such_module",
                                          errors["lic_guard_no_such_module"]),
                        errors["lic_guard_no_such_module"])

    def test_the_probe_runs_as_a_run_does(self):
        # a run is started with -I: nothing the parent added to sys.path
        # (this folder) is visible to it, so lic_fixture itself is not there
        self.assertIn(HERE, sys.path)
        errors = fx.import_errors(["lic_fixture"])
        self.assertIn("lic_fixture", errors)


if __name__ == "__main__":
    unittest.main()

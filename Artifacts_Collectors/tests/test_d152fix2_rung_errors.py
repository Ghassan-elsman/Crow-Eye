"""D152-FIX2 (M1, M2, L8): a failed rung says Windows' words, never a path,
and a full disk met by ANY rung stops the walk.

M1. D152-FIX cleaned the errors the collector words itself (`_error_words`),
but a rung does not raise: Crow-Claw's strategies RETURN an AccessResult whose
`error` is built from `str(e)` -

  * standard_copy_strategy.py: "Permission denied: %s" and
    source_read.os_error_words ("OS error (code N): %s");
  * vss_access_strategy.py: "Permission denied accessing VSS: %s", "OS error
    (code N) accessing VSS: %s" and "File not found in shadow copy: <path>";
  * raw_disk_access_strategy.py: "Raw disk read failed: <strerror or str(e)>"
    (a ResidentReadError's message names the file);
  * file_accessor.py: the ladder's final error repeats the source and the
    last rung's error ("Last error: ...");

and the tree walk (collector.py, about lines 1130-1139) and the single-file
branch (about lines 911-915) store `res.error` verbatim in `errors` and in
the custody `add_failure` reason. So every rung failure still carries the
evidence path with the user's name and the examiner's own copy path.

THE RULE PINNED HERE (the lead's ruling, D152-FIX2 M1)
  * A rung's error is the exception's class name, its strerror (Windows'
    words) and its WinError where it has one - and no path, no user name.
  * Every stored error - the tree walk, the single-file branch and the
    custody failure reason - is that, behind the walk's own
    "Failed to collect <source>: " prefix (kept: ruling 2 of D152-FIX). After
    the prefix nothing names a path or a user.
  * The rungs are made to fail here, not the accessor: each test either
    holds the source with a real exclusive handle, or makes the call the
    rung itself makes raise (source_read.copy_source for the standard and
    shadow-copy rungs, utils.locked_file_extents.copy_by_extents for the raw
    rung), so the rung's own wording and the accessor's are what is checked.

M2. The walk stops on "code 112" / "disk full" / "not enough space" in a
rung's error. The shadow-copy rung words a Python ENOSPC as "OS error (code
None) ... [Errno 28] No space left on device" and the raw rung as "No space
left on device (code 28)": neither stops it, so a full disk met by a rung
after the standard one failed every remaining file instead.
  * A full disk met by ANY rung stops the walk: the round's own full-disk
    simulation (writes under the case folder raise ENOSPC after 1 MB) on the
    shadow-copy rung, and the raw rung's cluster copy raising ENOSPC, each
    after the standard rung met a real lock.

L8. `copy_file_safe`'s "lock" route (collector.py, about line 1475) called
the same `source_read.copy_source` that had just raised: a dead second try
of the same read.
  * A locked file is offered to the read helper once. No duplicate attempt
    (and no plain shutil copy of the evidence instead).

Synthetic data in a temporary folder; nothing outside it is read. No shadow
copy is made: `get_most_recent_shadow_copy` names a temporary folder.
"""
import builtins
import datetime
import errno
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Artifacts_Collectors.crow_claw.core import collector as cc  # noqa: E402
from Artifacts_Collectors.crow_claw.core import source_read as sr  # noqa: E402
from Artifacts_Collectors.crow_claw.core import vss_access_strategy as vas  # noqa: E402
from Artifacts_Collectors.crow_claw.core import raw_disk_access_strategy as rds  # noqa: E402
from Artifacts_Collectors.crow_claw.core.standard_copy_strategy import StandardCopyStrategy  # noqa: E402
from Artifacts_Collectors.crow_claw.core.shadow_copy import ShadowCopy  # noqa: E402

WINDOWS = os.name == "nt"
MB = 1024 * 1024
_REAL_OPEN = builtins.open
_REAL_SHUTIL = {name: getattr(shutil, name) for name in ("copy", "copy2",
                                                         "copyfile")}

USER = "alice.d152fix"
EXAMINER = "examiner.d152fix"
EVIDENCE = (r"C:\Users\%s\AppData\Local\Google\Chrome\User Data\Default"
            r"\History" % USER)
COPY = r"C:\Users\%s\Cases\case-7\Browser\live\Users\%s\History" % (
    EXAMINER, USER)
WORDS = ("The process cannot access the file because it is being used by "
         "another process")
NOT_FOUND = "The system cannot find the path specified"
# The profile this test runs under: its temporary folder is below it, so a
# path that leaks from a real failure names it.
HOST_PROFILE = os.path.basename(os.path.expanduser("~").rstrip("\\/"))

_DRIVE_PATH = re.compile(r"(?i)(?<![a-z])[a-z]:[\\/]")
_USERS_DIR = re.compile(r"(?i)[\\/](users|documents and settings)[\\/]")


def _locked():
    """A sharing violation as Windows raises it: both file names inside."""
    return PermissionError(13, WORDS, EVIDENCE, 32, COPY)


def _not_found():
    return FileNotFoundError(2, NOT_FOUND, EVIDENCE, 3, COPY)


def _full_disk():
    """A full disk met by a Python file object: errno 28, no winerror."""
    return OSError(errno.ENOSPC, "No space left on device")


def _norm(path):
    text = os.fsdecode(os.fspath(path))
    if text.startswith("\\\\?\\") and not text.upper().startswith(
            "\\\\?\\GLOBALROOT"):
        text = text[4:]
    return os.path.normcase(os.path.abspath(text))


def _hold_exclusively(case, path):
    """Open `path` with no sharing through another handle until the test
    ends: every other open is refused with WinError 32, a real lock."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.CreateFileW(path, 0x80000000, 0, None, 3, 0x80, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        case.skipTest("could not hold %s exclusively (WinError %d)"
                      % (os.path.basename(path), ctypes.get_last_error()))
    case.addCleanup(k32.CloseHandle, handle)


class _Custody(object):
    """A custody record that keeps the failure reasons it is given."""

    def __init__(self):
        self.failures = []

    def active(self):
        return self

    def add_failure(self, source, reason, method=None, **extra):
        self.failures.append(reason)

    def file_times(self, _path):
        return {}

    def add_source(self, *args, **kwargs):
        return {}

    def __getattr__(self, name):
        return lambda *a, **k: None


class WordsCase(unittest.TestCase):

    def assert_no_path(self, text, where, *more):
        """`text` names no path and no user: neither the synthetic ones nor
        this computer's own (the temporary folder is under its profile)."""
        for name in (USER, EXAMINER) + tuple(m for m in more if m):
            self.assertNotIn(name, text, "%s names %r: %r" % (where, name, text))
        if len(HOST_PROFILE) >= 3:
            self.assertNotIn(HOST_PROFILE.lower(), text.lower(),
                             "%s names this computer's profile folder: %r"
                             % (where, text))
        self.assertIsNone(_DRIVE_PATH.search(text),
                          "%s holds a drive path: %r" % (where, text))
        self.assertNotIn("\\\\?\\", text, "%s holds a device path: %r"
                         % (where, text))
        self.assertNotIn("\\\\.\\", text, "%s holds a device path: %r"
                         % (where, text))
        self.assertIsNone(_USERS_DIR.search(text),
                          "%s holds a profile folder path: %r" % (where, text))

    def assert_words(self, text, where, exc_class=None, words=None,
                     winerror=None):
        if exc_class:
            self.assertIn(exc_class, text,
                          "%s dropped the exception's class: %r" % (where, text))
        if words:
            self.assertIn(words, text,
                          "%s dropped Windows' own words: %r" % (where, text))
        if winerror is not None:
            self.assertIn("winerror %d" % winerror, text.lower(),
                          "%s dropped the WinError: %r" % (where, text))


# ----------------------------------------------------------------------------
# M1. Each rung's own error
# ----------------------------------------------------------------------------

class TheStandardRungsError(WordsCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_std_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = os.path.join(self.tmp, "History")
        with _REAL_OPEN(self.src, "wb") as fh:
            fh.write(b"SQLite format 3\x00" + b"\x00" * 64)
        self.dst = os.path.join(self.tmp, "out", "History")

    def rung_error(self, exc):
        with mock.patch.object(sr, "copy_source", side_effect=exc) as copy:
            res = StandardCopyStrategy().access_file(self.src, self.dst)
        self.assertTrue(copy.called, "the standard rung no longer copies "
                        "through source_read.copy_source: the patch is stale")
        self.assertFalse(res.success)
        return res.error or ""

    def test_a_sharing_violation_is_its_class_words_and_winerror(self):
        error = self.rung_error(_locked())
        self.assert_no_path(error, "the standard rung's error")
        self.assert_words(error, "the standard rung's error",
                          "PermissionError", WORDS, 32)

    def test_another_oserror_too(self):
        error = self.rung_error(_not_found())
        self.assert_no_path(error, "the standard rung's error")
        self.assert_words(error, "the standard rung's error",
                          "FileNotFoundError", NOT_FOUND, 3)

    @unittest.skipUnless(WINDOWS, "a real sharing violation is Windows")
    def test_a_real_lock_names_no_path(self):
        """The source held with no sharing: Windows refuses the read with
        WinError 32 and Python names the source in the exception."""
        _hold_exclusively(self, self.src)
        res = StandardCopyStrategy().access_file(self.src, self.dst)
        self.assertFalse(res.success, "an exclusively held file was copied")
        error = res.error or ""
        self.assert_no_path(error, "the standard rung's error",
                            os.path.basename(self.tmp))
        self.assert_words(error, "the standard rung's error",
                          "PermissionError", winerror=32)


@unittest.skipUnless(WINDOWS, "drive-letter paths are Windows")
class TheShadowCopyRungsError(WordsCase):

    LIVE = (r"C:\Users\%s\AppData\Roaming\Microsoft\Windows\Recent"
            r"\plan.docx.lnk" % USER)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_vss_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dst = os.path.join(self.tmp, "out", "plan.docx.lnk")
        self.rung = vas.VSSAccessStrategy()
        self.rung._enumerated = True
        self.rung.allow_snapshot_creation = False
        self.rung._creation_attempted = {}
        snapshot = ShadowCopy(
            shadow_copy_id="{d152f1x2-0000-0000-0000-000000000001}",
            shadow_copy_volume=os.path.join(self.tmp, "shadow"),
            creation_time=datetime.datetime.now(),
            original_volume="C:\\")
        p = mock.patch.object(self.rung, "get_most_recent_shadow_copy",
                              return_value=snapshot)
        p.start()
        self.addCleanup(p.stop)

    def rung_error(self, exc):
        with mock.patch.object(sr, "copy_source", side_effect=exc) as copy:
            res = self.rung.access_file(self.LIVE, self.dst)
        self.assertTrue(copy.called, "the shadow-copy rung no longer copies "
                        "through source_read.copy_source: the patch is stale")
        self.assertFalse(res.success)
        return res.error or ""

    def test_a_sharing_violation_is_its_class_words_and_winerror(self):
        error = self.rung_error(_locked())
        self.assert_no_path(error, "the shadow-copy rung's error")
        self.assert_words(error, "the shadow-copy rung's error",
                          "PermissionError", WORDS, 32)

    def test_another_oserror_too(self):
        error = self.rung_error(_not_found())
        self.assert_no_path(error, "the shadow-copy rung's error")
        self.assert_words(error, "the shadow-copy rung's error",
                          "FileNotFoundError", NOT_FOUND, 3)

    def test_a_file_not_in_the_shadow_copy_names_no_path(self):
        """Real: the file is not in the (temporary) shadow copy. The error
        named the shadow path, which holds the user's folder."""
        res = self.rung.access_file(self.LIVE, self.dst)
        self.assertFalse(res.success)
        error = res.error or ""
        self.assert_no_path(error, "the shadow-copy rung's error",
                            os.path.basename(self.tmp))
        self.assert_words(error, "the shadow-copy rung's error",
                          "FileNotFoundError")


@unittest.skipUnless(WINDOWS, "the raw rung reads Windows volumes")
class TheRawDiskRungsError(WordsCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_raw_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = os.path.join(self.tmp, "SRUDB.dat")
        with _REAL_OPEN(self.src, "wb") as fh:
            fh.write(b"\x00" * 4096)
        self.dst = os.path.join(self.tmp, "out", "SRUDB.dat")
        self.rung = rds.RawDiskAccessStrategy()
        p = mock.patch.object(self.rung, "_check_admin_privileges",
                              return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def rung_error(self, exc):
        with mock.patch("utils.locked_file_extents.copy_by_extents",
                        side_effect=exc) as copy:
            res = self.rung.access_file(self.src, self.dst)
        self.assertTrue(copy.called, "the raw rung no longer reads through "
                        "utils.locked_file_extents.copy_by_extents")
        self.assertFalse(res.success)
        return res.error or ""

    def test_a_sharing_violation_is_its_class_words_and_winerror(self):
        error = self.rung_error(_locked())
        self.assert_no_path(error, "the raw rung's error")
        self.assert_words(error, "the raw rung's error",
                          "PermissionError", WORDS, 32)

    def test_a_resident_read_error_names_no_path(self):
        """A ResidentReadError's message names the file it could not open
        (copy_resident_data); the rung's error must not."""
        exc = rds.ResidentReadError(
            5, "cannot open %s for its attributes" % EVIDENCE)
        error = self.rung_error(exc)
        self.assert_no_path(error, "the raw rung's error")
        self.assert_words(error, "the raw rung's error", "ResidentReadError")


# ----------------------------------------------------------------------------
# M1. What is stored: the walk, the single file and custody
# ----------------------------------------------------------------------------

class CollectorCase(WordsCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_walk_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "case")
        os.makedirs(self.out)
        self.custody = _Custody()
        p = mock.patch.object(cc, "_custody", self.custody)
        p.start()
        self.addCleanup(p.stop)
        self.col = cc.ArtifactCollector(is_admin=False)

    def rungs(self, *rungs):
        """The ladder holds exactly these rungs (the accessor is real)."""
        p = mock.patch.object(self.col.file_accessor, "strategies", list(rungs))
        p.start()
        self.addCleanup(p.stop)

    def vss_rung(self):
        rung = vas.VSSAccessStrategy()
        rung._enumerated = True
        rung.allow_snapshot_creation = False
        rung._creation_attempted = {}
        self.snapshot = ShadowCopy(
            shadow_copy_id="{d152f1x2-0000-0000-0000-000000000002}",
            shadow_copy_volume=os.path.join(self.tmp, "shadow"),
            creation_time=datetime.datetime.now(),
            original_volume="C:\\")
        for name, value in (("get_most_recent_shadow_copy", self.snapshot),
                            ("can_handle", True)):
            p = mock.patch.object(rung, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        return rung

    def raw_rung(self):
        rung = rds.RawDiskAccessStrategy()
        p = mock.patch.object(rung, "_check_admin_privileges", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        return rung

    def bodies(self, errors, sources, where):
        """Each "Failed to collect <source>: " entry, the prefix checked and
        taken off."""
        out = []
        for e in errors:
            if not e.startswith("Failed to collect "):
                continue
            prefix = next(("Failed to collect %s: " % s for s in sources
                           if e.startswith("Failed to collect %s: " % s)), None)
            self.assertIsNotNone(prefix, "%s: the prefix does not name the "
                                 "source: %r" % (where, e))
            out.append(e[len(prefix):])
        self.assertTrue(out, "%s recorded no failure: %r" % (where, errors))
        return out

    def assert_stored_clean(self, result, sources, where, exc_class=None,
                            words=None, winerror=None, more=()):
        for body in self.bodies(result.errors, sources, where):
            self.assert_no_path(body, where, *more)
            self.assert_words(body, where, exc_class, words, winerror)
        self.assertTrue(self.custody.failures,
                        "%s: no custody failure was recorded" % where)
        for reason in self.custody.failures:
            self.assert_no_path(reason, "the custody failure reason", *more)
            self.assert_words(reason, "the custody failure reason",
                              exc_class, words, winerror)


class TreeWalk(CollectorCase):
    """_collect_preserved_tree, a rung failing under the real accessor."""

    def setUp(self):
        super(TreeWalk, self).setUp()
        self.profile = os.path.join(self.tmp, "profile")
        os.makedirs(self.profile)
        self.history = os.path.join(self.profile, "History")
        self.login = os.path.join(self.profile, "Login Data")
        for path in (self.history, self.login):
            with _REAL_OPEN(path, "wb") as fh:
                fh.write(b"SQLite format 3\x00" + b"\x00" * 64)
        self.artifact = types.SimpleNamespace(
            name="Browser", preserve_tree=True, cache_paths=[],
            artifact_type=types.SimpleNamespace(value="Browser"),
            get_all_paths=lambda: [self.profile])
        p = mock.patch.object(self.col, "expand_artifact_paths",
                              lambda paths, partition="C:": [self.profile])
        p.start()
        self.addCleanup(p.stop)
        # The temporary folder sits under AppData\Local\Temp, which the
        # walk excludes as a browser root on purpose.
        p = mock.patch.object(cc, "browser_root_excluded", lambda _p: False)
        p.start()
        self.addCleanup(p.stop)
        self.attempted = []
        real = self.col.file_accessor.access_file_with_retry

        def spy(src, dst, *a, **k):
            self.attempted.append(src)
            return real(src, dst, *a, **k)
        p = mock.patch.object(self.col.file_accessor, "access_file_with_retry",
                              side_effect=spy)
        p.start()
        self.addCleanup(p.stop)

    def walk(self):
        partition = os.path.splitdrive(self.profile)[0] or "C:"
        return self.col.collect_single_artifact(self.artifact, self.out,
                                                partition)

    def sources(self):
        return (self.history, self.login)

    # -- M1 -------------------------------------------------------------------

    def test_the_standard_rung_failing_is_stored_without_paths(self):
        self.rungs(StandardCopyStrategy())
        with mock.patch.object(sr, "copy_source", side_effect=_locked()):
            result = self.walk()
        self.assert_stored_clean(result, self.sources(), "the tree walk",
                                 "PermissionError", WORDS, 32)

    @unittest.skipUnless(WINDOWS, "a real sharing violation is Windows")
    def test_a_real_lock_is_stored_without_paths(self):
        _hold_exclusively(self, self.history)
        self.rungs(StandardCopyStrategy())
        result = self.walk()
        self.assert_stored_clean(result, self.sources(), "the tree walk",
                                 "PermissionError", winerror=32,
                                 more=(os.path.basename(self.tmp),))

    @unittest.skipUnless(WINDOWS, "drive-letter paths are Windows")
    def test_the_shadow_copy_rung_failing_is_stored_without_paths(self):
        self.rungs(self.vss_rung())
        with mock.patch.object(sr, "copy_source", side_effect=_locked()):
            result = self.walk()
        self.assert_stored_clean(result, self.sources(), "the tree walk",
                                 "PermissionError", WORDS, 32)

    @unittest.skipUnless(WINDOWS, "the raw rung reads Windows volumes")
    def test_the_raw_rung_failing_is_stored_without_paths(self):
        self.rungs(self.raw_rung())
        with mock.patch("utils.locked_file_extents.copy_by_extents",
                        side_effect=_locked()):
            result = self.walk()
        self.assert_stored_clean(result, self.sources(), "the tree walk",
                                 "PermissionError", WORDS, 32)

    def test_control_the_failed_source_prefix_is_kept(self):
        self.rungs(StandardCopyStrategy())
        with mock.patch.object(sr, "copy_source", side_effect=_locked()):
            result = self.walk()
        self.assertTrue(any(e.startswith("Failed to collect %s: " % self.history)
                            for e in result.errors), result.errors)

    # -- M2 -------------------------------------------------------------------

    def put_shadow_history(self):
        shadow = vas.VSSAccessStrategy.get_vss_path(None, self.history,
                                                    self.snapshot)
        os.makedirs(os.path.dirname(shadow), exist_ok=True)
        block = bytes(range(256)) * 4096
        with _REAL_OPEN(shadow, "wb") as fh:
            fh.write(block * 3)

    def full_disk_under_the_case(self):
        """The round's own simulation: a write under the case folder raises
        ENOSPC once 1 MB is written to that file."""
        out = _norm(self.out)

        class _Full(object):
            def __init__(self, real):
                self._real = real
                self._written = 0

            def write(self, data):
                if self._written >= MB:
                    raise _full_disk()
                self._written += len(data)
                return self._real.write(data)

            def __getattr__(self, name):
                return getattr(self._real, name)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self._real.close()
                return False

        def full_open(file, mode="r", *args, **kwargs):
            real = _REAL_OPEN(file, mode, *args, **kwargs)
            if isinstance(file, (str, bytes, os.PathLike)) and \
                    any(c in mode for c in "wax+"):
                if _norm(file).startswith(out + os.sep):
                    return _Full(real)
            return real
        return mock.patch("builtins.open", full_open)

    def assert_the_walk_stopped(self, result, where):
        self.assertTrue(any("DISK FULL" in e for e in result.errors),
                        "a full disk met by %s did not stop the walk: %r"
                        % (where, result.errors))
        self.assertEqual([self.history], self.attempted,
                         "the walk went on to the next file after a full "
                         "disk met by %s" % where)

    @unittest.skipUnless(WINDOWS, "a real sharing violation is Windows")
    def test_a_full_disk_on_the_shadow_copy_rung_stops_the_walk(self):
        """The standard rung meets a real lock; the shadow-copy rung, last,
        meets a full disk mid-copy."""
        _hold_exclusively(self, self.history)
        self.rungs(StandardCopyStrategy(), self.vss_rung())
        self.put_shadow_history()
        with self.full_disk_under_the_case():
            result = self.walk()
        self.assert_the_walk_stopped(result, "the shadow-copy rung")

    @unittest.skipUnless(WINDOWS, "the raw rung reads Windows volumes")
    def test_a_full_disk_on_the_raw_rung_stops_the_walk(self):
        """The standard rung meets a real lock; the raw rung, last, meets a
        full disk writing its copy."""
        _hold_exclusively(self, self.history)
        self.rungs(StandardCopyStrategy(), self.raw_rung())
        with mock.patch("utils.locked_file_extents.copy_by_extents",
                        side_effect=_full_disk()):
            result = self.walk()
        self.assert_the_walk_stopped(result, "the raw rung")

    def test_control_a_full_disk_on_the_standard_rung_stops_it(self):
        self.rungs(StandardCopyStrategy())
        with mock.patch.object(sr, "copy_source", side_effect=_full_disk()):
            result = self.walk()
        self.assert_the_walk_stopped(result, "the standard rung")


class SingleFile(CollectorCase):
    """collect_single_artifact's file branch, a rung failing under the real
    accessor (about lines 911-915)."""

    def setUp(self):
        super(SingleFile, self).setUp()
        self.src = os.path.join(self.tmp, "CMD.EXE-0BD30981.pf")
        with _REAL_OPEN(self.src, "wb") as fh:
            fh.write(b"MAM\x04" + b"\x00" * 64)
        self.artifact = types.SimpleNamespace(
            name="Prefetch", preserve_tree=False,
            artifact_type=types.SimpleNamespace(value="Prefetch"),
            get_all_paths=lambda: [self.src])
        p = mock.patch.object(self.col, "expand_artifact_paths",
                              lambda paths, partition="C:": [self.src])
        p.start()
        self.addCleanup(p.stop)

    def test_the_standard_rung_failing_is_stored_without_paths(self):
        self.rungs(StandardCopyStrategy())
        with mock.patch.object(sr, "copy_source", side_effect=_locked()):
            result = self.col.collect_single_artifact(self.artifact, self.out,
                                                      "C:")
        self.assert_stored_clean(result, (self.src,), "the single-file branch",
                                 "PermissionError", WORDS, 32)

    def test_another_oserror_too(self):
        self.rungs(StandardCopyStrategy())
        with mock.patch.object(sr, "copy_source", side_effect=_not_found()):
            result = self.col.collect_single_artifact(self.artifact, self.out,
                                                      "C:")
        self.assert_stored_clean(result, (self.src,), "the single-file branch",
                                 "FileNotFoundError", NOT_FOUND, 3)


# ----------------------------------------------------------------------------
# L8. copy_file_safe's "lock" route: one attempt, not two
# ----------------------------------------------------------------------------

class TheLockRoute(CollectorCase):

    def setUp(self):
        super(TheLockRoute, self).setUp()
        self.src = os.path.join(self.tmp, "Recent", "a.lnk")
        os.makedirs(os.path.dirname(self.src))
        with _REAL_OPEN(self.src, "wb") as fh:
            fh.write(b"L\x00\x00\x00" + b"\x00" * 72)

    def attempts(self, handle_locked):
        plain = []

        def note(name):
            real = _REAL_SHUTIL[name]

            def call(source, *a, **k):
                if _norm(source) == _norm(self.src):
                    plain.append(name)
                    raise PermissionError(13, WORDS, source, 32)
                return real(source, *a, **k)
            return call
        patches = [mock.patch.object(shutil, name, side_effect=note(name))
                   for name in ("copy", "copy2", "copyfile")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(sr, "copy_source", side_effect=_locked()) as copy:
            ok, _size, error = self.col.copy_file_safe(self.src, self.out,
                                                       handle_locked)
        mine = [c for c in copy.call_args_list
                if c.args and _norm(c.args[0]) == _norm(self.src)]
        self.assertFalse(plain, "the evidence was copied plainly instead: %r"
                         % plain)
        return ok, error, len(mine)

    def test_a_locked_file_is_read_once_on_the_lock_route(self):
        ok, _error, n = self.attempts("lock")
        self.assertFalse(ok, "a file whose every read was refused was "
                         "reported copied")
        self.assertEqual(1, n, "the lock route offered the same locked file "
                         "to the same read helper %d times: the second try "
                         "is the one that had just raised" % n)

    def test_control_the_skip_route_reads_once(self):
        ok, _error, n = self.attempts("skip")
        self.assertFalse(ok)
        self.assertEqual(1, n)


if __name__ == "__main__":
    unittest.main()

"""D152-FIX: Crow-Claw's recorded errors carry Windows' words, not paths.

`ArtifactCollector` keeps an exception's raw `str(e)` in the errors it
records (crow_claw/core/collector.py: the browser / AI-agent tree walk,
about lines 1046-1066; `copy_directory_safe`, about line 1487;
`copy_file_safe`, about line 1437; the single-file branch of
`collect_single_artifact`, about lines 894-899). `str(OSError)` holds the
exception's file names - the evidence path (`C:\\Users\\<name>\\...`) and the
copy's own path under the examiner's case folder - so a user name, and the
examiner's profile path, end up in result.errors, the statistics, the
collection report and the custody record's failure reason.

Sentinel's agent words an OSError as its class and Windows' own words,
without the file names: `"%s: %s" % (type(exc).__name__, exc.strerror or
exc)` (sentinel_agent/live.py, list_folder), with the Windows error number
where it has one (selfheal.windows_error).

THE RULE PINNED HERE, for every place listed above
  * An OSError raised while collecting is recorded by its class name and its
    strerror (the Windows words); its `filename` and `filename2` never
    appear, so neither the user name in them nor the examiner's folder does.
  * Any other exception is recorded with its class name, and no profile path
    or user name taken from its message.
  * The custody failure reason follows the same rule.
  * Not pinned, and left as it is: the "Failed to collect <source>: " prefix
    the tree walk writes. Sentinel's agent parses that exact prefix to name
    the failed source in its custody record (collect._failed_source), and
    the source path is the evidence the record is about (see the contract).

Every exception here is raised by a patched file accessor, os.walk or the
read helper's copy_source (revision 3: copy_file_safe copies through
source_read.copy_source by D1, ruling 5, so shutil.copy2 is no longer the
patch point): nothing real fails and nothing outside a temporary folder is
read. The names in them are synthetic.
"""
import os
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

USER = "alice.d152fix"
EXAMINER = "examiner.d152fix"
EVIDENCE = (r"C:\Users\%s\AppData\Local\Google\Chrome\User Data\Default"
            r"\History" % USER)
COPY = r"C:\Users\%s\Cases\case-7\Browser\live\Users\%s\History" % (
    EXAMINER, USER)
WORDS = "The process cannot access the file because it is being used by another process"


def _locked():
    """A sharing violation as Windows raises it: both file names inside."""
    return PermissionError(13, WORDS, EVIDENCE, 32, COPY)


def _not_found():
    return FileNotFoundError(2, "The system cannot find the path specified",
                             EVIDENCE, 3, COPY)


def _other():
    return RuntimeError("could not read %s into %s" % (EVIDENCE, COPY))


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


class CollectorCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix_walk_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "case")
        os.makedirs(self.out)
        self.custody = _Custody()
        patcher = mock.patch.object(cc, "_custody", self.custody)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.col = cc.ArtifactCollector(is_admin=False)

    def assert_clean(self, texts, where, exc_class=None, words=None):
        joined = "\n".join(texts)
        self.assertTrue(texts, "%s recorded no error at all" % where)
        for name in (USER, EXAMINER):
            self.assertNotIn(name, joined,
                             "%s recorded the user name %r from the "
                             "exception: %s" % (where, name, texts))
        if words:
            # An OSError: its file names are not recorded at all. (Another
            # exception's message may keep a path with the profile taken out.)
            self.assertNotIn(r"\Cases\case-7", joined,
                             "%s recorded the OSError's file name (the "
                             "examiner's copy path)" % where)
        if exc_class:
            self.assertIn(exc_class, joined,
                          "%s dropped the exception's class" % where)
        if words:
            self.assertIn(words, joined,
                          "%s dropped Windows' own words" % where)


class TreeWalk(CollectorCase):
    """_collect_preserved_tree: the browser / AI-agent tree copy."""

    def setUp(self):
        super(TreeWalk, self).setUp()
        self.profile = os.path.join(self.tmp, "profile")
        os.makedirs(self.profile)
        with open(os.path.join(self.profile, "History"), "wb") as fh:
            fh.write(b"SQLite format 3\x00" + b"\x00" * 64)
        self.artifact = types.SimpleNamespace(
            name="Browser", preserve_tree=True, cache_paths=[],
            artifact_type=types.SimpleNamespace(value="Browser"),
            get_all_paths=lambda: [self.profile])
        for name, value in (("expand_artifact_paths",
                             lambda paths, partition="C:": [self.profile]),):
            p = mock.patch.object(self.col, name, value)
            p.start()
            self.addCleanup(p.stop)
        # The temporary folder sits under AppData\Local\Temp, which the
        # walk excludes as a browser root on purpose.
        p = mock.patch.object(cc, "browser_root_excluded", lambda _p: False)
        p.start()
        self.addCleanup(p.stop)

    def walk(self, exc):
        partition = os.path.splitdrive(self.profile)[0] or "C:"
        with mock.patch.object(self.col.file_accessor, "access_file_with_retry",
                               side_effect=exc):
            result = self.col.collect_single_artifact(
                self.artifact, self.out, partition)
        return result

    def test_an_oserror_is_its_class_and_windows_words(self):
        result = self.walk(_locked())
        self.assert_clean(result.errors, "the tree walk",
                          "PermissionError", WORDS)

    def test_another_oserror_too(self):
        result = self.walk(_not_found())
        self.assert_clean(result.errors, "the tree walk", "FileNotFoundError",
                          "The system cannot find the path specified")

    def test_another_exception_keeps_no_profile_path(self):
        result = self.walk(_other())
        self.assert_clean(result.errors, "the tree walk", "RuntimeError")

    def test_the_custody_reason_is_clean_too(self):
        self.walk(_locked())
        self.assert_clean(self.custody.failures, "the custody failure reason",
                          "PermissionError", WORDS)

    def test_control_the_failed_source_prefix_is_kept_for_the_agent(self):
        """Sentinel's agent finds the failed source by this prefix
        (collect._failed_source): it stays."""
        result = self.walk(_locked())
        src = os.path.join(self.profile, "History")
        self.assertTrue(any(e.startswith("Failed to collect %s: " % src)
                            for e in result.errors), result.errors)

    def test_control_a_full_disk_still_stops_the_walk(self):
        full = OSError(28, "There is not enough space on the disk", COPY, 112)
        result = self.walk(full)
        self.assertTrue(any("DISK FULL" in e for e in result.errors),
                        result.errors)


class DirectoryCopy(CollectorCase):
    """copy_directory_safe and the copy_file_safe it calls for each file."""

    def setUp(self):
        super(DirectoryCopy, self).setUp()
        self.src_dir = os.path.join(self.tmp, "Recent")
        os.makedirs(self.src_dir)
        with open(os.path.join(self.src_dir, "a.lnk"), "wb") as fh:
            fh.write(b"L\x00\x00\x00" + b"\x00" * 72)

    def test_a_walk_that_raises_is_its_class_and_windows_words(self):
        with mock.patch.object(cc.os, "walk", side_effect=_locked()):
            ok, _n, _size, errors = self.col.copy_directory_safe(
                self.src_dir, self.out)
        self.assertFalse(ok)
        self.assert_clean(errors, "copy_directory_safe", "PermissionError",
                          WORDS)

    def _copy_raises(self, exc):
        """copy_file_safe copies through the read helper (D1, ruling 5), so
        the copy is made to fail there - where the collector calls it."""
        return mock.patch.object(cc._source_read, "copy_source",
                                 side_effect=exc)

    def test_a_file_copy_that_raises_is_its_class_and_windows_words(self):
        with self._copy_raises(_not_found()) as copy:
            _ok, _n, _size, errors = self.col.copy_directory_safe(
                self.src_dir, self.out)
        self.assertTrue(copy.called, "the copy never reached the read "
                        "helper's copy_source: the failure was not raised")
        self.assert_clean(errors, "copy_file_safe", "FileNotFoundError",
                          "The system cannot find the path specified")

    def test_copy_file_safe_on_its_own(self):
        src = os.path.join(self.src_dir, "a.lnk")
        with self._copy_raises(_other()) as copy:
            ok, _size, error = self.col.copy_file_safe(src, self.out)
        self.assertTrue(copy.called, "the copy never reached the read "
                        "helper's copy_source: the failure was not raised")
        self.assertFalse(ok)
        self.assert_clean([error or ""], "copy_file_safe", "RuntimeError")


class SingleFile(CollectorCase):
    """collect_single_artifact's file branch (about lines 894-899)."""

    def setUp(self):
        super(SingleFile, self).setUp()
        self.src = os.path.join(self.tmp, "CMD.EXE-0BD30981.pf")
        with open(self.src, "wb") as fh:
            fh.write(b"MAM\x04" + b"\x00" * 64)
        self.artifact = types.SimpleNamespace(
            name="Prefetch", preserve_tree=False,
            artifact_type=types.SimpleNamespace(value="Prefetch"),
            get_all_paths=lambda: [self.src])
        p = mock.patch.object(self.col, "expand_artifact_paths",
                              lambda paths, partition="C:": [self.src])
        p.start()
        self.addCleanup(p.stop)

    def collect(self, exc):
        with mock.patch.object(self.col.file_accessor, "access_file_with_retry",
                               side_effect=exc):
            return self.col.collect_single_artifact(self.artifact, self.out,
                                                    "C:")

    def test_an_oserror_is_its_class_and_windows_words(self):
        result = self.collect(_locked())
        self.assert_clean(result.errors, "the single-file branch",
                          "PermissionError", WORDS)

    def test_another_exception_keeps_no_profile_path(self):
        result = self.collect(_other())
        self.assert_clean(result.errors, "the single-file branch",
                          "RuntimeError")


if __name__ == "__main__":
    unittest.main()

"""D152-FIX2 (L4, L5, the Recycle Bin gap): the read helper ships, is never
dropped silently, says every time it could not hold a time, and reads $R.

L4. `Artifacts_Collectors.crow_claw.core.source_read` is imported lazily by
    custody and the readers, so PyInstaller's analysis may not see it: it must
    be in the frozen build's hiddenimports, in both `crow_eye.spec` and the
    `build_exe.py` that writes it. And custody's fallback when it cannot be
    imported (`utils/custody._open_for_hash`, about line 93) read the source
    plainly WITHOUT A WORD: a build that lost the helper would stamp every
    hashed source and nobody would know.
      * Both build files list the module in hiddenimports.
      * custody's fallback logs a warning when the helper cannot be imported;
        the hash is still taken.

L5. When the access-time hold is refused (SetFileTime refused, or the open
    with FILE_WRITE_ATTRIBUTES refused), source_read logs it ONCE PER FILE
    PER PROCESS (`_say_once`) and custody records nothing. A second
    collection in the same session (the GUI runs several) has no word that
    this file's access time moved.
      * The custody record open at the time gets a note for that file -
        "access time could not be held" - every time: in each run that reads
        it, not only the first warning of the process.

Recycle Bin gap. `utils/file_signature_detector.FileSignatureDetector.
    detect_file_signature` (used for a $R file through
    `RecycleBinParser.detect_file_signature`) reads the file by its path: a
    PowerShell `[IO.File]::ReadAllBytes(path)` first (the whole file, through
    an ordinary handle), then `open(path, "rb")`. Both stamp the evidence's
    access time.
      * The $R's header is read through source_read (the routing spy sees
        its path), with no PowerShell and no plain open of it, and the
        signature is still found.
      * On a volume that stamps access times, the $R's time is kept.

Synthetic files in a temporary folder only. No PowerShell is started: the
detector's subprocess.run is replaced by a recorder that answers "failed".
"""
import builtins
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
REPO = os.path.dirname(ROOT)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Artifacts_Collectors.crow_claw.core import source_read as sr  # noqa: E402

WINDOWS = os.name == "nt"
MODULE = "Artifacts_Collectors.crow_claw.core.source_read"
NS = 1000000000
T0_NS = 1704067200 * NS           # 2024-01-01 00:00 UTC
_REAL_OPEN = builtins.open
_REAL_UTIME = os.utime
NOTE = "access time could not be held"


def _norm(path):
    text = os.fsdecode(os.fspath(path))
    if text.startswith("\\\\?\\") and not text.upper().startswith(
            "\\\\?\\GLOBALROOT"):
        text = text[4:]
    return os.path.normcase(os.path.abspath(text))


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _REAL_OPEN(path, "wb") as fh:
        fh.write(data)
    return path


def _set_atime(path, atime_ns=T0_NS):
    st = os.stat(path)
    _REAL_UTIME(path, ns=(atime_ns, st.st_mtime_ns))


def _atime_s(path):
    return os.stat(path).st_atime_ns // NS


def _volume_stamps(folder):
    """True when a plain read in `folder` moves the access time."""
    probe = _write(os.path.join(folder, "probe.bin"), b"probe" * 100)
    _set_atime(probe)
    with _REAL_OPEN(probe, "rb") as fh:
        fh.read()
    moved = _atime_s(probe) != T0_NS // NS
    os.remove(probe)
    return moved


# ----------------------------------------------------------------------------
# L4. The helper ships, and custody never drops it silently
# ----------------------------------------------------------------------------

class TheBuildShipsTheHelper(unittest.TestCase):

    def listed(self, build_file):
        path = os.path.join(REPO, build_file)
        if not os.path.isfile(path):
            self.skipTest("%s is not in this tree" % build_file)
        with _REAL_OPEN(path, encoding="utf-8") as fh:
            text = fh.read()
        m = re.search(r"^hiddenimports\s*=\s*\[(.*?)^\]", text, re.S | re.M)
        self.assertTrue(m, "%s: no hiddenimports = [ ... ] list" % build_file)
        return set(re.findall(r"['\"]([\w.]+)['\"]", m.group(1)))

    def test_crow_eye_spec_lists_source_read(self):
        self.assertIn(MODULE, self.listed("crow_eye.spec"),
                      "the frozen build may leave out the read helper")

    def test_build_exe_lists_source_read(self):
        self.assertIn(MODULE, self.listed("build_exe.py"),
                      "the spec build_exe.py writes may leave out the read "
                      "helper")


class CustodyNeverFallsBackSilently(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_l4_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = _write(os.path.join(self.tmp, "SYSTEM"), b"regf" * 1024)

    def test_a_missing_helper_is_a_warning_and_the_hash_is_still_taken(self):
        from utils import custody
        gone = {name: None for name in (
            "Artifacts_Collectors.crow_claw.core",
            "Artifacts_Collectors.crow_claw.core.source_read",
            "crow_claw", "crow_claw.core", "crow_claw.core.source_read")}
        with mock.patch.dict(sys.modules, gone):
            with self.assertLogs(level="WARNING") as said:
                digest, size = custody.sha256_file(self.path)
                # assertLogs needs one record; the check below is the pin.
                logging.getLogger("d152fix2.marker").warning("marker")
        import hashlib
        self.assertEqual(hashlib.sha256(b"regf" * 1024).hexdigest(), digest)
        words = [r.getMessage().lower() for r in said.records
                 if r.name != "d152fix2.marker"]
        self.assertTrue(
            any(("access time" in w or "access-time" in w or "source_read" in w
                 or "crow-claw" in w or "crow_claw" in w) for w in words),
            "custody read the source plainly without a warning when the read "
            "helper could not be imported: %r" % words)


# ----------------------------------------------------------------------------
# L5. A refused hold is a custody note, every time
# ----------------------------------------------------------------------------

class ARefusedHoldIsNotedInCustody(unittest.TestCase):

    def setUp(self):
        from utils import custody
        self.custody = custody
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_l5_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.case = os.path.join(self.tmp, "case")
        os.makedirs(self.case)
        self.a = _write(os.path.join(self.tmp, "src", "AMCACHE.HVE"),
                        b"regf" * 256)
        self.b = _write(os.path.join(self.tmp, "src", "SRUDB.dat"),
                        b"\x00" * 1024)

    def run_reading(self, *paths):
        """Open a custody run, read `paths` through the helper, close it;
        the run's record data."""
        rec = self.custody.begin(self.case, "d152fix2 hold refused")
        try:
            for path in paths:
                self.assertTrue(sr.read_source(path), "nothing was read")
        finally:
            self.custody.end("completed", rec=rec)
        return rec.data

    @staticmethod
    def noted(data, path):
        name = os.path.basename(path)
        for key, value in data.items():
            if not isinstance(value, list):
                continue
            for item in value:
                text = json.dumps(item, default=str)
                if NOTE in text.lower() and name in text:
                    return True
        return False

    def test_a_refused_settime_is_noted_in_every_run(self):
        with mock.patch.object(sr, "_win32_set_file_time", return_value=False):
            first = self.run_reading(self.a, self.b)
            second = self.run_reading(self.a)
        missing = [where for where, data, path in (
            ("run 1, %s" % os.path.basename(self.a), first, self.a),
            ("run 1, %s" % os.path.basename(self.b), first, self.b),
            ("run 2, %s" % os.path.basename(self.a), second, self.a))
            if not self.noted(data, path)]
        self.assertEqual([], missing, "the custody record has no %r note for "
                         "a file whose hold SetFileTime refused" % NOTE)

    @unittest.skipUnless(WINDOWS, "the deny ACE is NTFS")
    def test_a_refused_open_is_noted_in_every_run(self):
        """A deny ACE on FILE_WRITE_ATTRIBUTES: the held open is refused, the
        plain read is not (D152-FIX D1), and each run says so."""
        everyone = "*S-1-1-0"
        denied = subprocess.run(["icacls", self.a, "/deny", everyone + ":(WA)"],
                                capture_output=True, timeout=30)
        self.addCleanup(subprocess.run, ["icacls", self.a, "/remove:d", everyone],
                        capture_output=True, timeout=30)
        if denied.returncode != 0:
            self.skipTest("icacls could not add the deny ACE")
        try:
            _REAL_UTIME(self.a, None)
        except PermissionError:
            pass
        else:
            self.skipTest("the deny ACE did not refuse FILE_WRITE_ATTRIBUTES")
        first = self.run_reading(self.a)
        second = self.run_reading(self.a)
        self.assertTrue(self.noted(first, self.a) and self.noted(second, self.a),
                        "a run whose held open was refused has no %r note "
                        "(run 1: %s, run 2: %s)" % (NOTE, self.noted(first, self.a),
                                                    self.noted(second, self.a)))

    def test_control_a_held_read_is_not_noted(self):
        with mock.patch.object(sr, "_win32_set_file_time", return_value=True):
            data = self.run_reading(self.b)
        self.assertFalse(self.noted(data, self.b),
                         "a hold that was taken was noted as refused")


# ----------------------------------------------------------------------------
# The Recycle Bin gap: the $R signature read
# ----------------------------------------------------------------------------

PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n" + b"1 0 obj\n<< >>\nendobj\n" * 200


class TheRFileSignatureKeepsTheAccessTime(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_r_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.r = _write(os.path.join(
            self.tmp, "$Recycle.Bin", "S-1-5-21-1111111111-2222222222-3333333333-1001",
            "$RAB12CD.pdf"), PDF)
        from Artifacts_Collectors import recyclebin_claw as rbc
        self.rbc = rbc
        # The detector module the Recycle Bin reader really uses (it is
        # imported by its bare name from utils/).
        self.det = sys.modules[rbc.get_detector.__module__]
        self.plain = []
        self.routed = []
        r = _norm(self.r)
        plain = self.plain

        def watched_open(file, mode="r", *a, **k):
            if isinstance(file, (str, bytes, os.PathLike)) and \
                    _norm(file) == r and not any(c in mode for c in "wax+"):
                plain.append(("open", mode))
            return _REAL_OPEN(file, mode, *a, **k)

        def watched_run(args, *a, **k):
            if r.lower() in _norm_text(args):
                plain.append(("subprocess.run", str(args)[:60]))
            return subprocess.CompletedProcess(args, 1, b"", b"")

        real_open_handle = sr._open_handle

        def spy(path):
            self.routed.append(_norm(path))
            return real_open_handle(path)

        for p in (mock.patch.object(builtins, "open", watched_open),
                  mock.patch.object(self.det.subprocess, "run", watched_run),
                  mock.patch.object(sr, "_open_handle", spy)):
            p.start()
            self.addCleanup(p.stop)

    def detect(self):
        return self.rbc.RecycleBinParser().detect_file_signature(self.r)

    def test_the_r_file_is_read_through_the_helper(self):
        desc, ext = self.detect()
        self.assertEqual("pdf", ext, "the $R's signature was not found: %r"
                         % desc)
        self.assertEqual([], self.plain, "the $R evidence was read by its "
                         "path, around the read helper")
        self.assertIn(_norm(self.r), self.routed,
                      "the $R was never opened through source_read")

    @unittest.skipUnless(WINDOWS, "NTFS access times are Windows")
    def test_the_r_files_access_time_is_kept(self):
        if not _volume_stamps(self.tmp):
            self.skipTest("this volume does not update last-access times")
        _set_atime(self.r)
        desc, ext = self.detect()
        self.assertEqual("pdf", ext, desc)
        self.assertEqual(T0_NS // NS, _atime_s(self.r),
                         "reading the $R's signature moved its last-access "
                         "time")


def _norm_text(args):
    if isinstance(args, (list, tuple)):
        args = " ".join(str(a) for a in args)
    return str(args).lower().replace("''", "'")


if __name__ == "__main__":
    unittest.main()

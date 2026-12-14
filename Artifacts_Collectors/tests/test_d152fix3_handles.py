"""D152-FIX3 (Low 2, Info 1): the read-only question and the sweep's delete
are both asked of the handle already open, not of a path looked at earlier.

LOW 2. FIX2 rev 2 asked a folder's volume flags by path
(GetVolumePathNameW + GetVolumeInformationW) and kept the answer for 60 s
per folder. A medium swapped, or remounted read-write, inside that minute was
reported by the old answer.
  THE LEAD'S RULING: no cache. The flags are asked with
  GetVolumeInformationByHandleW, of the handle `_open_handle` already holds
  (the plain read's), every time a held open is refused.
  * A volume that changes between two refusals is reported as it is each
    time: read-only, then not, then read-only again.
  * Each refusal asks once, and of the very handle the read then uses.
  * The 5,000-refusal timings (test_d152fix2r2_read_only_media.py) stay in
    their budgets.

INFO 1. `_remove_partial` looked at the marker by path (os.lstat: one
link?), then chmod-ed and removed it by path: a hard link made in between was
not seen, and the chmod cleared the read-only attribute of the file behind
both names.
  THE LEAD'S RULING: open the marker with DELETE and
  FILE_FLAG_OPEN_REPARSE_POINT, read nNumberOfLinks on that handle, and delete
  through it with SetFileInformationByHandle(FileDispositionInfoEx,
  DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE). No chmod at all.
  Where the Windows build has no FileDispositionInfoEx, the old way, and the
  log says so.
  * The sweep never calls os.chmod.
  * A read-only marker is still removed (with os.chmod refused).
  * A link made after any look by path is still seen: the marker's name and
    the outside file's read-only attribute are kept.
  * A hard-linked marker is kept and the outside file stays read-only.
  * FileDispositionInfoEx refused (ERROR_INVALID_PARAMETER, as a build
    without it answers): the marker is removed the old way and a warning is
    logged.

THE SEAMS. Win32 is reached through `source_read._kernel32()`; the tests
return a stand-in that passes every call to the real kernel32 except the ones
they answer (the volume flags; FileDispositionInfoEx for the fallback). The
held open is refused at `source_read._create` as in rev 2. Synthetic files in
a temporary folder.
"""
import ctypes
import logging
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Artifacts_Collectors.crow_claw.core import source_read as sr  # noqa: E402

WINDOWS = os.name == "nt"
FILE_READ_ONLY_VOLUME = 0x00080000
ERROR_ACCESS_DENIED = 5
ERROR_INVALID_PARAMETER = 87
FILE_DISPOSITION_INFO_EX = 21
DEAD_PID = 4000001
_REAL_CHMOD = os.chmod
_REAL_STAT = os.stat
_REAL_LSTAT = os.lstat


def _marker(folder, name, random="q7w8e9r0"):
    return os.path.join(folder, ".%s.crowclaw-%d-%s.partial"
                        % (name, DEAD_PID, random))


def _write(path, data=b"half of an earlier copy"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def _writable(path):
    try:
        _REAL_CHMOD(path, stat.S_IREAD | stat.S_IWRITE)
    except OSError:
        pass


def _read_only(path):
    return not (_REAL_STAT(path).st_mode & stat.S_IWRITE)


def _value(arg):
    """A HANDLE as an int, whichever way it was passed."""
    arg = getattr(arg, "value", arg)
    return int(arg) if arg is not None else None


def _set_flags(arg, read_only):
    """Write the read-only bit into the lpFileSystemFlags argument, passed by
    byref() or as a pointer. False when there is nowhere to write it."""
    target = getattr(arg, "_obj", None)
    if target is None:
        try:
            target = arg.contents
        except (AttributeError, ValueError, TypeError):
            return False
    value = int(target.value or 0)
    target.value = (value | FILE_READ_ONLY_VOLUME) if read_only else \
        (value & ~FILE_READ_ONLY_VOLUME)
    return True


class _Kernel32(object):
    """The real kernel32 but for the calls a test answers itself."""

    def __init__(self, real, **answers):
        self._real = real
        self._answers = answers

    def __getattr__(self, name):
        answer = self._answers.get(name)
        return answer if answer is not None else getattr(self._real, name)


class _KernelCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix3_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real_kernel32 = sr._kernel32()

    def answer(self, **answers):
        fake = _Kernel32(self.real_kernel32, **answers)
        p = mock.patch.object(sr, "_kernel32", lambda: fake)
        p.start()
        self.addCleanup(p.stop)


# ----------------------------------------------------------------------------
# Low 2. The volume flags, asked of the handle every time
# ----------------------------------------------------------------------------

@unittest.skipUnless(WINDOWS, "the held open is Win32")
class TheReadOnlyQuestion(_KernelCase):

    def setUp(self):
        super(TheReadOnlyQuestion, self).setUp()
        self.medium = os.path.join(self.tmp, "medium")
        self.a = _write(os.path.join(self.medium, "SYSTEM"), b"regf" * 16)
        self.b = _write(os.path.join(self.medium, "SOFTWARE"), b"regf" * 16)
        # The held open of a file on the medium is refused with 5 (not 19),
        # so whether it is read-only is the volume's flags' to say.
        real_create = sr._create
        root = os.path.normcase(self.medium)

        def create(name, access):
            if access & sr.FILE_WRITE_ATTRIBUTES and \
                    os.path.normcase(os.fsdecode(name)).startswith(root):
                return None, ERROR_ACCESS_DENIED
            return real_create(name, access)
        p = mock.patch.object(sr, "_create", create)
        p.start()
        self.addCleanup(p.stop)
        # The volume's read-only flag, as the test sets it, whichever way it
        # is asked: by handle (the ruling) or by path (rev 2).
        self.read_only = False
        self.asked_by_handle = []

        def by_handle(handle, *rest):
            self.asked_by_handle.append(_value(handle))
            real = self.real_kernel32.GetVolumeInformationByHandleW
            ok = real(handle, *rest)
            return 1 if len(rest) > 4 and _set_flags(rest[4], self.read_only) \
                else ok

        def by_path(root_name, *rest):
            ok = self.real_kernel32.GetVolumeInformationW(root_name, *rest)
            return 1 if len(rest) > 4 and _set_flags(rest[4], self.read_only) \
                else ok
        self.answer(GetVolumeInformationByHandleW=by_handle,
                    GetVolumeInformationW=by_path)
        self.said = []
        on_read_only = lambda volume, path: self.said.append("read-only")
        on_refused = lambda path, why: self.said.append("held refused")
        sr.add_read_only_hook(on_read_only)
        self.addCleanup(sr.remove_read_only_hook, on_read_only)
        sr.add_hold_refused_hook(on_refused)
        self.addCleanup(sr.remove_hold_refused_hook, on_refused)

    def read(self, path):
        """Read `path`; what the helper reported for it, and the handle the
        read used."""
        before = len(self.said)
        with sr.open_source(path) as reader:
            reader.read(4)
            import msvcrt
            handle = msvcrt.get_osfhandle(reader.fileno())
        return self.said[before:], handle

    def test_a_volume_that_changes_is_reported_as_it_is_each_time(self):
        got = []
        for read_only, path in ((True, self.a), (False, self.b),
                                (True, self.a), (False, self.a)):
            self.read_only = read_only
            got.append(self.read(path)[0])
        self.assertEqual([["read-only"], ["held refused"], ["read-only"],
                          ["held refused"]], got,
                         "a volume whose read-only flag changed between two "
                         "refusals was reported by an older answer")

    def test_each_refusal_asks_the_handle_the_read_uses(self):
        handles = []
        for path in (self.a, self.b, self.a):
            asked = len(self.asked_by_handle)
            _, used = self.read(path)
            handles.append((self.asked_by_handle[asked:], used))
        self.assertEqual([1, 1, 1], [len(h[0]) for h in handles],
                         "each refused hold asks the volume's flags of its "
                         "handle once (GetVolumeInformationByHandleW): %r"
                         % handles)
        self.assertEqual([], [h for h in handles if h[0][0] != h[1]],
                         "the flags were asked of another handle than the one "
                         "the read uses")


# ----------------------------------------------------------------------------
# Info 1. The sweep deletes through the handle it checked
# ----------------------------------------------------------------------------

@unittest.skipUnless(WINDOWS, "the handle delete is Win32")
class TheSweepHoldsTheMarker(_KernelCase):

    def setUp(self):
        super(TheSweepHoldsTheMarker, self).setUp()
        self.out = os.path.join(self.tmp, "case")
        self.folder = os.path.join(self.out, "Prefetch")
        self.marker = _write(_marker(self.folder, "NOTEPAD.EXE-D8414F97.pf"))
        _REAL_CHMOD(self.marker, stat.S_IREAD)
        self.addCleanup(_writable, self.marker)
        self.assertTrue(sr.is_partial(self.marker))
        self.outside = os.path.join(self.tmp, "elsewhere", "evidence.bin")
        os.makedirs(os.path.dirname(self.outside))
        self.addCleanup(_writable, self.outside)
        self.chmods = []

    def spy_chmod(self, refuse=False):
        def chmod(path, *a, **k):
            self.chmods.append(os.path.basename(os.fsdecode(path)))
            if refuse:
                raise PermissionError(13, "Access is denied", path, 5)
            return _REAL_CHMOD(path, *a, **k)
        p = mock.patch.object(os, "chmod", chmod)
        p.start()
        self.addCleanup(p.stop)

    def test_the_sweep_never_calls_chmod(self):
        self.spy_chmod()
        sr.sweep_partials(self.out)
        self.assertEqual([], self.chmods, "the sweep called os.chmod")

    def test_a_read_only_marker_is_removed_without_chmod(self):
        self.spy_chmod(refuse=True)
        sr.sweep_partials(self.out)
        self.assertFalse(os.path.exists(self.marker), "a read-only marker "
                         "was left: it is deleted through its handle "
                         "(IGNORE_READONLY_ATTRIBUTE), not after a chmod")

    def test_a_link_made_after_a_look_by_path_is_still_seen(self):
        """A hard link made between a look at the marker by path (os.stat,
        os.lstat) and its delete. What decides is the link count read on the
        handle that deletes it."""
        made = []

        def racing(real):
            def look(path, *a, **k):
                result = real(path, *a, **k)
                if not made and os.path.basename(os.fsdecode(path)) == \
                        os.path.basename(self.marker):
                    os.link(self.marker, self.outside)
                    made.append(os.fsdecode(path))
                return result
            return look
        with mock.patch.object(os, "stat", racing(_REAL_STAT)), \
                mock.patch.object(os, "lstat", racing(_REAL_LSTAT)):
            sr.sweep_partials(self.out)
        if not made:
            return          # the marker was never looked at by path
        self.assertTrue(os.path.exists(self.marker), "the marker's name was "
                        "removed though a link appeared after the check")
        self.assertTrue(_read_only(self.outside), "the file behind both names "
                        "lost its read-only attribute")

    def test_a_hard_linked_marker_is_kept_and_stays_read_only(self):
        os.link(self.marker, self.outside)
        self.spy_chmod()
        sr.sweep_partials(self.out)
        self.assertTrue(os.path.exists(self.marker))
        self.assertTrue(_read_only(self.outside))
        self.assertEqual([], self.chmods)

    def test_without_file_disposition_ex_it_falls_back_and_says_so(self):
        real = self.real_kernel32.SetFileInformationByHandle

        def set_info(handle, info_class, *rest):
            if _value(info_class) == FILE_DISPOSITION_INFO_EX:
                ctypes.set_last_error(ERROR_INVALID_PARAMETER)
                return 0
            return real(handle, info_class, *rest)
        self.answer(SetFileInformationByHandle=set_info)
        with self.assertLogs("crow_claw.source_read", logging.WARNING):
            sr.sweep_partials(self.out)
        self.assertFalse(os.path.exists(self.marker), "the old way did not "
                         "remove the marker")


if __name__ == "__main__":
    unittest.main()

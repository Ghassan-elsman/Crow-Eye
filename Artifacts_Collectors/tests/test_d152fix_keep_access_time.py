r"""D152-FIX D1: a live read must not change the evidence's last-access time.

NTFS stamps a file's last-access time when it is read through an ordinary
handle (an hour or more after the last stamp, with last-access updates on,
as Windows 10/11 "system managed" has them on most volumes). The desktop's
live readers open the evidence where it lies with Python's open(), shutil's
copies or olefile, so every live parse rewrote the times it then reports:
Prefetch's own parser even restores its read with os.utime afterwards,
which is a second write to the evidence's metadata (and a USN record).

Sentinel's agent 0.1.52 fixed its side (sentinel_agent/sourceread.py): the
source is opened with CreateFileW(GENERIC_READ | FILE_WRITE_ATTRIBUTES),
SetFileTime is given a last-access FILETIME whose two DWORDs are 0xFFFFFFFF
BEFORE the first byte is read (NTFS then does not update the access time for
that handle), and where FILE_WRITE_ATTRIBUTES is refused the file is read
through a plain read-only handle instead: never a file lost for it.

THE CONTRACT: ONE shared desktop helper,
`Artifacts_Collectors/crow_claw/core/source_read.py`, in Crow-Claw so its
standard copy rung can use it standalone, with at least:

    KEEP_ACCESS_TIME = 0xFFFFFFFFFFFFFFFF
    _open_handle(path) -> (binary file object, Win32 HANDLE or None)
        CreateFileW(GENERIC_READ | FILE_WRITE_ATTRIBUTES, share read, write
        and delete, OPEN_EXISTING); refused -> a GENERIC_READ handle and
        None; both refused -> the OSError open() would raise. Elsewhere
        (open(path, "rb"), None).
    _win32_set_file_time(handle, creation, access, write) -> bool
        kernel32.SetFileTime; None is NULL (left as it is).
    open_source(path) -> a binary, read-only file object
        _open_handle, then _win32_set_file_time(handle, None,
        KEEP_ACCESS_TIME, None) once, before any byte is read. A refused
        hold is logged and the read goes on.

and every listed live reader reads the evidence through it:

    Prefetch      Prefetch_claw.PrefetchFile.open (no os.utime restore)
    LNK / JL      A_CJL_LNK_Claw.extract_artifacts_from_file (.lnk,
                  customDestinations-ms, automaticDestinations-ms: olefile
                  is given bytes or the helper's file object, not the path)
    Recycle Bin   recyclebin_claw.RecycleBinParser.parse_i_file ($I) and
                  _check_file_integrity ($R)
    Browser       Browser_Claw._copy_sqlite_with_sidecars (the shared-read
                  rung), _load_json, _copy_payload, _mozlz4_decompress;
                  and (the lead's ruling 4) _leveldb_iter_log and
                  _leveldb_iter_table, _parse_chromium_sessions, the
                  block-file cache (_blockfile_entries' index,
                  _BlockfileReader's data_N and f_ files), the Simple Cache
                  keys (_simple_cache_key, _parse_chromium_cache), the
                  service worker (_parse_chromium_service_worker: index.txt
                  and each entry), _parse_gecko_cache, and the version files
                  (_chromium_last_version, _gecko_last_version)
    Copies and    (the lead's ruling 5) utils/custody.sha256_file on a live
    hashes        source, A_CJL_LNK_Claw.safe_copy, Crow-Claw's
                  ArtifactCollector.copy_file_safe
    Hives        live_hive_access._try_file_ladder -> Crow-Claw's
                  StandardCopyStrategy (an unloaded user hive is not locked,
                  so the standard rung reads the live file)
    Event logs    WinLog_Claw.setupapi_sections (the one file the live event
                  log parser opens itself; the channels are read through
                  EvtQuery, which opens no evidence file in this process)

HOW IT IS PROVED
  * the helper, by a spy of its two Win32 calls (any platform);
  * the helper, on this volume: the access time held, a refused
    FILE_WRITE_ATTRIBUTES (a real deny ACE) still read, a missing file
    raising as open() does;
  * each reader, by a watch on every plain way to read a file by its path
    (builtins.open, os.open, shutil.copy / copy2 / copyfile,
    _winapi.CopyFile2) and on os.utime: none may touch the watched evidence
    file; and a spy on the helper's _open_handle, which every route through
    the helper opens with: each watched file must be opened there, so a
    reader cannot pass by not reading the evidence (any platform);
  * each reader, on this volume: the evidence's access time is the same
    after the read (skipped, saying why, on a volume that does not update
    access times). On Python 3.12 shutil.copy2 is CopyFile2, which happens
    to leave the source's access time alone, so the copy2 readers (the
    standard rung, the hive ladder, the browser database group, safe_copy,
    copy_file_safe) pass this
    half today; a copy2 that reads through copyfile (no CopyFile2) stamps.
    The watch is what holds them to the helper, whatever the interpreter;
  * statically: each reader module (custody and Crow-Claw's collector
    included) imports the helper and none makes its own SetFileTime call.

Synthetic files only, in a temporary folder. Nothing is elevated.
"""
import ast
import builtins
import datetime
import hashlib
import importlib
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
COLLECTORS = os.path.join(ROOT, "Artifacts_Collectors")
for _p in (ROOT, os.path.join(COLLECTORS, "tests", "lic_images")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

WINDOWS = os.name == "nt"
HELPER = "Artifacts_Collectors.crow_claw.core.source_read"
KEEP = 0xFFFFFFFFFFFFFFFF
NS = 1000000000
# The evidence's own last access, long before the test: 2024-01-01 00:00 UTC.
T0_NS = 1704067200 * NS
_REAL_OPEN = builtins.open
_REAL_OS_OPEN = os.open
_REAL_UTIME = os.utime
_REAL_COPY = shutil.copy
_REAL_COPY2 = shutil.copy2
_REAL_COPYFILE = shutil.copyfile

# The reader modules and the copy rung that must use the helper.
READER_MODULES = (
    "Artifacts_Collectors/Prefetch_claw.py",
    "Artifacts_Collectors/A_CJL_LNK_Claw.py",
    "Artifacts_Collectors/recyclebin_claw.py",
    "Artifacts_Collectors/Browser_Claw.py",
    "Artifacts_Collectors/WinLog_Claw.py",
    "Artifacts_Collectors/crow_claw/core/standard_copy_strategy.py",
    # The lead's ruling 5: hashing or copying a live source keeps its time.
    "Artifacts_Collectors/crow_claw/core/collector.py",
    "utils/custody.py",
)


def helper(case):
    try:
        return importlib.import_module(HELPER)
    except ImportError as exc:
        case.fail("%s is missing (%s): the desktop has no reader that keeps "
                  "a source's last-access time" % (HELPER, exc))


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


_UPDATES = {}


def _volume_updates_access_times(folder):
    """True when a plain read here stamps the access time. Once per volume."""
    drive = os.path.splitdrive(os.path.abspath(folder))[0].upper()
    if drive not in _UPDATES:
        probe = _write(os.path.join(folder, "probe.bin"), b"probe" * 100)
        _set_atime(probe)
        with _REAL_OPEN(probe, "rb") as fh:
            fh.read()
        _UPDATES[drive] = _atime_s(probe) != T0_NS // NS
        os.remove(probe)
    return _UPDATES[drive]


# ----------------------------------------------------------------------------
# A watch on every plain way to read a file by its path
# ----------------------------------------------------------------------------

class PlainReads(object):
    """Records each plain read, copy or utime of a watched path. Everything
    goes through to the real call: the watch only notes."""

    def __init__(self, *paths):
        self.watched = set(_norm(p) for p in paths)
        self.seen = []
        self._patches = []
        # Raised while the helper's own _open_handle runs: what the helper
        # does to open a file is the helper's business (off Windows it is a
        # plain open, by contract), not a reader's plain read.
        self.paused = 0

    def _is_watched(self, path):
        if self.paused or isinstance(path, int) or path is None:
            return False
        try:
            return _norm(path) in self.watched
        except (TypeError, ValueError):
            return False

    def _open(self, file, mode="r", *args, **kwargs):
        if self._is_watched(file) and not any(c in mode for c in "wax+"):
            self.seen.append(("open", os.path.basename(os.fsdecode(file)), mode))
        return _REAL_OPEN(file, mode, *args, **kwargs)

    def _os_open(self, path, flags, *args, **kwargs):
        if self._is_watched(path) and not flags & (os.O_WRONLY | os.O_RDWR):
            self.seen.append(("os.open", os.path.basename(os.fsdecode(path))))
        return _REAL_OS_OPEN(path, flags, *args, **kwargs)

    def _copier(self, name, real):
        def copy(src, dst, *args, **kwargs):
            if self._is_watched(src):
                self.seen.append((name, os.path.basename(os.fsdecode(src))))
            return real(src, dst, *args, **kwargs)
        return copy

    def _utime(self, path, *args, **kwargs):
        if self._is_watched(path):
            self.seen.append(("os.utime", os.path.basename(os.fsdecode(path))))
        return _REAL_UTIME(path, *args, **kwargs)

    def __enter__(self):
        self._patches = [
            mock.patch("builtins.open", self._open),
            mock.patch.object(os, "open", self._os_open),
            mock.patch.object(os, "utime", self._utime),
            mock.patch.object(shutil, "copy", self._copier("shutil.copy",
                                                           _REAL_COPY)),
            mock.patch.object(shutil, "copy2", self._copier("shutil.copy2",
                                                            _REAL_COPY2)),
            mock.patch.object(shutil, "copyfile", self._copier(
                "shutil.copyfile", _REAL_COPYFILE)),
        ]
        try:
            import _winapi
        except ImportError:
            _winapi = None
        if _winapi is not None and hasattr(_winapi, "CopyFile2"):
            real = _winapi.CopyFile2
            self._patches.append(mock.patch.object(
                _winapi, "CopyFile2", self._copier("_winapi.CopyFile2", real)))
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()
        return False


# ----------------------------------------------------------------------------
# Synthetic evidence
# ----------------------------------------------------------------------------

def _filetime(unix_seconds):
    return int((unix_seconds + 11644473600) * 10000000)


def prefetch_bytes():
    import make_content
    return make_content.prefetch_v23("NOTEPAD.EXE", 0xD8414F97, 7, 1772366400)


def lnk_bytes():
    """A shell link header and nothing else (LinkFlags 0)."""
    clsid = bytes.fromhex("0114020000000000c000000000000046")
    return (struct.pack("<I", 0x4C) + clsid + struct.pack("<II", 0, 0x20) +
            struct.pack("<QQQ", _filetime(1767225600), _filetime(1767312000),
                        _filetime(1767398400)) +
            struct.pack("<IiIHHII", 1234, 0, 1, 0, 0, 0, 0))


def recycle_i_bytes(path=r"C:\Users\alice.d152fix\Documents\plan.docx",
                    size=4096):
    name = path.encode("utf-16-le") + b"\x00\x00"
    return (struct.pack("<QQQI", 2, size, _filetime(1767225600),
                        len(name) // 2) + name)


USER = "alice.d152fix"
NOW = "2026-12-11 00:00:00"
LDB_KEY = b"_https://example.test\x00\x01d152fix"
LDB_VALUE = b"\x01stored value"
CACHE_URL = "https://example.test/app.js"
CACHE_KEY = "_dk_https://example.test https://example.test " + CACHE_URL


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def leveldb_log_bytes():
    """One FULL physical record holding a one-put WriteBatch."""
    batch = (struct.pack("<QI", 7, 1) + b"\x01" + _varint(len(LDB_KEY)) +
             LDB_KEY + _varint(len(LDB_VALUE)) + LDB_VALUE)
    return struct.pack("<IHB", 0, len(batch), 1) + batch


def simple_cache_bytes(key):
    """A Simple Cache entry header (magic, version 5, key length, hash) and
    its key, then a little body."""
    raw = key.encode("utf-8")
    return (struct.pack("<QIII", 0xFCFB6D1BA7725C30, 5, len(raw), 0x1234) +
            raw + b"body" * 8)


def gecko_cache_bytes(body, key):
    """A cache2 entry: the body, its metadata (nine big-endian words, the
    last the key's size, then the key), and the metadata's offset."""
    raw = key.encode("utf-8")
    meta = struct.pack(">9I", 3, 1, 1767225600, 1767225600, 1, 0, 0, 0,
                       len(raw)) + raw + b"\x00"
    return body + meta + struct.pack(">I", len(body))


class _Rows(object):
    """A writer that keeps what the parser adds, as dicts per table."""

    def __init__(self):
        self.tables = {}

    def add(self, table, cols, rows):
        self.tables.setdefault(table, []).extend(
            dict(zip(cols, row)) for row in rows)


def setupapi_text():
    return ("[Device Install Log]\r\n"
            "     OS Version = 10.0.26100\r\n"
            "[BeginLog]\r\n"
            "[Boot Session: 2026/03/01 08:00:00.000]\r\n"
            ">>>  [Device Install (Hardware initiated) - USB\\VID_0781&PID_5567\\D152FIX]\r\n"
            ">>>  Section start 2026/03/01 09:00:00.000\r\n"
            "<<<  Section end 2026/03/01 09:00:01.000\r\n"
            "<<<  [Exit status: SUCCESS]\r\n").encode("utf-8")


# ----------------------------------------------------------------------------
# 1. The helper, by a spy (any platform)
# ----------------------------------------------------------------------------

class _Counted(object):
    """A file object that counts the bytes read through it."""

    def __init__(self, real):
        self._real = real
        self.bytes_read = 0

    def read(self, *args):
        data = self._real.read(*args)
        self.bytes_read += len(data)
        return data

    def readinto(self, buffer):
        n = self._real.readinto(buffer) or 0
        self.bytes_read += n
        return n

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._real.close()
        return False


class TheHelperHoldsTheAccessTime(unittest.TestCase):

    def setUp(self):
        self.sr = helper(self)
        self.root = tempfile.mkdtemp(prefix="d152fix_d1_spy_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.path = _write(os.path.join(self.root, "CMD.EXE-0BD30981.pf"),
                           prefetch_bytes())

    def spy(self, answer=True):
        calls, opened = [], []

        def open_handle(path):
            reader = _Counted(_REAL_OPEN(path, "rb"))
            opened.append(reader)
            return reader, reader

        def set_file_time(handle, creation, access, write):
            calls.append({"handle": handle, "creation": creation,
                          "access": access, "write": write,
                          "read_before": handle.bytes_read})
            return answer
        return calls, opened, open_handle, set_file_time

    def test_the_value_is_both_dwords_all_ones(self):
        self.assertEqual(KEEP, self.sr.KEEP_ACCESS_TIME)

    def test_open_source_holds_before_the_first_byte(self):
        calls, opened, open_handle, set_file_time = self.spy()
        with mock.patch.object(self.sr, "_open_handle", open_handle), \
                mock.patch.object(self.sr, "_win32_set_file_time",
                                  set_file_time):
            with self.sr.open_source(self.path) as fh:
                data = fh.read()
        self.assertEqual(prefetch_bytes(), data)
        self.assertEqual(1, len(opened))
        self.assertEqual(1, len(calls), "SetFileTime once per handle")
        call = calls[0]
        self.assertIs(opened[0], call["handle"])
        self.assertIsNone(call["creation"], "creation time left alone")
        self.assertEqual(KEEP, call["access"],
                         "lpLastAccessTime = 0xFFFFFFFF/0xFFFFFFFF")
        self.assertIsNone(call["write"], "write time left alone")
        self.assertEqual(0, call["read_before"],
                         "the hold comes before any byte is read")

    def test_with_no_handle_it_reads_and_asks_nothing(self):
        """The read-only fallback has no handle to hold: the bytes are
        still read, and SetFileTime is not called."""
        calls, _o, _oh, set_file_time = self.spy()
        with mock.patch.object(self.sr, "_open_handle",
                               lambda path: (_REAL_OPEN(path, "rb"), None)), \
                mock.patch.object(self.sr, "_win32_set_file_time",
                                  set_file_time):
            with self.sr.open_source(self.path) as fh:
                self.assertEqual(prefetch_bytes(), fh.read())
        self.assertEqual([], calls)

    def test_a_refused_hold_never_drops_the_source(self):
        calls, _o, open_handle, set_file_time = self.spy(answer=False)
        with mock.patch.object(self.sr, "_open_handle", open_handle), \
                mock.patch.object(self.sr, "_win32_set_file_time",
                                  set_file_time):
            with self.sr.open_source(self.path) as fh:
                self.assertEqual(prefetch_bytes(), fh.read())
        self.assertEqual(1, len(calls))


# ----------------------------------------------------------------------------
# 2. The helper, on this volume
# ----------------------------------------------------------------------------

@unittest.skipUnless(WINDOWS, "SetFileTime, ACLs and NTFS access times are Windows")
class TheHelperOnThisVolume(unittest.TestCase):

    def setUp(self):
        self.sr = helper(self)
        self.root = tempfile.mkdtemp(prefix="d152fix_d1_vol_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.path = _write(os.path.join(self.root, "CMD.EXE-0BD30981.pf"),
                           prefetch_bytes())

    def test_the_access_time_is_held(self):
        if not _volume_updates_access_times(self.root):
            self.skipTest("this volume does not update last-access times "
                          "(fsutil behavior query disablelastaccess)")
        _set_atime(self.path)
        with self.sr.open_source(self.path) as fh:
            self.assertEqual(prefetch_bytes(), fh.read())
        self.assertEqual(T0_NS // NS, _atime_s(self.path),
                         "open_source moved the last-access time")

    def test_write_attributes_refused_falls_back_to_a_read(self):
        """A deny ACE on FILE_WRITE_ATTRIBUTES (WA) for Everyone: the held
        open is refused, the plain read is not, and the file is read."""
        everyone = "*S-1-1-0"
        denied = subprocess.run(
            ["icacls", self.path, "/deny", everyone + ":(WA)"],
            capture_output=True, timeout=30)
        self.addCleanup(subprocess.run,
                        ["icacls", self.path, "/remove:d", everyone],
                        capture_output=True, timeout=30)
        if denied.returncode != 0:
            self.skipTest("icacls could not add the deny ACE: %r"
                          % denied.stderr[:200])
        try:
            _REAL_UTIME(self.path, None)
        except PermissionError:
            pass
        else:
            self.skipTest("the deny ACE did not refuse FILE_WRITE_ATTRIBUTES")
        with _REAL_OPEN(self.path, "rb") as fh:          # control: readable
            self.assertEqual(prefetch_bytes(), fh.read())
        with self.sr.open_source(self.path) as fh:
            self.assertEqual(prefetch_bytes(), fh.read(),
                             "a file whose attributes cannot be written was "
                             "not read: a source lost for the hold")

    def test_a_missing_file_raises_as_open_would(self):
        missing = os.path.join(self.root, "GONE.EXE-00000000.pf")
        with self.assertRaises(FileNotFoundError):
            self.sr.open_source(missing)


# ----------------------------------------------------------------------------
# 3. Every listed reader: no plain read, and the access time kept
# ----------------------------------------------------------------------------

class ReaderCase(unittest.TestCase):
    """`self.evidence(name, data)` writes a synthetic source with an old
    access time; `self.read_through(fn, *watched)` runs a reader under the
    watch and returns its answer; `self.assertKept()` checks the time on a
    volume that stamps."""

    real_volume = False

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="d152fix_d1_rd_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.src = os.path.join(self.root, "live")
        self.out = os.path.join(self.root, "out")
        os.makedirs(self.out)
        if self.real_volume:
            if not WINDOWS:
                self.skipTest("NTFS access times are Windows")
            if not _volume_updates_access_times(self.root):
                self.skipTest("this volume does not update last-access "
                              "times: a read here cannot show the stamp")

    def evidence(self, name, data):
        path = _write(os.path.join(self.src, name), data)
        _set_atime(path)
        return path

    def read_through(self, fn, *watched):
        """Run the reader under the watch. Off the real volume, also spy on
        the helper's `_open_handle` (every route through the helper opens
        there, by contract): each watched file must be opened through it, so
        a reader cannot pass by not reading the evidence at all."""
        if self.real_volume:
            return fn()
        try:
            sr = importlib.import_module(HELPER)
        except ImportError:
            sr = None
        routed = []
        with PlainReads(*watched) as watch:
            patches = []
            if sr is not None and hasattr(sr, "_open_handle"):
                real = sr._open_handle

                def spy(path, *args, **kwargs):
                    routed.append(_norm(path))
                    watch.paused += 1
                    try:
                        return real(path, *args, **kwargs)
                    finally:
                        watch.paused -= 1
                patches.append(mock.patch.object(sr, "_open_handle", spy))
            for p in patches:
                p.start()
            try:
                answer = fn()
            finally:
                for p in reversed(patches):
                    p.stop()
        self.assertEqual([], watch.seen,
                         "the live reader opened the evidence itself "
                         "(not through %s): %s" % (HELPER, watch.seen))
        if sr is None:
            self.fail("%s is missing: the reader cannot read through it"
                      % HELPER)
        missing = [os.path.basename(p) for p in watched
                   if _norm(p) not in routed]
        self.assertEqual([], missing,
                         "these evidence files were never opened through the "
                         "helper's _open_handle")
        return answer

    def assertKept(self, *paths):
        for path in paths:
            self.assertEqual(T0_NS // NS, _atime_s(path),
                             "%s's last-access time moved"
                             % os.path.basename(path))


class _Readers(object):
    """The readers, each a test; run twice: under the watch (no plain read)
    and on the real volume (the time kept)."""

    def test_prefetch(self):
        from Artifacts_Collectors.Prefetch_claw import PrefetchFile
        pf = self.evidence("NOTEPAD.EXE-D8414F97.pf", prefetch_bytes())
        got = self.read_through(lambda: PrefetchFile.open(pf), pf)
        self.assertEqual("NOTEPAD.EXE", (got.header.executable_filename or "")
                         .strip("\x00").strip())
        self.assertEqual(7, got.run_count)
        if self.real_volume:
            self.assertKept(pf)

    def test_lnk_file(self):
        from Artifacts_Collectors import A_CJL_LNK_Claw as lnk
        path = self.evidence("report.docx.lnk", lnk_bytes())
        rows = self.read_through(
            lambda: lnk.extract_artifacts_from_file(path), path)
        self.assertEqual(1, len(rows), "the shortcut was not read")
        self.assertTrue(rows[0].get("Time_Creation"),
                        "the shortcut's header times were not read")
        if self.real_volume:
            self.assertKept(path)

    def test_custom_jump_list(self):
        from Artifacts_Collectors import A_CJL_LNK_Claw as lnk
        path = self.evidence("5f7b5f1e01b83767.customDestinations-ms",
                             struct.pack("<III", 2, 1, 0) + lnk_bytes() +
                             b"\xab\xfb\xbf\xba")
        self.read_through(lambda: lnk.extract_artifacts_from_file(path), path)
        if self.real_volume:
            self.assertKept(path)

    def test_automatic_jump_list(self):
        from Artifacts_Collectors import A_CJL_LNK_Claw as lnk
        # Not a compound file: olefile only has to look at it to say so.
        path = self.evidence("5f7b5f1e01b83767.automaticDestinations-ms",
                             b"\x00" * 1024)
        self.read_through(lambda: lnk.extract_artifacts_from_file(path), path)
        if self.real_volume:
            self.assertKept(path)

    def test_recycle_bin_i_file(self):
        from Artifacts_Collectors.recyclebin_claw import RecycleBinParser
        path = self.evidence("$IAB12CD.docx", recycle_i_bytes())
        entry = self.read_through(
            lambda: RecycleBinParser().parse_i_file(path, "S-1-5-21-1-2-3-1001"),
            path)
        self.assertIsNotNone(entry, "the $I file was not read")
        self.assertEqual(r"C:\Users\alice.d152fix\Documents\plan.docx",
                         entry.original_path)
        self.assertEqual(4096, entry.file_size)
        if self.real_volume:
            self.assertKept(path)

    def test_recycle_bin_r_file_integrity(self):
        from Artifacts_Collectors.recyclebin_claw import RecycleBinParser
        body = b"deleted body " * 300
        path = self.evidence("$RAB12CD.docx", body)
        ok = self.read_through(
            lambda: RecycleBinParser()._check_file_integrity(path, len(body)),
            path)
        self.assertTrue(ok)
        if self.real_volume:
            self.assertKept(path)

    def test_browser_database_group(self):
        from Artifacts_Collectors import Browser_Claw as bc
        db = os.path.join(self.src, "History")
        os.makedirs(self.src, exist_ok=True)
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT)")
        conn.executemany("INSERT INTO urls (url) VALUES (?)",
                         [("https://example.test/%d" % i,) for i in range(3)])
        conn.commit()
        conn.close()
        _set_atime(db)
        tmp = os.path.join(self.out, "work")
        os.makedirs(tmp)
        del bc._UNREAD[:]
        bc._COPY_SOURCE.clear()
        self.addCleanup(bc._COPY_SOURCE.clear)
        copy = self.read_through(
            lambda: bc._copy_sqlite_with_sidecars(db, tmp), db)
        self.assertTrue(copy and os.path.isfile(copy),
                        "the database was not copied: %s" % bc._UNREAD)
        # The comparison read is the test's own, after the reader: the time
        # half is test_browser_database_group_time.
        with _REAL_OPEN(copy, "rb") as a, _REAL_OPEN(db, "rb") as b:
            self.assertEqual(b.read(), a.read())

    def test_browser_database_group_time(self):
        if not self.real_volume:
            self.skipTest("the time half of test_browser_database_group")
        from Artifacts_Collectors import Browser_Claw as bc
        db = os.path.join(self.src, "Cookies")
        os.makedirs(self.src, exist_ok=True)
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE cookies (host_key TEXT)")
        conn.execute("INSERT INTO cookies VALUES ('example.test')")
        conn.commit()
        conn.close()
        _set_atime(db)
        tmp = os.path.join(self.out, "work2")
        os.makedirs(tmp)
        self.addCleanup(bc._COPY_SOURCE.clear)
        self.assertTrue(bc._copy_sqlite_with_sidecars(db, tmp))
        self.assertKept(db)

    def test_browser_preferences_json(self):
        from Artifacts_Collectors import Browser_Claw as bc
        prefs = {"profile": {"name": "Person 1"}, "d152fix": True}
        path = self.evidence("Preferences", json.dumps(prefs).encode("utf-8"))
        got = self.read_through(lambda: bc._load_json(path), path)
        self.assertEqual(prefs, got)
        if self.real_volume:
            self.assertKept(path)

    def test_browser_cache_payload(self):
        from Artifacts_Collectors import Browser_Claw as bc
        body = b"\x89PNG\r\n\x1a\n" + b"\x00" * 2048
        path = self.evidence("f_00000a", body)
        dest = os.path.join(self.out, "f_00000a")
        used = self.read_through(lambda: bc._copy_payload(path, dest), path)
        with _REAL_OPEN(used, "rb") as fh:
            self.assertEqual(body, fh.read())
        if self.real_volume:
            self.assertKept(path)

    def test_browser_mozlz4(self):
        from Artifacts_Collectors import Browser_Claw as bc
        path = self.evidence("recovery.jsonlz4", b"mozLz40\x00" +
                             struct.pack("<I", 2) + b"\x20{}")
        self.read_through(lambda: bc._mozlz4_decompress(path), path)
        if self.real_volume:
            self.assertKept(path)

    def test_unloaded_user_hive(self):
        from Artifacts_Collectors import live_hive_access as lha
        body = b"regf" + b"\x00" * 4092
        path = self.evidence("NTUSER.DAT", body)
        dest = os.path.join(self.out, "NTUSER.DAT[alice]")
        got, route = self.read_through(
            lambda: lha._try_file_ladder(path, dest, False), path)
        self.assertEqual(dest, got, "the hive was not acquired (%s)" % route)
        with _REAL_OPEN(dest, "rb") as fh:
            self.assertEqual(body, fh.read())
        if self.real_volume:
            self.assertKept(path)

    def test_crow_claw_standard_rung(self):
        from Artifacts_Collectors.crow_claw.core.standard_copy_strategy import \
            StandardCopyStrategy
        body = b"MAM\x04" + bytes(range(256)) * 16
        path = self.evidence("CMD.EXE-0BD30981.pf", body)
        dest = os.path.join(self.out, "CMD.EXE-0BD30981.pf")
        result = self.read_through(
            lambda: StandardCopyStrategy().access_file(path, dest), path)
        self.assertTrue(result.success, getattr(result, "error", result))
        self.assertEqual("standard", result.strategy_used)
        with _REAL_OPEN(dest, "rb") as fh:
            self.assertEqual(body, fh.read())
        if self.real_volume:
            self.assertKept(path)

    def test_setupapi_log(self):
        from Artifacts_Collectors import WinLog_Claw as wl
        path = self.evidence("setupapi.dev.log", setupapi_text())
        sections = self.read_through(
            lambda: list(wl.setupapi_sections(path)), path)
        self.assertTrue(sections, "the setupapi log was not read")
        if self.real_volume:
            self.assertKept(path)

    # -- The lead's ruling 4: the browser's other live reads ---------------

    def _profile(self, **extra):
        from Artifacts_Collectors import Browser_Claw as bc
        os.makedirs(self.src, exist_ok=True)
        fields = dict(browser="Chrome", vendor="chromium", user_name=USER,
                      sid="S-1-5-21-1-2-3-1001", profile="Default",
                      root_dir=self.src)
        fields.update(extra)
        return bc.ProfileSource(**fields)

    def test_browser_leveldb_log(self):
        from Artifacts_Collectors import Browser_Claw as bc
        path = self.evidence(os.path.join("Local Storage", "leveldb",
                                          "000003.log"), leveldb_log_bytes())
        got = self.read_through(lambda: list(bc._leveldb_iter_log(path)), path)
        self.assertIn((LDB_KEY, LDB_VALUE), [(k, v) for k, v, _d, _s in got],
                      "the LevelDB log was not read")
        if self.real_volume:
            self.assertKept(path)

    def test_browser_leveldb_table(self):
        from Artifacts_Collectors import Browser_Claw as bc
        # Not a table (no footer magic): the reader has to read it to say so.
        path = self.evidence(os.path.join("Local Storage", "leveldb",
                                          "000005.ldb"), b"\x00" * 96)
        self.read_through(lambda: list(bc._leveldb_iter_table(path)), path)
        if self.real_volume:
            self.assertKept(path)

    def test_browser_sessions(self):
        from Artifacts_Collectors import Browser_Claw as bc
        path = self.evidence(os.path.join("Sessions", "Session_13350000000000000"),
                             b"SNSS" + struct.pack("<i", 3))
        writer = _Rows()
        self.read_through(lambda: bc._parse_chromium_sessions(
            self._profile(), writer, NOW), path)
        if self.real_volume:
            self.assertKept(path)

    def test_browser_block_file_cache(self):
        from Artifacts_Collectors import Browser_Claw as bc
        cache = os.path.join("Cache", "Cache_Data")
        index = self.evidence(os.path.join(cache, "index"), b"\x00" * 96)
        data_1 = self.evidence(os.path.join(cache, "data_1"),
                               struct.pack("<I", 0xC104CAC3) + b"\x00" * 8188
                               + b"block one " * 4)
        body = b"\x1f\x8b external body " * 16
        f_file = self.evidence(os.path.join(cache, "f_00000a"), body)
        cache_dir = os.path.dirname(index)

        def read():
            list(bc._blockfile_entries(cache_dir))      # the index
            reader = bc._BlockfileReader(cache_dir)
            # file type 0: the body lives in f_00000a.
            return reader._data_file(1), reader.read(0x80000000 | 0x000A)
        blob, got = self.read_through(read, index, data_1, f_file)
        self.assertTrue(blob, "data_1 was not read")
        self.assertEqual(body, got, "f_00000a was not read")
        if self.real_volume:
            self.assertKept(index, data_1, f_file)

    def test_browser_simple_cache_key(self):
        from Artifacts_Collectors import Browser_Claw as bc
        path = self.evidence(os.path.join("Cache", "Cache_Data",
                                          "0123456789abcdef_0"),
                             simple_cache_bytes(CACHE_KEY))
        got = self.read_through(lambda: bc._simple_cache_key(path), path)
        self.assertEqual(CACHE_URL, got)
        if self.real_volume:
            self.assertKept(path)

    def test_browser_simple_cache_entries(self):
        from Artifacts_Collectors import Browser_Claw as bc
        path = self.evidence(os.path.join("Cache", "Cache_Data",
                                          "0123456789abcdef_0"),
                             simple_cache_bytes(CACHE_KEY))
        writer = _Rows()
        self.read_through(lambda: bc._parse_chromium_cache(
            self._profile(), writer, NOW, self.out, self.out), path)
        self.assertIn(CACHE_URL, [r.get("url") for r in
                                  writer.tables.get("browser_cache", [])])
        if self.real_volume:
            self.assertKept(path)

    def test_browser_service_worker(self):
        from Artifacts_Collectors import Browser_Claw as bc
        scope = os.path.join("Service Worker", "CacheStorage", "a1b2c3d4e5f6")
        index = self.evidence(os.path.join(scope, "index.txt"),
                              b"https://example.test/")
        entry = self.evidence(os.path.join(scope, "cache-0001",
                                           "fedcba9876543210_0"),
                              simple_cache_bytes(CACHE_URL) + b"\x00" * 64)
        writer = _Rows()
        self.read_through(lambda: bc._parse_chromium_service_worker(
            self._profile(), writer, NOW, self.out), index, entry)
        self.assertIn(CACHE_URL, [r.get("resource_url") for r in
                                  writer.tables.get("browser_service_worker", [])])
        if self.real_volume:
            self.assertKept(index, entry)

    def test_browser_gecko_cache(self):
        from Artifacts_Collectors import Browser_Claw as bc
        path = self.evidence(os.path.join("cache2", "entries",
                                          "0A1B2C3D4E5F60718293A4B5C6D7E8F901234567"),
                             gecko_cache_bytes(b"gecko body " * 20,
                                               "a,:" + CACHE_URL))
        writer = _Rows()
        ps = self._profile(browser="Firefox", vendor="gecko",
                           cache_dir=os.path.join(self.src, "cache2"))
        self.read_through(lambda: bc._parse_gecko_cache(
            ps, writer, NOW, self.out, self.out), path)
        self.assertIn(CACHE_URL, [r.get("url") for r in
                                  writer.tables.get("browser_cache", [])])
        if self.real_volume:
            self.assertKept(path)

    def test_browser_version_files(self):
        from Artifacts_Collectors import Browser_Claw as bc
        last = self.evidence(os.path.join("User Data", "Last Version"),
                             b"152.0.7977.83")
        compat = self.evidence(os.path.join("Firefox", "compatibility.ini"),
                               b"[Compatibility]\r\n"
                               b"LastVersion=156.0.1_20260921121718/20260921121718\r\n")
        chromium = self._profile(
            root_dir=os.path.join(self.src, "User Data", "Default"),
            local_state_path=os.path.join(self.src, "User Data", "Local State"))
        gecko = self._profile(browser="Firefox", vendor="gecko",
                              root_dir=os.path.dirname(compat))
        got = self.read_through(lambda: (bc._chromium_last_version(chromium),
                                         bc._gecko_last_version(gecko)),
                                last, compat)
        self.assertEqual(("152.0.7977.83", "156.0.1"), got)
        if self.real_volume:
            self.assertKept(last, compat)

    # -- The lead's ruling 5: hashing or copying a live source -------------

    def test_custody_hash_of_a_live_source(self):
        from utils import custody
        body = b"MAM\x04" + bytes(range(256)) * 40
        path = self.evidence("CMD.EXE-0BD30981.pf", body)
        got = self.read_through(lambda: custody.sha256_file(path), path)
        self.assertEqual((hashlib.sha256(body).hexdigest(), len(body)), got)
        if self.real_volume:
            self.assertKept(path)

    def test_lnk_safe_copy(self):
        from Artifacts_Collectors import A_CJL_LNK_Claw as lnk
        path = self.evidence("report.docx.lnk", lnk_bytes())
        dest = os.path.join(self.out, "report.docx.lnk")
        ok = self.read_through(lambda: lnk.safe_copy(path, dest), path)
        self.assertTrue(ok)
        with _REAL_OPEN(dest, "rb") as fh:
            self.assertEqual(lnk_bytes(), fh.read())
        if self.real_volume:
            self.assertKept(path)

    def test_crow_claw_copy_file_safe(self):
        from Artifacts_Collectors.crow_claw.core import collector as cc
        body = b"regf" + b"\x5a" * 8188
        path = self.evidence("NTUSER.DAT", body)
        ok, size, err = self.read_through(
            lambda: cc.ArtifactCollector(is_admin=False).copy_file_safe(
                path, self.out), path)
        self.assertTrue(ok, err)
        self.assertEqual(len(body), size)
        with _REAL_OPEN(os.path.join(self.out, "NTUSER.DAT"), "rb") as fh:
            self.assertEqual(body, fh.read())
        if self.real_volume:
            self.assertKept(path)


class NoReaderOpensTheEvidenceItself(_Readers, ReaderCase):
    real_volume = False


class EveryReaderKeepsTheAccessTime(_Readers, ReaderCase):
    real_volume = True


# ----------------------------------------------------------------------------
# 4. Statically: one helper, and the readers import it
# ----------------------------------------------------------------------------

class OneHelperEverywhere(unittest.TestCase):

    def _source(self, rel):
        with _REAL_OPEN(os.path.join(ROOT, *rel.split("/")), encoding="utf-8",
                        errors="replace") as fh:
            return fh.read()

    def test_the_helper_exists_where_the_contract_puts_it(self):
        self.assertTrue(os.path.isfile(os.path.join(
            COLLECTORS, "crow_claw", "core", "source_read.py")),
            "Artifacts_Collectors/crow_claw/core/source_read.py is missing")

    def test_each_reader_module_imports_the_helper(self):
        missing = []
        for rel in READER_MODULES:
            tree = ast.parse(self._source(rel))
            found = False
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""] + [a.name for a in node.names]
                    if any("source_read" in (n or "") for n in names):
                        found = True
                elif isinstance(node, ast.Import):
                    if any("source_read" in a.name for a in node.names):
                        found = True
            if not found:
                missing.append(rel)
        self.assertEqual([], missing,
                         "these live readers do not use the shared helper")

    def test_no_reader_makes_its_own_hold(self):
        own = [rel for rel in READER_MODULES
               if "SetFileTime" in self._source(rel)]
        self.assertEqual([], own,
                         "the hold lives in the helper only: one way to keep "
                         "the access time, not one per reader")


if __name__ == "__main__":
    unittest.main()

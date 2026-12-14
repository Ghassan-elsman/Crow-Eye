r"""Reading a live source without changing its last-access time (D152-FIX D1).

WHY. NTFS stamps a file's last-access time when it is read through an
ordinary handle. The desktop's live readers opened the evidence where it lies
with Python's open(), shutil's copies or olefile, so a live parse rewrote the
very times it then reported. Prefetch even put its read back with os.utime
afterwards: a second write to the evidence's metadata, and a USN record.

HOW. SetFileTime with a last-access FILETIME whose two DWORDs are both
0xFFFFFFFF tells NTFS not to update the access time for any operation on that
handle. It needs FILE_WRITE_ATTRIBUTES on the handle, which Python's own
open() never asks for, so the source is opened with CreateFileW and wrapped as
an ordinary binary file object. The hold is set once, before the first byte
is read: a hold set after a read is too late.

NEVER A FILE LOST FOR IT. Where FILE_WRITE_ATTRIBUTES is refused (an ACL that
grants read only, a read-only volume) and a plain read open is allowed, the
file is read through the plain handle and the log says, once per file, that
its access time could not be held; so does a SetFileTime refused. Only when
even the plain open fails does this raise, as open() would (WinError 32 is a
PermissionError, 2 a FileNotFoundError), so Crow-Claw's ladder still moves on
to the shadow copy and the raw read exactly as before.

A shadow copy's device path (\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopyN)
is a read-only snapshot: reading it cannot move the live file's time, so it is
opened read-only, no hold is asked for and nothing is said.

EVERY RUN IS TOLD. The log line is once per file per process; a hold refused
is also handed, every time, to the hooks registered with
`add_hold_refused_hook` - the chain-of-custody record (utils/custody.py)
registers one and notes the file in the run that read it. Crow-Claw run on
its own has no hook and only logs (D152-FIX2 L5).

A READ-ONLY MEDIUM IS ONE NOTE, NOT ONE PER FILE (FIX2 rev 2 L-c). On a
write-blocked or read-only volume the held open is refused with WinError 19
(ERROR_WRITE_PROTECT), or the volume's own flags say it is read-only. Its
access times cannot change there, so nothing is said for each file: the hooks
registered with `add_read_only_hook` are told the volume, and the custody
record notes it once per run.

THE PARTIAL COPY CARRIES A MARKER (FIX2 rev 2 M-B). A copy is written as
`.<name>.crowclaw-<pid>-<random>.partial` in the destination's own folder
(`partial_path`) and renamed. Only that full name is a partial
(`is_partial`): a suspect's own `movie.mkv.~partial` is evidence, and the
collection-start sweep, the importer and the Recycle Bin reader leave it be.

WORDS, NOT PATHS. `error_words` is how a copy rung words an exception: its
class, Windows' own words (strerror) and the WinError, never the file names
str() of an OSError carries - the evidence path with the user's name and the
examiner's copy path (D152-FIX2 M1). A full disk is said as "disk full (code
112)" whichever rung met it, the words Crow-Claw's tree walk stops on (M2).

This mirrors Sentinel agent 0.1.52/0.1.53's `sentinel_agent/sourceread.py`.
It lives in Crow-Claw so the standard copy rung can use it when Crow-Claw runs
on its own. Every desktop live reader reads its evidence through
`open_source` (or `copy_source` / `sha256_source`, which open with it): one
way to keep the access time, never one per reader.
"""

import collections
import errno
import hashlib
import logging
import os
import re
import secrets
import shutil
import stat
import sys
import threading

__all__ = ["KEEP_ACCESS_TIME", "open_source", "read_source", "read_source_text",
           "sha256_source", "copy_source", "same_file", "os_error_words",
           "error_words", "scrub_paths", "is_disk_full", "sweep_partials",
           "partial_path", "is_partial", "volume_of",
           "add_hold_refused_hook", "remove_hold_refused_hook",
           "add_read_only_hook", "remove_read_only_hook",
           "ERROR_DISK_FULL", "ERROR_WRITE_PROTECT"]

WINDOWS = sys.platform == "win32"

# Both DWORDs of the FILETIME all ones: "do not update the last-access time
# for operations on this handle" (SetFileTime's documentation).
KEEP_ACCESS_TIME = 0xFFFFFFFFFFFFFFFF

GENERIC_READ = 0x80000000
FILE_WRITE_ATTRIBUTES = 0x00000100
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x00000080

BLOCK = 1024 * 1024

# The temporary sibling a copy is written to before it takes the destination's
# name (copy_source): `.<name>.crowclaw-<pid>-<random>.partial` (partial_path).
# Only that full name is a partial (is_partial). Removed when the copy fails.
_PARTIAL_NAME = re.compile(r"^\.(?P<name>.+)\.crowclaw-(?P<pid>\d+)-"
                           r"(?P<random>[0-9A-Za-z_]{6,})\.partial$")
# A name component is at most 255 characters (NTFS and most others).
_NAME_MAX = 255

# Win32's ERROR_WRITE_PROTECT: the held open refused on a write-protected
# (write-blocked, read-only) medium.
ERROR_WRITE_PROTECT = 19
# GetVolumeInformationW's FILE_READ_ONLY_VOLUME.
_FILE_READ_ONLY_VOLUME = 0x00080000

# Win32's ERROR_DISK_FULL. A Python file object reports a full disk as errno
# 28 (ENOSPC) with no winerror, and Crow-Claw's tree walk stops on "code 112"
# in a rung's error, so a copy rung says it in those words.
ERROR_DISK_FULL = 112

_SHADOW_STARTS = ("\\\\?\\GLOBALROOT\\DEVICE\\HARDDISKVOLUMESHADOWCOPY",
                  "\\\\.\\GLOBALROOT\\DEVICE\\HARDDISKVOLUMESHADOWCOPY")

_LOGGER = logging.getLogger("crow_claw.source_read")

# Once per file per process: a file whose time cannot be held is read several
# times a run; a line each time would bury the log. Bounded memory.
_SAID_MAX = 4096
_SAID = collections.OrderedDict()
_SAID_LOCK = threading.Lock()


def _file_key(path):
    try:
        text = os.fsdecode(os.fspath(path))
    except (TypeError, ValueError):                       # pragma: no cover
        return repr(path)
    if text.startswith("\\\\?\\") and not text.upper().startswith(
            "\\\\?\\GLOBALROOT"):
        text = text[4:]
    try:
        return os.path.normcase(os.path.abspath(text))
    except (TypeError, ValueError):                       # pragma: no cover
        return text


def _say_once(path, message, key=None):
    """Log `message` the first time `path` (or `key`) is named in this
    process. Never raises: a log that fails must not cost a source."""
    if key is None:
        key = _file_key(path)
    with _SAID_LOCK:
        if key in _SAID:
            return
        _SAID[key] = True
        while len(_SAID) > _SAID_MAX:
            _SAID.popitem(last=False)
    try:
        _LOGGER.warning(message)
    except Exception:                                     # pragma: no cover
        pass


# Called with (path, why) each time a hold is refused, in every run (L5).
_HOLD_REFUSED_HOOKS = []
_HOOKS_LOCK = threading.Lock()


def add_hold_refused_hook(hook):
    """Call `hook(path, why)` every time a file's access time cannot be held
    (`why` says how it was refused). Added once however often it is given."""
    with _HOOKS_LOCK:
        if hook not in _HOLD_REFUSED_HOOKS:
            _HOLD_REFUSED_HOOKS.append(hook)


def remove_hold_refused_hook(hook):
    with _HOOKS_LOCK:
        if hook in _HOLD_REFUSED_HOOKS:
            _HOLD_REFUSED_HOOKS.remove(hook)


def _hold_refused(path, why):
    """A hold refused: the log line once per file per process, and every hook
    every time. Never raises: a note that fails must not cost a source."""
    name = os.fsdecode(os.fspath(path))
    _say_once(path, "The last-access time of %s could not be held (%s): read "
                    "without the hold" % (name, why))
    with _HOOKS_LOCK:
        hooks = list(_HOLD_REFUSED_HOOKS)
    for hook in hooks:
        try:
            hook(name, why)
        except Exception:                                 # pragma: no cover
            pass


# Called with (volume, path) each time a held open is refused because the
# medium is read-only (L-c): the volume, not the file, is what is noted.
_READ_ONLY_HOOKS = []


def add_read_only_hook(hook):
    """Call `hook(volume, path)` every time a file's access time cannot be
    held because its medium is read-only (WinError 19, or the volume's
    read-only flag). Its access time cannot change there either. Added once
    however often it is given."""
    with _HOOKS_LOCK:
        if hook not in _READ_ONLY_HOOKS:
            _READ_ONLY_HOOKS.append(hook)


def remove_read_only_hook(hook):
    with _HOOKS_LOCK:
        if hook in _READ_ONLY_HOOKS:
            _READ_ONLY_HOOKS.remove(hook)


def volume_of(path):
    """The volume `path` lies on, as the examiner names it: "E:", or
    "\\\\server\\share". The extended prefix (\\\\?\\) is not part of it."""
    text = os.fsdecode(os.fspath(path))
    if text.upper().startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\") or text.startswith("\\\\.\\"):
        text = text[4:]
    try:
        text = os.path.abspath(text)
    except (TypeError, ValueError):                       # pragma: no cover
        pass
    drive = os.path.splitdrive(text)[0]
    return drive.upper() if len(drive) == 2 else (drive or text)


def _read_only_medium(path, why):
    """A hold refused because the medium is read-only: the log once per
    volume per process, every read-only hook every time, and no note for the
    file. Never raises."""
    try:
        volume = volume_of(path)
    except Exception:                                     # pragma: no cover
        volume = "?"
    _say_once(path, "Volume %s is read-only (%s): last-access times on it "
                    "cannot change; read without the hold" % (volume, why),
              key=("read-only volume", volume.upper()))
    with _HOOKS_LOCK:
        hooks = list(_READ_ONLY_HOOKS)
    name = os.fsdecode(os.fspath(path))
    for hook in hooks:
        try:
            hook(volume, name)
        except Exception:                                 # pragma: no cover
            pass


def _volume_read_only(handle):
    """True when the volume the open `handle` lies on says it is read-only
    (FILE_READ_ONLY_VOLUME), asked of that very handle every time
    (GetVolumeInformationByHandleW; D152-FIX3 Low 2): a medium swapped or
    remounted between two reads is answered as it is now. False when it
    cannot be told."""
    if not WINDOWS or handle is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        flags = wintypes.DWORD(0)
        ok = _kernel32().GetVolumeInformationByHandleW(
            handle, None, 0, None, None, ctypes.byref(flags), None, 0)
        return bool(ok) and bool(flags.value & _FILE_READ_ONLY_VOLUME)
    except Exception:
        return False


def _is_shadow_path(name):
    try:
        text = os.fsdecode(os.fspath(name))
    except (TypeError, ValueError):
        return False
    return text.upper().startswith(_SHADOW_STARTS)


def _discard(path):
    """Remove a copy that did not finish. Never raises."""
    try:
        os.remove(path)
    except (OSError, TypeError, ValueError):
        pass


def _fstat(reader):
    try:
        return os.fstat(reader.fileno())
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def _same_file(reader, source_stat, dest):
    """True when `dest` is the file `reader` is open on, by volume and file
    ID (a hard link, another spelling or the extended prefix included)."""
    try:
        target = os.stat(dest)
    except (OSError, TypeError, ValueError):
        return False
    for known in (source_stat, _fstat(reader)):
        if known is not None and known.st_ino and \
                os.path.samestat(known, target):
            return True
    return False


def same_file(source, dest):
    """True when `dest` is `source` itself, by file identity. os.stat reads
    attributes only, which moves no access time."""
    try:
        known = os.stat(source)
    except (OSError, TypeError, ValueError):
        return False
    return _same_file(None, known, dest)


# --------------------------------------------------------------------------
# Win32
# --------------------------------------------------------------------------

_KERNEL32 = None


def _kernel32():
    global _KERNEL32
    if _KERNEL32 is None:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel32.SetFileTime.restype = wintypes.BOOL
        kernel32.SetFileTime.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME)]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.GetVolumeInformationByHandleW.restype = wintypes.BOOL
        kernel32.GetVolumeInformationByHandleW.argtypes = [
            wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
        kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
        kernel32.GetFileInformationByHandle.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p]
        kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
        kernel32.SetFileInformationByHandle.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        _KERNEL32 = kernel32
    return _KERNEL32


def _invalid(handle):
    from ctypes import wintypes
    return handle is None or handle == wintypes.HANDLE(-1).value


def _create(name, access):
    """(handle, None) or (None, the Win32 error code)."""
    import ctypes
    handle = _kernel32().CreateFileW(
        name, access, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if _invalid(handle):
        return None, ctypes.get_last_error()
    return handle, None


def _refused(code, path):
    """The OSError open() would raise for a Win32 error: the winerror decides
    the subclass (32 and 5 PermissionError, 2 and 3 FileNotFoundError)."""
    import ctypes
    return OSError(0, ctypes.FormatError(code).strip(), path, code)


def _wrap(handle, path):
    """A binary file object that owns `handle` (closing it closes it)."""
    import msvcrt
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except Exception:
        _kernel32().CloseHandle(handle)
        raise
    try:
        return os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise


def _open_handle(path):
    """(binary file object, Win32 HANDLE or None).

    Windows: CreateFileW(GENERIC_READ | FILE_WRITE_ATTRIBUTES, share read,
    write and delete, OPEN_EXISTING), the handle SetFileTime can hold. When
    that is refused and a plain GENERIC_READ open is allowed, the plain one
    with no handle (None), and the log says so. When both are refused, the
    plain open's error, raised as open() raises it. A shadow copy's device
    path is opened GENERIC_READ only, with no handle and nothing said.
    Elsewhere: (open(path, "rb"), None)."""
    if not WINDOWS:
        return open(path, "rb"), None
    name = os.fsdecode(os.fspath(path))
    if _is_shadow_path(name):
        handle, code = _create(name, GENERIC_READ)
        if handle is None:
            raise _refused(code, name)
        return _wrap(handle, name), None
    handle, first = _create(name, GENERIC_READ | FILE_WRITE_ATTRIBUTES)
    if handle is not None:
        return _wrap(handle, name), handle
    handle, code = _create(name, GENERIC_READ)
    if handle is None:
        raise _refused(code, name)
    if first == ERROR_WRITE_PROTECT:
        _read_only_medium(name, "the medium is write-protected, WinError %s"
                          % first)
    elif _volume_read_only(handle):
        _read_only_medium(name, "the volume is read-only, WinError %s" % first)
    else:
        _hold_refused(name, "opening it to keep the time was refused, "
                      "WinError %s" % first)
    return _wrap(handle, name), None


def _win32_set_file_time(handle, creation, access, write):
    """kernel32.SetFileTime. Each time None (NULL: left as it is) or a 64-bit
    FILETIME int. True when Windows took it."""
    if not WINDOWS or handle is None:
        return False
    import ctypes
    from ctypes import wintypes

    def filetime(value):
        if value is None:
            return None
        value = int(value)
        return ctypes.byref(wintypes.FILETIME(value & 0xFFFFFFFF,
                                              (value >> 32) & 0xFFFFFFFF))
    return bool(_kernel32().SetFileTime(handle, filetime(creation),
                                        filetime(access), filetime(write)))


# --------------------------------------------------------------------------
# The reads
# --------------------------------------------------------------------------

def open_source(path):
    """A binary, read-only file object over `path` whose reads do not change
    its last-access time. The hold is asked for once, before any byte is
    read; a hold refused is logged and the read goes on. Raises what open()
    would when the file cannot be opened at all."""
    reader, handle = _open_handle(path)
    if handle is not None:
        try:
            held = _win32_set_file_time(handle, None, KEEP_ACCESS_TIME, None)
        except Exception:                                 # pragma: no cover
            held = False
        if not held:
            _hold_refused(path, "SetFileTime refused")
    return reader


def read_source(path, size=-1):
    """The bytes of `path` (the first `size` when given), read through
    open_source."""
    with open_source(path) as reader:
        return reader.read() if size is None or size < 0 else reader.read(size)


def read_source_text(path, encoding="utf-8", errors="replace", size=-1):
    """The text of `path` read through open_source, decoded and with its
    line ends made "\\n", as open(path, "r", ...) gives it. `size` counts
    bytes."""
    text = read_source(path, size).decode(encoding, errors)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def sha256_source(path):
    """(hex SHA-256, size in bytes) of `path`, read through open_source in
    1 MB blocks."""
    digest = hashlib.sha256()
    size = 0
    with open_source(path) as reader:
        for block in iter(lambda: reader.read(BLOCK), b""):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def copy_source(source, dest):
    """Copy `source` to `dest` through open_source; the hex SHA-256 of the
    bytes copied. The copy takes the source's modified and accessed times as
    they were before the read, as shutil.copy2 gave it.

    NO PARTIAL COPY IS LEFT, AND NO EARLIER COPY IS SPOILT. The bytes are
    written to a temporary sibling in `dest`'s own folder, named by the
    marker (`partial_path`: `.<name>.crowclaw-<pid>-<random>.partial`),
    which replaces `dest` only once the whole file is written. A copy that
    fails after it began writing (a byte-range lock met mid-file, a full
    disk) removes its own temporary file, then raises what it met; an
    existing destination (an earlier run's copy) is left exactly as it was,
    and so is every other file in the folder.

    A destination that is the source itself (by file identity) refuses with
    shutil.SameFileError (an OSError) before anything is written.

    A LEFTOVER PARTIAL NEVER WEDGES IT (D152-FIX2 L1). Each copy's marker has
    a new random part, so a partial an earlier, killed run left (read-only or
    not) is never the name this copy writes; the next collection's sweep
    removes it (sweep_partials).

    NO PATH PAST MAX_PATH, NO NAME PAST 255 (L3). The marker is longer than
    `dest`: on Windows a path of 260 or more is written in its extended form
    (\\\\?\\), which long paths disabled (the Windows default) still allows,
    and the name the marker carries is shortened so the marker stays within
    a name component's 255 characters."""
    digest = hashlib.sha256()
    dest = os.fsdecode(os.fspath(dest))
    target = _long_form(dest)
    with open_source(source) as reader:
        try:
            before = os.stat(source)
        except OSError:
            before = None
        if _same_file(reader, before, target):
            raise shutil.SameFileError(
                "%r and %r are the same file: a copy onto its own source is "
                "refused" % (os.fsdecode(os.fspath(source)), dest))
        partial, writer = _open_partial(dest)
        try:
            with writer:
                for block in iter(lambda: reader.read(BLOCK), b""):
                    digest.update(block)
                    writer.write(block)
            os.replace(partial, target)
        except BaseException:
            _discard(partial)
            raise
    if before is not None:
        try:
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        except OSError:                                   # pragma: no cover
            pass
    return digest.hexdigest()


# MAX_PATH: a path this long or longer needs the extended form when long
# paths are disabled.
_MAX_PATH = 260


def _long_form(path):
    """`path` in its extended form (\\\\?\\) once it is MAX_PATH characters or
    more, on Windows; otherwise as it is. A path already extended, or a
    device path, is left alone."""
    if not WINDOWS or path.startswith("\\\\?\\") or path.startswith("\\\\.\\"):
        return path
    full = os.path.abspath(path)
    if len(full) < _MAX_PATH:
        return path
    if full.startswith("\\\\"):
        return "\\\\?\\UNC\\" + full[2:]
    return "\\\\?\\" + full


def partial_path(dest):
    """The temporary sibling a copy of `dest` is written to:
    `.<name>.crowclaw-<pid>-<random>.partial` in `dest`'s own folder (so
    os.replace stays on one volume), with a new random part on each call.
    The name it carries is shortened when the marker would pass a name
    component's 255 characters; the copy itself keeps its full name."""
    dest = os.fsdecode(os.fspath(dest))
    folder, name = os.path.split(dest)
    tail = ".crowclaw-%d-%s.partial" % (os.getpid(), secrets.token_hex(4))
    room = _NAME_MAX - 1 - len(tail)
    if len(name) > room:
        name = name[:max(room, 1)]
    return os.path.join(folder, "." + name + tail)


def is_partial(path):
    """True only when the basename of `path` is the full marker
    (`.<name>.crowclaw-<pid>-<random>.partial`). `movie.mkv.~partial`,
    `setup.exe.partial` or any other name is not a partial: it may be
    evidence."""
    try:
        name = os.path.basename(os.fsdecode(os.fspath(path)))
    except (TypeError, ValueError):
        return False
    return _PARTIAL_NAME.match(name) is not None


def _open_partial(dest):
    """(partial path in its long form where needed, file object open to
    write it). Opened exclusively: a name that exists (it never should; the
    random part is new each time) is not written over, another is drawn."""
    for _ in range(4):
        partial = _long_form(partial_path(dest))
        try:
            return partial, open(partial, "xb")
        except FileExistsError:
            continue
    partial = _long_form(partial_path(dest))
    return partial, open(partial, "xb")


def sweep_partials(folder):
    """Remove every partial copy (`is_partial`: the full marker only) under
    `folder` (recursively): copies a run that was killed between the write
    and the rename left behind (D152-FIX2 L2). Only `folder` and below -
    never a folder beside it - and a linked folder (a junction) is not
    entered. A file with more than one link is never touched: its other name
    may lie outside the output (FIX2 rev 2 M-B). On Windows each marker is
    checked and deleted through one handle, with no chmod (D152-FIX3 Info
    1). Returns the number removed; never raises."""
    removed = 0
    fallback = []
    try:
        for cur, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs
                       if not _is_linked_dir(os.path.join(cur, d))]
            for name in files:
                if is_partial(name) and \
                        _remove_partial(os.path.join(cur, name), fallback):
                    removed += 1
    except Exception:                                     # pragma: no cover
        _LOGGER.warning("Stale partial copies under the output folder were "
                        "not all removed", exc_info=True)
    if fallback:
        _LOGGER.warning("This Windows build has no FileDispositionInfoEx "
                        "(Win32 error %s): %d stale partial cop%s removed by "
                        "path, after a look by path and a chmod",
                        fallback[0], len(fallback),
                        "y was" if len(fallback) == 1 else "ies were")
    return removed


# CreateFileW and SetFileInformationByHandle for the sweep's delete.
_DELETE = 0x00010000
_FILE_READ_ATTRIBUTES = 0x00000080
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
_FILE_DISPOSITION_INFO_EX = 21
_FILE_DISPOSITION_FLAG_DELETE = 0x00000001
_FILE_DISPOSITION_FLAG_POSIX_SEMANTICS = 0x00000002
_FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE = 0x00000010
# What a build, or a file system, without FileDispositionInfoEx answers:
# ERROR_INVALID_PARAMETER (87), ERROR_INVALID_FUNCTION (1) and
# ERROR_NOT_SUPPORTED (50).
_NO_DISPOSITION_EX = (87, 1, 50)


def _remove_partial(path, fallback=None):
    """Remove a stale partial, read-only or not. A link (symbolic, or a hard
    link: more than one) is left exactly as it is. True when it was removed.

    Windows: the marker is opened once, DELETE | FILE_FLAG_OPEN_REPARSE_POINT;
    its link count is read on that handle (GetFileInformationByHandle) and it
    is deleted through the same handle (FileDispositionInfoEx: DELETE |
    POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE). Nothing looks at it by path
    in between and there is no chmod, so a link made after the check cannot
    lose its name or its read-only attribute. A build without
    FileDispositionInfoEx removes it the old way, and its error code is put in
    `fallback` for the sweep's log line."""
    if not WINDOWS:
        return _remove_partial_by_path(path)
    import ctypes
    from ctypes import wintypes

    class _ByHandleInfo(ctypes.Structure):
        _fields_ = [("dwFileAttributes", wintypes.DWORD),
                    ("ftCreationTime", wintypes.FILETIME),
                    ("ftLastAccessTime", wintypes.FILETIME),
                    ("ftLastWriteTime", wintypes.FILETIME),
                    ("dwVolumeSerialNumber", wintypes.DWORD),
                    ("nFileSizeHigh", wintypes.DWORD),
                    ("nFileSizeLow", wintypes.DWORD),
                    ("nNumberOfLinks", wintypes.DWORD),
                    ("nFileIndexHigh", wintypes.DWORD),
                    ("nFileIndexLow", wintypes.DWORD)]

    kernel32 = _kernel32()
    name = _long_form(os.fsdecode(os.fspath(path)))
    handle = kernel32.CreateFileW(
        name, _DELETE | _FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, None,
        OPEN_EXISTING, _FILE_FLAG_OPEN_REPARSE_POINT, None)
    if _invalid(handle):
        return False
    code = None
    try:
        info = _ByHandleInfo()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            return False
        if info.dwFileAttributes & (_FILE_ATTRIBUTE_DIRECTORY |
                                    _FILE_ATTRIBUTE_REPARSE_POINT) or \
                info.nNumberOfLinks != 1:
            return False
        flags = wintypes.DWORD(_FILE_DISPOSITION_FLAG_DELETE |
                               _FILE_DISPOSITION_FLAG_POSIX_SEMANTICS |
                               _FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE)
        if kernel32.SetFileInformationByHandle(
                handle, _FILE_DISPOSITION_INFO_EX, ctypes.byref(flags),
                ctypes.sizeof(flags)):
            return True
        code = ctypes.get_last_error()
        if code not in _NO_DISPOSITION_EX:
            return False
    finally:
        kernel32.CloseHandle(handle)
    if fallback is not None:
        fallback.append(code)
    return _remove_partial_by_path(path)


def _remove_partial_by_path(path):
    """The old way (FIX2 rev 2): looked at by path, then chmod-ed and
    removed by path. Only where FileDispositionInfoEx is missing, and off
    Windows (where removing a read-only file needs no chmod)."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return False
    if WINDOWS and not info.st_mode & stat.S_IWRITE:
        try:
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            return False
    try:
        os.remove(path)
    except OSError:
        return False
    return True


def _is_linked_dir(path):
    try:
        if os.path.islink(path):
            return True
        isjunction = getattr(os.path, "isjunction", None)
        return bool(isjunction and isjunction(path))
    except OSError:
        return True


# --------------------------------------------------------------------------
# A copy rung's words (D152-FIX2 M1, M2)
# --------------------------------------------------------------------------

# THE RULE (FIX2 rev 2 L-a). A path STARTS at a device path (\\?\, \\.\), a
# UNC share (\\server\), a drive (C:\ or C:/), an NT device path (\Device\)
# or a profile folder (Users\, \Users\) at the start of a word. It runs to the
# END OF ITS CLAUSE: ": ", " (", a line end or the end of the text - or, when
# a quote opens it, to the same quote again. The whole of it, quotes and all,
# becomes "<path>". Windows names carry spaces, apostrophes, a "(x86)" part
# followed by a separator and a stream colon with no space after it, so none
# of those ends a path.
_PATH_START = re.compile(
    r"(?P<quote>['\"])?"
    r"(?:\\\\[?.]\\"                                      # \\?\  \\.\
    r"|\\\\[^\\\s'\"]+\\"                                 # \\server\
    r"|(?<![A-Za-z0-9])[A-Za-z]:[\\/]"                    # C:\  C:/
    r"|(?i:(?<![\w\\/])\\device\\)"                       # \Device\
    r"|(?i:(?<![\w\\/.])[\\/]?(?:users|documents and settings)[\\/]))")
# Where a bare path's clause ends. A " (" ends it only when no separator
# follows before the next ": " or line end: "(x86)\", "(Contractor) Smith\"
# are inside the path, "(WinError 5)" ends it (D152-FIX3 Low 1). Found in one
# forward pass (_clause_end), never by a look-ahead from every " (": that was
# quadratic on a long path with many " (" (D152-FIX4).
_HARD_END = re.compile(r": |[\r\n]")
_OPEN_BRACKET = re.compile(r"[ \t]\(")


def _clause_end(text, pos):
    """Where the clause of a bare path whose start ends at `pos` ends: the
    next ": " or line end (E), or, before E, the first " (" after the last
    separator (backslash or slash) before E - that is, the first " (" with no
    separator after it in its clause. Linear in the length of the clause."""
    hard = _HARD_END.search(text, pos)
    end = hard.start() if hard is not None else len(text)
    last_sep = max(text.rfind("\\", pos, end), text.rfind("/", pos, end))
    bracket = _OPEN_BRACKET.search(text, max(pos, last_sep + 1), end)
    return bracket.start() if bracket is not None else end


def scrub_paths(text):
    """`text` with every file path in it replaced by "<path>", by the rule
    above: drive, UNC, device and profile paths, quoted or bare, each taken
    to the end of its clause. The words around them stay; WinError text,
    "volume C:", times, URLs and registry keys are not paths."""
    if not text:
        return text
    out = []
    pos = 0
    while True:
        m = _PATH_START.search(text, pos)
        if m is None:
            out.append(text[pos:])
            break
        quote = m.group("quote")
        end = -1
        if quote:
            close = re.compile(re.escape(quote) +
                               r"(?=$|[\s:;,.)\]])", re.M).search(
                text, m.end())
            if close is not None and "\n" not in text[m.end():close.start()]:
                end = close.end()
        start = m.start()
        if end < 0:
            if quote:
                start += 1          # an unclosed quote is not the path's
            end = _clause_end(text, m.end())
        out.append(text[pos:start])
        out.append("<path>")
        pos = end
    return "".join(out)


def is_disk_full(exc):
    """True for a full disk: WinError 112, or errno 28 (ENOSPC) as a Python
    file object raises it, with no winerror."""
    if not isinstance(exc, OSError):
        return False
    return getattr(exc, "winerror", None) == ERROR_DISK_FULL or \
        getattr(exc, "errno", None) == errno.ENOSPC


def error_words(exc):
    """What a copy rung (and every error Crow-Claw stores) says of an
    exception: its class name, Windows' own words (strerror) and the WinError
    where it has one - "PermissionError: The process cannot access the file
    because it is being used by another process (WinError 32)" - and never a
    path. str() of an OSError holds its file names (the evidence path with the
    user's name, the examiner's copy path); any other text is kept with its
    paths taken out (scrub_paths). A full disk ends "- disk full (code
    112)", the words Crow-Claw's tree walk stops on, whichever rung met it.
    As Crow-Eye Sentinel's agent words it."""
    name = type(exc).__name__
    if isinstance(exc, OSError):
        words = exc.strerror if isinstance(exc.strerror, str) else None
        if not words:
            words = " ".join(str(a) for a in exc.args
                             if not isinstance(a, int))
        words = (scrub_paths(words) or "").strip()
        text = "%s: %s" % (name, words) if words else name
        winerror = getattr(exc, "winerror", None)
        if winerror:
            text += " (WinError %s)" % winerror
        elif isinstance(exc.errno, int) and exc.errno:
            text += " (errno %s)" % exc.errno
        if is_disk_full(exc):
            text += " - disk full (code %d)" % ERROR_DISK_FULL
        return text
    words = (scrub_paths(str(exc)) or "").strip()
    return "%s: %s" % (name, words) if words else name


def os_error_words(exc):
    """A copy rung's words for an OSError: error_words."""
    return error_words(exc)

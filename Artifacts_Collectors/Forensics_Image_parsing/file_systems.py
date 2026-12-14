"""
File systems of an image partition or a shadow copy, read without AGPL code.

    NTFS   pyfsntfs (libfsntfs)   named streams (also on folders), compressed and sparse
                                  files, hard links, symbolic links and junctions
    FAT    pyfsfat  (libfsfat)    FAT12/16/32 (and exFAT); see FAT times below
    ext    pyfsext  (libfsext)    ext2/3/4

All three are LGPL-3.0 Python bindings that read the partition through a Python file object
(disk_streams), so the same reader serves an image partition, a shadow copy rebuilt by
vss_reader, and the agent's hidden shadow copies.

The surface is the one Crow-Eye's callers already use (it was dissect.target's): a file
system has ``get(path)`` -> entry, ``exists(path)`` and ``__type__``; an entry has ``name``,
``path``, ``is_dir()``, ``is_file()``, ``is_symlink()``, ``stat()``, ``lstat()``,
``readlink()``, ``scandir()``, ``get(name)``, ``walk()`` and ``open(stream_name=None)`` (a
named stream when a name is given). Paths are from the volume root with ``/``; NTFS and FAT
look names up case-insensitively, as Windows does, ext case-sensitively.

stat() carries the four times as float seconds and as exact integer nanoseconds (``st_*_ns``):
on NTFS ``st_ctime`` is the creation time (Windows' convention, as dissect gave it) and
``st_birthtime`` the same; ``st_mtime`` / ``st_atime`` are $STANDARD_INFORMATION's. On ext
``st_ctime`` is the inode change time and ``st_birthtime`` the creation time.

FAT times: libfsfat 20260826 reads every FAT date one month late (it adds the length of the
entry's own month). The times are therefore decoded here from the 32-byte directory entry
libfsfat points at (its identifier is the entry's byte offset in the volume): local time as
written, reported as if UTC, as Crow-Eye always has.
"""

import datetime
import io
import logging
import posixpath
import stat as _stat
import struct
import threading
from typing import Iterator, List, Optional

try:
    from .disk_streams import ImageStream, ImageReadError, short_error, slice_of, take_last_error
except ImportError:  # loaded by bare name
    from disk_streams import ImageStream, ImageReadError, short_error, slice_of, take_last_error


def _why(exc) -> str:
    """What failed: the image's own words when a stream under the reader raised (a corrupt
    chunk, a missing piece, a truncated image), else the reader's."""
    img = take_last_error()
    return str(img) if img is not None else short_error(exc)

logger = logging.getLogger("image_parsing.file_systems")

FILETIME_EPOCH = 116444736000000000          # 1601-01-01 to 1970-01-01, in 100 ns
_MAX_LINK_DEPTH = 16


class FilesystemError(IOError):
    """A partition that holds no file system Crow-Eye can read. The message names the image."""


class StatResult:
    """os.stat_result's fields, with exact nanosecond times where the reader has them."""

    def __init__(self, mode=0, ino=0, size=0, nlink=1, times=None):
        self.st_mode = mode
        self.st_ino = ino
        self.st_dev = 0
        self.st_nlink = nlink
        self.st_uid = 0
        self.st_gid = 0
        self.st_size = size
        times = times or {}
        for field in ("st_atime", "st_mtime", "st_ctime", "st_birthtime"):
            ns = times.get(field)
            setattr(self, field + "_ns", ns)
            setattr(self, field, None if ns is None else ns / 1e9)

    def __repr__(self):
        return "<StatResult ino=%s size=%s mode=%o>" % (self.st_ino, self.st_size, self.st_mode)


def _norm_parts(path) -> List[str]:
    path = str(path or "").replace("\\", "/")
    parts = []
    for p in path.split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            if parts:
                parts.pop()
            continue
        parts.append(p)
    return parts


def _join(parent: str, name: str) -> str:
    return (parent.rstrip("/") + "/" + name) if parent not in ("", "/") else "/" + name


class LibyalFile(io.RawIOBase):
    """One stream of a file (a libyal file entry or data stream) as a read-only file object.
    A read that comes back short of the stream's size raises, naming the image."""

    def __init__(self, obj, size: int, label: str):
        super().__init__()
        self._obj = obj
        self.size = int(size or 0)
        self.name = label
        self._pos = 0
        self._lock = threading.Lock()

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            pos = offset
        elif whence == io.SEEK_CUR:
            pos = self._pos + offset
        else:
            pos = self.size + offset
        self._pos = max(0, pos)
        return self._pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self._pos
        n = max(0, min(n, self.size - self._pos))
        if n == 0:
            return b""
        try:
            take_last_error()
            with self._lock:
                data = self._obj.read_buffer_at_offset(n, self._pos)
        except ImageReadError:
            raise
        except Exception as exc:
            raise IOError("%s: %d bytes at offset %d cannot be read: %s"
                          % (self.name, n, self._pos, _why(exc))) from None
        if data is None or len(data) != n:
            raise IOError("%s: %d bytes at offset %d came back as %d"
                          % (self.name, n, self._pos, len(data or b"")))
        self._pos += len(data)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def readall(self):
        return self.read(-1)


# ------------------------------------------------------------------------------------------
# The common surface
# ------------------------------------------------------------------------------------------

class Entry:
    """One file or folder of a file system, found by its path."""

    def __init__(self, fs, path: str, name: str):
        self.fs = fs
        self.path = path or "/"
        self.name = name

    def __repr__(self):
        return "<%s %s>" % (type(self).__name__, self.path)

    # what each reader provides
    def _own_is_dir(self) -> bool:
        raise NotImplementedError

    def is_symlink(self) -> bool:
        return False

    def readlink(self) -> str:
        raise OSError("%s is not a link" % self.path)

    def lstat(self) -> StatResult:
        raise NotImplementedError

    def _children(self) -> Iterator["Entry"]:
        raise NotImplementedError

    def _open_default(self):
        raise NotImplementedError

    def _open_named(self, name):
        raise FileNotFoundError("%s:%s: this file system has no named streams" % (self.path, name))

    # derived
    def _target(self, depth=0) -> "Entry":
        """The entry a link points at, inside this volume (a relative target, or an absolute one
        that names no drive). A target such as C:\\ProgramData cannot be placed in an image."""
        if depth > _MAX_LINK_DEPTH:
            raise OSError("%s: too many levels of links" % self.path)
        target = self.readlink().replace("\\", "/")
        for prefix in ("//?/", "/??/", "//./"):
            if target.startswith(prefix):
                raise FileNotFoundError("%s points outside the volume: %s" % (self.path, target))
        if len(target) >= 2 and target[1] == ":":
            raise FileNotFoundError("%s points to another drive: %s" % (self.path, target))
        base = target if target.startswith("/") else posixpath.join(posixpath.dirname(self.path), target)
        entry = self.fs.get(base)
        if entry.is_symlink():
            return entry._target(depth + 1)
        return entry

    def is_dir(self, follow_symlinks=True) -> bool:
        if follow_symlinks and self.is_symlink():
            try:
                return self._target().is_dir(follow_symlinks=False)
            except Exception:
                return self._own_is_dir()
        return self._own_is_dir()

    def is_file(self, follow_symlinks=True) -> bool:
        if follow_symlinks and self.is_symlink():
            try:
                return self._target().is_file(follow_symlinks=False)
            except Exception:
                return False
        return not self._own_is_dir() and not self.is_symlink()

    def stat(self, follow_symlinks=True) -> StatResult:
        if follow_symlinks and self.is_symlink():
            return self._target().lstat()
        return self.lstat()

    def scandir(self) -> Iterator["Entry"]:
        if not self._own_is_dir():
            raise NotADirectoryError("%s is not a folder" % self.path)
        return self._children()

    def iterdir(self) -> Iterator[str]:
        for child in self.scandir():
            yield child.name

    def listdir(self) -> List[str]:
        return list(self.iterdir())

    def get(self, path) -> "Entry":
        return self.fs.get(_join(self.path, str(path).replace("\\", "/").lstrip("/")))

    def open(self, name=None):
        """The file's data, or the named stream ``name`` (NTFS: also on a folder)."""
        if name:
            return self._open_named(name)
        if self.is_symlink():
            return self._target().open()
        if self._own_is_dir():
            raise IsADirectoryError("%s is a folder" % self.path)
        return self._open_default()

    def walk(self):
        """(folder path, [folder names], [file names]) from this folder down, top first. Links
        are listed as files and never followed; a folder is visited once."""
        seen = set()
        stack = [self]
        while stack:
            folder = stack.pop(0)
            try:
                key = folder.lstat().st_ino
            except Exception:
                key = folder.path
            if key in seen:
                continue
            seen.add(key)
            dirs, files = [], []
            try:
                children = list(folder.scandir())
            except Exception as exc:
                logger.warning("%s: folder %s cannot be listed: %s", self.fs.label, folder.path, exc)
                children = []
            for child in children:
                if child._own_is_dir() and not child.is_symlink():
                    dirs.append(child)
                else:
                    files.append(child)
            yield folder.path, [d.name for d in dirs], [f.name for f in files]
            stack.extend(dirs)


class Filesystem:
    __type__ = "unknown"

    def __init__(self, stream, label: str):
        self.stream = stream
        self.label = label

    def _lookup(self, parts: List[str]) -> Entry:
        raise NotImplementedError

    def get(self, path) -> Entry:
        parts = _norm_parts(path)
        try:
            take_last_error()
            entry = self._lookup(parts)
        except FileNotFoundError:
            raise
        except ImageReadError:
            raise
        except Exception as exc:
            raise FileNotFoundError("%s: %s cannot be looked up: %s"
                                    % (self.label, "/" + "/".join(parts), _why(exc))) from None
        if entry is None:
            raise FileNotFoundError("%s: no such file: %s" % (self.label, "/" + "/".join(parts)))
        return entry

    def exists(self, path) -> bool:
        try:
            self.get(path)
            return True
        except Exception:
            return False

    def close(self):
        # Nothing is closed by hand: the libyal objects are released with their last
        # reference, and a file entry a caller still holds keeps its volume (and the stream
        # under it) alive, so nothing is ever used after it is freed. The image itself is
        # closed by whoever opened it (the access strategy).
        pass


def _children_of(fs, parent_entry, count_fn, get_fn, make):
    """Each sub entry by index: one damaged entry is skipped with a warning, not the folder."""
    try:
        count = count_fn()
    except Exception as exc:
        raise OSError("%s: folder %s cannot be listed: %s"
                      % (fs.label, parent_entry.path, short_error(exc))) from None
    for i in range(count):
        try:
            sub = get_fn(i)
            name = sub.name
        except Exception as exc:
            logger.warning("%s: entry %d of folder %s cannot be read: %s",
                           fs.label, i, parent_entry.path, short_error(exc))
            continue
        if name in (None, "", ".", ".."):
            continue
        yield make(sub, _join(parent_entry.path, name), name)


# ------------------------------------------------------------------------------------------
# NTFS (pyfsntfs)
# ------------------------------------------------------------------------------------------

def _filetime_ns(get) -> Optional[int]:
    try:
        ft = get()
    except Exception:
        return None
    if ft is None:
        return None
    # A zero FILETIME is what the record holds (mkntfs writes it on its metafiles): it is
    # 1601-01-01, reported as such, not dropped.
    return (int(ft) - FILETIME_EPOCH) * 100


class NtfsEntry(Entry):

    def __init__(self, fs, fe, path, name):
        super().__init__(fs, path, name)
        self._fe = fe
        self._link = False          # not read yet

    def _own_is_dir(self):
        try:
            return bool(self._fe.has_directory_entries_index())
        except Exception:
            try:
                return bool(self._fe.file_attribute_flags & 0x10)
            except Exception:
                return False

    def _link_target(self):
        if self._link is False:
            try:
                self._link = self._fe.get_symbolic_link_target()
            except Exception:
                self._link = None
        return self._link

    def is_symlink(self):
        return self._link_target() is not None

    def readlink(self):
        target = self._link_target()
        if target is None:
            raise OSError("%s is not a link" % self.path)
        return target

    def lstat(self):
        fe = self._fe
        try:
            ino = int(fe.file_reference) & 0xFFFFFFFFFFFF
        except Exception:
            ino = 0
        is_dir, is_link = self._own_is_dir(), self.is_symlink()
        try:
            size = 0 if is_dir else int(fe.size or 0)
        except Exception:
            size = 0
        born = _filetime_ns(fe.get_creation_time_as_integer)
        times = {"st_birthtime": born, "st_ctime": born,
                 "st_mtime": _filetime_ns(fe.get_modification_time_as_integer),
                 "st_atime": _filetime_ns(fe.get_access_time_as_integer)}
        mode = (_stat.S_IFLNK if is_link else _stat.S_IFDIR if is_dir else _stat.S_IFREG) | 0o777
        st = StatResult(mode, ino, size, 1, times)
        # $STANDARD_INFORMATION's entry (MFT record) modification time: no stat field is it
        st.st_mft_mtime_ns = _filetime_ns(fe.get_entry_modification_time_as_integer)
        try:
            st.st_file_attributes = int(fe.file_attribute_flags)
        except Exception:
            pass
        return st

    def _children(self):
        fe = self._fe
        return _children_of(self.fs, self, fe.get_number_of_sub_file_entries, fe.get_sub_file_entry,
                            lambda sub, path, name: NtfsEntry(self.fs, sub, path, name))

    def _open_default(self):
        fe = self._fe
        try:
            has_data = fe.has_default_data_stream()
        except Exception:
            has_data = True
        if not has_data:
            raise FileNotFoundError("%s: %s has no unnamed data stream" % (self.fs.label, self.path))
        return LibyalFile(fe, fe.size, "%s: %s" % (self.fs.label, self.path))

    def _open_named(self, name):
        try:
            ds = self._fe.get_alternate_data_stream_by_name(name)
        except Exception as exc:
            raise FileNotFoundError("%s: stream %s:%s cannot be opened: %s"
                                    % (self.fs.label, self.path, name, short_error(exc))) from None
        if ds is None:
            raise FileNotFoundError("%s: %s has no stream named %s" % (self.fs.label, self.path, name))
        return LibyalFile(ds, ds.size, "%s: %s:%s" % (self.fs.label, self.path, name))

    def streams(self) -> List[str]:
        try:
            return [ds.name for ds in self._fe.alternate_data_streams]
        except Exception:
            return []


class NtfsFilesystem(Filesystem):
    __type__ = "ntfs"

    def __init__(self, stream, label):
        super().__init__(stream, label)
        import pyfsntfs
        vol = pyfsntfs.volume()
        vol.open_file_object(stream)
        self._vol = vol
        try:
            self.volume_name = vol.get_name()
        except Exception:
            self.volume_name = None
        try:
            self.serial_number = vol.get_serial_number()
        except Exception:
            self.serial_number = None

    def _lookup(self, parts):
        if not parts:
            return NtfsEntry(self, self._vol.get_root_directory(), "/", "")
        fe = self._vol.get_file_entry_by_path("\\" + "\\".join(parts))
        if fe is None:
            return None
        name = fe.name
        if not name or name.lower() != parts[-1].lower():
            name = parts[-1]        # looked up by a hard link's other name or a short name
        return NtfsEntry(self, fe, "/" + "/".join(parts[:-1] + [name]), name)


# ------------------------------------------------------------------------------------------
# FAT (pyfsfat; times decoded here)
# ------------------------------------------------------------------------------------------

def _fat_ns(date: int, time_: int = 0, centis: int = 0) -> Optional[int]:
    """A FAT date/time (local time as written) as nanoseconds, reported as if UTC."""
    if not date:
        return None
    try:
        dt = datetime.datetime(1980 + (date >> 9), (date >> 5) & 0x0F, date & 0x1F,
                               time_ >> 11, (time_ >> 5) & 0x3F, (time_ & 0x1F) * 2,
                               tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    secs = int((dt - datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)).total_seconds())
    return secs * 1000000000 + int(centis) * 10000000


def _dt_ns(value) -> Optional[int]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    delta = value - datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1000000000 + delta.microseconds * 1000


class FatEntry(Entry):

    def __init__(self, fs, fe, path, name, root=False):
        super().__init__(fs, path, name)
        self._fe = fe
        self._root = root

    def _flags(self):
        try:
            return int(self._fe.file_attribute_flags)
        except Exception:
            return 0

    def _own_is_dir(self):
        return self._root or bool(self._flags() & 0x10)

    def _raw_entry(self) -> Optional[bytes]:
        """The 32-byte 8.3 directory entry libfsfat points at (its identifier is the entry's
        byte offset in the volume), when it is one: None otherwise (the root, exFAT)."""
        if self._root or self.fs.exfat:
            return None
        try:
            raw = self.fs.stream.read_at(int(self._fe.identifier), 32)
        except Exception:
            return None
        if raw and len(raw) == 32 and raw[0] not in (0x00, 0xE5) and raw[11] != 0x0F \
                and (raw[11] & 0x3F) == (self._flags() & 0x3F):
            return raw
        return None

    def short_name(self) -> Optional[str]:
        """The 8.3 name, upper-case (BASE.EXT), or None."""
        raw = self._raw_entry()
        if raw is None:
            return None
        base = bytearray(raw[0:8])
        if base[0] == 0x05:
            base[0] = 0xE5               # a first byte E5 is stored as 05
        stem = bytes(base).decode("cp437", "replace").rstrip()
        ext = raw[8:11].decode("cp437", "replace").rstrip()
        return (stem + ("." + ext if ext else "")).upper()

    def _times(self):
        """(mtime, ctime, atime) ns from the 8.3 directory entry itself."""
        if self._root:
            return None, None, None
        fe = self._fe
        raw = self._raw_entry()
        if raw is not None:
            ctime, cdate, adate, mtime, mdate = struct.unpack_from("<HHHxxHH", raw, 14)
            centis = raw[13] if raw[13] < 200 else 0      # creation's 10 ms units
            return _fat_ns(mdate, mtime), _fat_ns(cdate, ctime, centis), _fat_ns(adate)
        if not self.fs.exfat:
            logger.debug("%s: %s: FAT entry not where libfsfat says; its own times are used",
                         self.fs.label, self.path)
        out = []
        for get in (fe.get_modification_time, fe.get_creation_time, fe.get_access_time):
            try:
                out.append(_dt_ns(get()))
            except Exception:
                out.append(None)
        return tuple(out)

    def lstat(self):
        is_dir = self._own_is_dir()
        try:
            size = 0 if is_dir else int(self._fe.size or 0)
        except Exception:
            size = 0
        try:
            ino = 0 if self._root else int(self._fe.identifier)
        except Exception:
            ino = 0
        mtime, ctime, atime = self._times()
        times = {"st_mtime": mtime, "st_ctime": ctime, "st_birthtime": ctime, "st_atime": atime}
        return StatResult((_stat.S_IFDIR if is_dir else _stat.S_IFREG) | 0o777, ino, size, 1, times)

    def _children(self):
        fe = self._fe
        return _children_of(self.fs, self, fe.get_number_of_sub_file_entries, fe.get_sub_file_entry,
                            lambda sub, path, name: FatEntry(self.fs, sub, path, name))

    def _open_default(self):
        return LibyalFile(self._fe, self._fe.size, "%s: %s" % (self.fs.label, self.path))


class FatFilesystem(Filesystem):
    __type__ = "fat"

    def __init__(self, stream, label, exfat=False):
        super().__init__(stream, label)
        import pyfsfat
        vol = pyfsfat.volume()
        vol.open_file_object(stream)
        self._vol = vol
        self.exfat = exfat
        if exfat:
            self.__type__ = "exfat"
        try:
            self.volume_name = vol.get_label()
        except Exception:
            self.volume_name = None

    def _lookup(self, parts):
        if not parts:
            return FatEntry(self, self._vol.get_root_directory(), "/", "", root=True)
        fe = self._vol.get_file_entry_by_path("\\" + "\\".join(parts))
        if fe is not None:
            name = fe.name or parts[-1]
            return FatEntry(self, fe, "/" + "/".join(parts[:-1] + [name]), name)
        # libfsfat looks names up by their long name only. Windows (and dissect.fat) also find
        # a file by its 8.3 short name (LONGFI~1.TXT), case-blind: component by component, a
        # name that is not a long name is matched against each entry's short name, read from
        # the 8.3 directory entry itself.
        entry = FatEntry(self, self._vol.get_root_directory(), "/", "", root=True)
        for part in parts:
            if not entry._own_is_dir():
                return None
            child = None
            probe = self._vol.get_file_entry_by_path(
                "\\" + "\\".join(_norm_parts(entry.path) + [part]))
            if probe is not None:
                child = FatEntry(self, probe, _join(entry.path, probe.name or part), probe.name or part)
            else:
                want = part.upper()
                for sub in entry._children():
                    if sub.short_name() == want:
                        child = sub
                        break
            if child is None:
                return None
            entry = child
        return entry


# ------------------------------------------------------------------------------------------
# ext2/3/4 (pyfsext)
# ------------------------------------------------------------------------------------------

def _int_ns(get) -> Optional[int]:
    try:
        v = get()
    except Exception:
        return None
    return int(v) if v else None


class ExtEntry(Entry):

    def __init__(self, fs, fe, path, name):
        super().__init__(fs, path, name)
        self._fe = fe

    def _mode(self):
        try:
            return int(self._fe.file_mode)
        except Exception:
            return 0

    def _own_is_dir(self):
        return _stat.S_ISDIR(self._mode())

    def is_symlink(self):
        return _stat.S_ISLNK(self._mode())

    def readlink(self):
        if not self.is_symlink():
            raise OSError("%s is not a link" % self.path)
        return self._fe.get_symbolic_link_target() or ""

    def lstat(self):
        fe = self._fe
        mode = self._mode()
        try:
            size = int(fe.size or 0)
        except Exception:
            size = 0
        try:
            ino = int(fe.inode_number)
        except Exception:
            ino = 0
        try:
            nlink = int(fe.number_of_links)
        except Exception:
            nlink = 1
        times = {"st_birthtime": _int_ns(fe.get_creation_time_as_integer),
                 "st_mtime": _int_ns(fe.get_modification_time_as_integer),
                 "st_ctime": _int_ns(fe.get_inode_change_time_as_integer),
                 "st_atime": _int_ns(fe.get_access_time_as_integer)}
        return StatResult(mode or (_stat.S_IFREG | 0o644), ino, size, nlink, times)

    def _children(self):
        fe = self._fe
        return _children_of(self.fs, self, fe.get_number_of_sub_file_entries, fe.get_sub_file_entry,
                            lambda sub, path, name: ExtEntry(self.fs, sub, path, name))

    def _open_default(self):
        if not _stat.S_ISREG(self._mode()):
            raise IOError("%s: %s is not a regular file" % (self.fs.label, self.path))
        return LibyalFile(self._fe, self._fe.size, "%s: %s" % (self.fs.label, self.path))


class ExtFilesystem(Filesystem):
    __type__ = "ext"

    def __init__(self, stream, label):
        super().__init__(stream, label)
        import pyfsext
        vol = pyfsext.volume()
        vol.open_file_object(stream)
        self._vol = vol
        try:
            self.volume_name = vol.get_label()
        except Exception:
            self.volume_name = None

    def _lookup(self, parts):
        if not parts:
            return ExtEntry(self, self._vol.get_root_directory(), "/", "")
        # By path (case-sensitive): pyfsext 20260821's file_entry.get_sub_file_entry_by_name
        # fails on every name ("invalid inode"), the volume's path lookup does not.
        fe = self._vol.get_file_entry_by_path("/" + "/".join(parts))
        if fe is None:
            return None
        return ExtEntry(self, fe, "/" + "/".join(parts), parts[-1])


# ------------------------------------------------------------------------------------------
# Opening
# ------------------------------------------------------------------------------------------

def sniff(stream) -> Optional[str]:
    """'ntfs', 'fat', 'exfat', 'ext' or None, from the volume's first sectors."""
    head = stream.read_at(0, 2048) if hasattr(stream, "read_at") else b""
    if len(head) < 512:
        return None
    if head[3:11] == b"NTFS    ":
        return "ntfs"
    if head[3:11] == b"EXFAT   ":
        return "exfat"
    if head[82:90] == b"FAT32   " or head[54:62] in (b"FAT16   ", b"FAT12   ", b"FAT     "):
        return "fat"
    if len(head) >= 1024 + 58 and head[1024 + 56:1024 + 58] == b"\x53\xef":
        return "ext"
    # A FAT boot sector without the type string: a plausible BPB and the 55 AA mark.
    if head[510:512] == b"\x55\xaa" and head[0] in (0xEB, 0xE9):
        bps = struct.unpack_from("<H", head, 11)[0]
        spc, reserved, fats = head[13], struct.unpack_from("<H", head, 14)[0], head[16]
        if bps in (512, 1024, 2048, 4096) and spc and not spc & (spc - 1) and reserved \
                and fats in (1, 2):
            return "fat"
    return None


def open_filesystem(stream, label: Optional[str] = None) -> Filesystem:
    """The file system on a volume stream. Raises FilesystemError naming the image when there is
    none, or when the one there cannot be opened (a damaged boot sector, a truncated MFT)."""
    if not isinstance(stream, ImageStream):
        stream = slice_of(stream, 0)
    image = getattr(stream, "name", None) or "the image"
    where = label or getattr(stream, "label", None) or "the volume"
    tag = "%s: %s" % (image, where)
    try:
        take_last_error()
        kind = sniff(stream)
    except Exception as exc:
        raise FilesystemError("%s: its first sectors cannot be read: %s" % (tag, short_error(exc))) from None
    if kind is None:
        raise FilesystemError("%s holds no NTFS, FAT or ext file system" % tag)
    try:
        if kind == "ntfs":
            return NtfsFilesystem(stream, tag)
        if kind in ("fat", "exfat"):
            return FatFilesystem(stream, tag, exfat=(kind == "exfat"))
        return ExtFilesystem(stream, tag)
    except Exception as exc:
        raise FilesystemError("%s: the %s file system could not be opened: %s"
                              % (tag, kind.upper(), _why(exc))) from None

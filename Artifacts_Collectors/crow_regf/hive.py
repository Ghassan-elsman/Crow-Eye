r"""The hive reader itself: base block, hbins, cells, keys and values.

Crow-Eye read hives with python-registry, and it was not reliable enough to
build evidence on: it ignored dirty hives, named the default
value "(default)" where winreg gives "", decoded compressed names as cp1252
(and raised on five of its bytes), kept 12 bits of a value's type, read
inline and fixed-width data through the wrong field, and read every hive
whole into memory. This module is the replacement, standard library only.

How it reads, and why:

* The file is mapped (mmap), never read whole. A 128 MB SOFTWARE hive used to
  be 128 MB of Python bytes before the first key; here it is page cache, and
  opening it and reading one deep key touches a few pages.
* A dirty hive is read the way its logs leave it. The replay is
  registry_transaction_log's (the one checked byte for byte against yarp),
  not a second implementation; its RecoveryResult is kept on the Hive, so the
  case can say what was applied, and the evidence is never written to.
* A bad cell never ends the read. Every offset is bounds-checked against the
  file; a key or value that cannot be read whole is marked (`damaged` holds the
  reason) and everything the damage did not touch reads as written. A subkey
  list that loops, and a subkey entry that points back up the tree, are
  detected, so a hostile or broken hive cannot hang the reader or report a
  key twice.
* Names compare as winreg compares them: case-insensitively, one UTF-16 code
  unit at a time, beyond ASCII (CAF<E-acute> finds Caf<e-acute>, Cyrillic folds).

Offsets: a record stores offsets relative to the first hbin; everything this
module hands out (`cell_offset`, `security_offset`, `Hive.cells()`) is a FILE
offset, the cell's size field, so it can be used on `Hive.buffer` directly.
"""

import collections
import logging
import mmap
import os
import shutil
import struct
import tempfile
import threading
import weakref

from . import _upcase
from Artifacts_Collectors import registry_transaction_log as _rtl
from utils.time_utils import filetime_to_datetime

# Named, so its records reach the case's parsers.log.
_logger = logging.getLogger(__name__)

# A dirty hive that could not be replayed is said once per file state (path,
# size, modification time), not once per open: a caller that opens the same
# SYSTEM for every device it asks about would otherwise repeat it hundreds of
# times. A different file, or the same file changed, is said again.
_warned_not_replayed = set()
_warned_lock = threading.Lock()


def _warn_not_replayed(path, reason):
    try:
        st = os.stat(path)
        state = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)
    except OSError:
        state = (path, None, None)
    with _warned_lock:
        if state in _warned_not_replayed:
            return
        _warned_not_replayed.add(state)
    _logger.warning("Registry hive %s is dirty and was NOT replayed (%s); it is read as "
                    "collected, which may not be the registry's final state: %s",
                    os.path.basename(path), reason or "no reason given", path)


# ---------------------------------------------------------------------------
# The format's numbers
# ---------------------------------------------------------------------------

BASE_BLOCK_LEN = 4096          # a primary hive's base block; hbins follow it
HBIN_HEADER_LEN = 32
_NO_OFFSET = 0xFFFFFFFF        # "no cell" in any offset field

# Big data: a value longer than this is stored in a db record's segments in
# hive 1.4 and later; each segment holds this many bytes of it.
BIG_DATA_THRESHOLD = 16344
BIG_DATA_SEGMENT = 16344

# nk record fields, from the start of the record (the cell's payload).
_NK_FLAGS = 0x02
_NK_TIMESTAMP = 0x04
_NK_PARENT = 0x10
_NK_SUBKEY_COUNT = 0x14
_NK_SUBKEY_LIST = 0x1C
_NK_VALUE_COUNT = 0x24
_NK_VALUE_LIST = 0x28
_NK_SECURITY = 0x2C
_NK_CLASS = 0x30
_NK_NAME_LENGTH = 0x48
_NK_CLASS_LENGTH = 0x4A
_NK_NAME = 0x4C

_NK_FLAG_HIVE_ENTRY = 0x0004   # the root key
_NK_FLAG_COMPRESSED = 0x0020   # name stored one byte per character (Latin-1)

# vk record fields.
_VK_NAME_LENGTH = 0x02
_VK_DATA_SIZE = 0x04
_VK_DATA_OFFSET = 0x08
_VK_TYPE = 0x0C
_VK_FLAGS = 0x10
_VK_NAME = 0x14
_VK_FLAG_COMPRESSED = 0x0001
_VK_INLINE = 0x80000000        # the data IS the offset field

REG_NONE, REG_SZ, REG_EXPAND_SZ, REG_BINARY = 0, 1, 2, 3
REG_DWORD, REG_DWORD_BIG_ENDIAN, REG_LINK, REG_MULTI_SZ = 4, 5, 6, 7
REG_RESOURCE_LIST, REG_FULL_RESOURCE_DESCRIPTOR = 8, 9
REG_RESOURCE_REQUIREMENTS_LIST, REG_QWORD = 10, 11

_U16 = struct.Struct("<H").unpack_from
_U32 = struct.Struct("<I").unpack_from
_I32 = struct.Struct("<i").unpack_from
_U64 = struct.Struct("<Q").unpack_from


class HiveError(Exception):
    """The file is not a registry hive this reader can open (or cannot be read)."""


class KeyNotFound(KeyError):
    """No key at that path (matched case-insensitively, as winreg does)."""


class ValueNotFound(KeyError):
    """No value of that name in the key (matched case-insensitively)."""


HBin = collections.namedtuple("HBin", "offset size")
Cell = collections.namedtuple("Cell", "offset size allocated")


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

# Windows' own upcase table (see _upcase.py). A Python str holds a character
# outside the BMP as one character, which the table does not list, and a lone
# surrogate as one code unit, which the table leaves alone - so translating
# character by character is exactly upcasing UTF-16 code unit by code unit.
_UPCASE = _upcase.changes()


def fold(text):
    """A name as Windows compares it: each UTF-16 code unit upcased by
    RtlUpcaseUnicodeChar's table, never str.upper()."""
    if text.isascii():
        return text.upper()          # the table's a-z, and nothing else in ASCII
    # Read back as UTF-16 code units, so a surrogate pair held as two
    # characters compares equal to the one character a hive name decodes to.
    return text.translate(_UPCASE).encode("utf-16-le", "surrogatepass").decode(
        "utf-16-le", "surrogatepass")


def safe_text(text):
    """`text` with each lone surrogate replaced by U+FFFD, for storing.

    A name read from a hive can hold half a surrogate pair. Lookups keep it
    exact (that is the name Windows matches), but UTF-8 and SQLite cannot hold
    it, so rows take this form; a valid pair becomes its one character.
    """
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _lh_hash(folded):
    """The hash an lh list stores beside each entry, of an already folded name."""
    value = 0
    data = folded.encode("utf-16-le", "surrogatepass")
    for (unit,) in struct.iter_unpack("<H", data):
        value = (value * 37 + unit) & 0xFFFFFFFF
    return value


def _decode_name(raw, compressed):
    # A compressed name is one byte per character and Windows writes Latin-1
    # there (0x80-0x9F included); cp1252, python-registry's reading, turns
    # 0x80 into the euro sign and raises on five bytes. An odd-length UTF-16
    # name reads its whole characters and drops the stray byte.
    if compressed:
        return raw.decode("latin-1")
    if len(raw) % 2:
        raw = raw[:-1]
    return raw.decode("utf-16-le", "surrogatepass")


def _utf16(raw):
    if len(raw) % 2:
        raw = raw[:-1]
    return raw.decode("utf-16-le", "surrogatepass")


def decode_data(value_type, raw):
    """A value's data as winreg reads it (the round's contract).

    Strings stop at the first NUL; REG_MULTI_SZ keeps inner empty strings and
    drops the terminator's; DWORD, big-endian DWORD and QWORD are integers
    only when the data has exactly their width; everything else - binary,
    resource lists, links, types Windows does not define and device-property
    types with high bits set - stays the raw bytes. The type is matched on its
    full 32 bits: 0xFFFF0001 is not REG_SZ.
    """
    raw = bytes(raw)
    if value_type in (REG_SZ, REG_EXPAND_SZ):
        return _utf16(raw).split("\x00", 1)[0]
    if value_type == REG_MULTI_SZ:
        text = _utf16(raw)
        if text.endswith("\x00"):
            text = text[:-1]
        if not text:
            return []
        parts = text.split("\x00")
        if parts[-1] == "":
            parts.pop()
        return parts
    if value_type == REG_DWORD:
        return _U32(raw)[0] if len(raw) == 4 else raw
    if value_type == REG_DWORD_BIG_ENDIAN:
        return struct.unpack(">I", raw)[0] if len(raw) == 4 else raw
    if value_type == REG_QWORD:
        return _U64(raw)[0] if len(raw) == 8 else raw
    return raw


def filetime_to_utc(raw):
    """Aware UTC as utils/time_utils gives it (floored to the microsecond); None for 0."""
    if not raw:
        return None
    try:
        return filetime_to_datetime(raw)
    except (OverflowError, ValueError):
        # A FILETIME past year 9999 is not a time; a damaged key can hold one.
        return None


def _base_block_checksum(block):
    value = 0
    for (dword,) in struct.iter_unpack("<I", bytes(block[:508])):
        value ^= dword
    if value == 0xFFFFFFFF:
        return 0xFFFFFFFE
    if value == 0:
        return 1
    return value


# ---------------------------------------------------------------------------
# Keys and values
# ---------------------------------------------------------------------------

class Value(object):
    """One vk record: name, full type, raw bytes, decoded data."""

    __slots__ = ("_hive", "cell_offset", "_p", "_end", "name", "type", "_raw", "_damage")

    def __init__(self, hive, cell_offset, p, end):
        self._hive = hive
        self.cell_offset = cell_offset
        self._p = p
        self._end = end
        self._raw = None
        self._damage = ""
        buf = hive._buf
        length = _U16(buf, p + _VK_NAME_LENGTH)[0]
        if length:
            stop = p + _VK_NAME + length
            if stop > end:
                self._damage = "value name runs past its cell"
                stop = end
            self.name = _decode_name(buf[p + _VK_NAME:stop],
                                     _U16(buf, p + _VK_FLAGS)[0] & _VK_FLAG_COMPRESSED)
        else:
            self.name = ""          # the key's default value, as winreg names it
        self.type = _U32(buf, p + _VK_TYPE)[0]

    def __repr__(self):
        return "<crow_regf.Value %r type=0x%x>" % (self.name, self.type)

    @property
    def raw(self):
        """The stored bytes: inline data cut to its length, one cell, or the db segments joined."""
        if self._raw is None:
            self._raw = self._read_raw()
        return self._raw

    @property
    def data(self):
        return decode_data(self.type, self.raw)

    @property
    def damaged(self):
        """"" when sound, otherwise why this value could not be read as written."""
        if self._raw is None:
            self._raw = self._read_raw()
        return self._damage

    def _mark(self, reason):
        if not self._damage:
            self._damage = reason

    def _read_raw(self):
        hive, buf, p = self._hive, self._hive._buf, self._p
        size_field = _U32(buf, p + _VK_DATA_SIZE)[0]
        data_field = buf[p + _VK_DATA_OFFSET:p + _VK_DATA_OFFSET + 4]
        length = size_field & 0x7FFFFFFF
        if size_field & _VK_INLINE:
            # The high bit says the four bytes of the offset field are the
            # data. Reading them as a pointer is how a 4-byte value turns into
            # a wild read somewhere else in the hive.
            if length > 4:
                self._mark("inline data longer than 4 bytes")
                return data_field
            return data_field[:length]
        if length == 0:
            return b""
        cell = hive._cell(_U32(buf, p + _VK_DATA_OFFSET)[0])
        if cell is None:
            self._mark("data cell out of bounds")
            return b""
        start, stop = cell
        if (hive.minor >= 4 and length > BIG_DATA_THRESHOLD
                and buf[start:start + 2] == b"db"):
            return self._big_data(start, stop, length)
        if length > stop - start:
            self._mark("data longer than its cell")
            return buf[start:stop]
        return buf[start:start + length]

    def _big_data(self, start, stop, length):
        # A db record: a segment count and the offset of a list of segment
        # cells, each holding up to 16,344 bytes of the value.
        hive, buf = self._hive, self._hive._buf
        if stop - start < 8:
            self._mark("big-data record shorter than its header")
            return b""
        count = _U16(buf, start + 2)[0]
        listed = hive._cell(_U32(buf, start + 4)[0])
        if listed is None or listed[1] - listed[0] < 4 * count:
            self._mark("big-data segment list out of bounds")
            return b""
        out = bytearray()
        seen = set()
        for index, rel in enumerate(struct.unpack_from("<%dI" % count, buf, listed[0])):
            seg = hive._cell(rel)
            if seg is None or rel in seen:
                # A repeated segment is damage too: it could otherwise make a
                # value longer than the file it came from.
                self._mark("big-data segment out of bounds")
                return bytes(out[:length])
            seen.add(rel)
            if index < count - 1 and seg[1] - seg[0] < BIG_DATA_SEGMENT:
                # Every segment but the last holds a full 16,344 bytes; a
                # shorter one shifts everything after it, so what is joined
                # here is not the value as written.
                self._mark("big-data segment shorter than 16,344 bytes")
            take = min(BIG_DATA_SEGMENT, length - len(out), seg[1] - seg[0])
            out += buf[seg[0]:seg[0] + take]
            if len(out) >= length:
                break
        if len(out) < length:
            self._mark("big data shorter than its length")
        return bytes(out[:length])


class Key(object):
    """One nk record. Lists are read when first asked for, then kept."""

    # __weakref__: the Hive holds its root weakly (see Hive.root), so a hive no
    # one holds is freed - and its file let go - the moment its last name goes.
    __slots__ = ("_hive", "cell_offset", "_p", "_end", "name", "_path", "_lineage",
                 "_damage", "_subkeys", "_values", "_class", "_class_read", "_partial",
                 "__weakref__")

    def __init__(self, hive, cell_offset, p, end, path=None, lineage=None):
        self._hive = hive
        self.cell_offset = cell_offset
        self._p = p
        self._end = end
        self._path = path
        self._lineage = lineage
        self._damage = ""
        self._subkeys = None
        self._values = None
        self._class = None
        self._class_read = False
        self._partial = False
        buf = hive._buf
        length = _U16(buf, p + _NK_NAME_LENGTH)[0]
        stop = p + _NK_NAME + length
        if stop > end:
            self._damage = "key name runs past its cell"
            stop = end
        self.name = _decode_name(buf[p + _NK_NAME:stop],
                                 _U16(buf, p + _NK_FLAGS)[0] & _NK_FLAG_COMPRESSED)

    def __repr__(self):
        return "<crow_regf.Key %r>" % (self.path,)

    def _mark(self, reason):
        if not self._damage:
            self._damage = reason

    # -- the record's own fields --------------------------------------------
    @property
    def path(self):
        """The path from the root in stored case, "\\"-joined; the root's is ""."""
        if self._path is None:
            self._chain()
        return self._path

    @property
    def path_partial(self):
        """True when the path could not be read up to the root (it then starts with "[")."""
        if self._path is None:
            self._chain()
        return self._partial

    @property
    def timestamp_raw(self):
        return _U64(self._hive._buf, self._p + _NK_TIMESTAMP)[0]

    @property
    def timestamp(self):
        """Last write, aware UTC as utils/time_utils reads it (floored); None for 0."""
        return filetime_to_utc(self.timestamp_raw)

    @property
    def class_name(self):
        if not self._class_read:
            self._class = self._read_class()
            self._class_read = True
        return self._class

    @property
    def security_offset(self):
        """File offset of this key's sk cell, or None when it has none we can read."""
        hive = self._hive
        cell = hive._cell(_U32(hive._buf, self._p + _NK_SECURITY)[0])
        if cell is None or hive._buf[cell[0]:cell[0] + 2] != b"sk":
            return None
        return cell[0] - 4

    @property
    def damaged(self):
        """"" when sound, otherwise why part of this key could not be read.

        Some damage is only found by reading the key's lists, so they are read
        before this answers.
        """
        self._read_subkeys()
        self._read_values()
        self.class_name
        return self._damage

    def _read_class(self):
        hive, buf, p = self._hive, self._hive._buf, self._p
        rel = _U32(buf, p + _NK_CLASS)[0]
        length = _U16(buf, p + _NK_CLASS_LENGTH)[0]
        if rel == _NO_OFFSET or not length:
            return None
        cell = hive._cell(rel)
        if cell is None:
            self._mark("class name out of bounds")
            return None
        start, stop = cell
        if length > stop - start:
            self._mark("class name runs past its cell")
            length = stop - start
        return _utf16(buf[start:start + length]).rstrip("\x00") or None

    def _chain(self):
        # A key found by its cell (Hive.key_at) has no walk behind it: its path
        # is read up the parent chain, to the root, stopping at a cycle or a
        # parent that is not a key.
        # A chain that breaks never yields a path that reads as a real one:
        # what could be read keeps a marker in front ("[orphan]" when a parent
        # is not a key, "[path cycle]" when the chain loops), never the root.
        hive = self._hive
        names, lineage, key, broken = [], set(), self, ""
        while True:
            lineage.add(key.cell_offset)
            flags = _U16(hive._buf, key._p + _NK_FLAGS)[0]
            if key.cell_offset == hive._root_cell or flags & _NK_FLAG_HIVE_ENTRY:
                break
            names.append(key.name)
            parent = hive._key_at_rel(_U32(hive._buf, key._p + _NK_PARENT)[0])
            if parent is None:
                broken = "[orphan]"
            elif parent.cell_offset in lineage:
                broken = "[path cycle]"
            if broken:
                self._mark("parent chain broken")
                break
            key = parent
        if self._path is None:
            if broken:
                names.append(broken)
                self._partial = True
            self._path = "\\".join(reversed(names))
        if self._lineage is None:
            lineage.discard(self.cell_offset)
            self._lineage = frozenset(lineage)

    # -- subkeys ----------------------------------------------------------------
    def _subkey_entries(self):
        """[(hbin-relative nk offset, lh hash or None)], marking what is damaged."""
        hive, buf, p = self._hive, self._hive._buf, self._p
        count = _U32(buf, p + _NK_SUBKEY_COUNT)[0]
        if count == 0 or count == _NO_OFFSET:
            return []
        rel = _U32(buf, p + _NK_SUBKEY_LIST)[0]
        cell = hive._cell(rel)
        if cell is None:
            self._mark("subkey list out of bounds")
            return []
        start, stop = cell
        sig = buf[start:start + 2]
        if sig == b"ri":
            out, seen = [], set()
            for leaf_rel in self._list_offsets(start, stop, 4, "index root"):
                if leaf_rel in seen:
                    self._mark("index root lists a leaf twice")
                    continue
                seen.add(leaf_rel)
                leaf = hive._cell(leaf_rel)
                if leaf is None:
                    self._mark("subkey leaf out of bounds")
                    continue
                leaf_sig = buf[leaf[0]:leaf[0] + 2]
                if leaf_sig == b"ri":
                    # An ri entry must point at a leaf; an ri inside an ri is
                    # damage, and skipping it is what ends a list that holds
                    # itself or two that hold each other.
                    self._mark("index root inside an index root")
                    continue
                if leaf_sig not in (b"li", b"lf", b"lh"):
                    self._mark("index root entry is not a subkey leaf")
                    continue
                out.extend(self._leaf(leaf[0], leaf[1], leaf_sig))
            return out
        if sig in (b"li", b"lf", b"lh"):
            return self._leaf(start, stop, sig)
        self._mark("subkey list of an unknown kind")
        return []

    def _list_offsets(self, start, stop, width, what):
        buf = self._hive._buf
        if stop - start < 4:
            self._mark("%s shorter than its header" % what)
            return ()
        count = _U16(buf, start + 2)[0]
        room = (stop - start - 4) // width
        if count > room:
            self._mark("%s count runs past its cell" % what)
            count = room
        if width == 4:
            return struct.unpack_from("<%dI" % count, buf, start + 4)
        return struct.unpack_from("<%dI" % (2 * count), buf, start + 4)

    def _leaf(self, start, stop, sig):
        if sig == b"li":
            return [(rel, None) for rel in self._list_offsets(start, stop, 4, "subkey leaf")]
        pairs = self._list_offsets(start, stop, 8, "subkey leaf")
        if sig == b"lh":
            return list(zip(pairs[0::2], pairs[1::2]))
        return [(rel, None) for rel in pairs[0::2]]

    def _child_lineage(self):
        if self._lineage is None:
            self._chain()
        return self._lineage | {self.cell_offset}

    def _child_path(self, name):
        path = self.path
        return name if not path else path + "\\" + name

    def _read_subkeys(self):
        if self._subkeys is not None:
            return self._subkeys
        hive = self._hive
        entries = self._subkey_entries()
        lineage = self._child_lineage() if entries else frozenset()
        out, seen = [], set()
        for rel, _hash in entries:
            if rel in seen:
                # Windows lists a key once; a second entry is damage, and the
                # key comes back once.
                self._mark("subkey listed twice")
                continue
            seen.add(rel)
            if BASE_BLOCK_LEN + rel in lineage:
                # A subkey entry pointing at this key or one above it would
                # make the tree a cycle: the walk would never end.
                self._mark("subkey list points back up the tree")
                continue
            child = hive._key_at_rel(rel, lineage=lineage)
            if child is None:
                self._mark("subkey entry is not a key")
                continue
            child._path = self._child_path(child.name)
            out.append(child)
        self._subkeys = out
        return out

    def subkeys(self):
        """The subkeys, in list order."""
        return list(self._read_subkeys())

    def subkey(self, name):
        """One subkey by name, case-insensitively; raises KeyNotFound."""
        found = self._find_subkey(fold(name))
        if found is None:
            raise KeyNotFound("%s\\%s" % (self.path, name) if self.path else name)
        return found

    def _find_subkey(self, folded):
        if self._subkeys is not None:
            for key in self._subkeys:
                if fold(key.name) == folded:
                    return key
            return None
        # The lh fast path: an lh entry carries the hash of the upcased name,
        # so most entries are passed over without reading their nk. A name
        # whose hash does not match is still checked afterwards, so a hash
        # this module folds differently from Windows can cost time, never a key.
        hive = self._hive
        entries = self._subkey_entries()
        if not entries:
            return None
        want = _lh_hash(folded)
        lineage = None
        ordered = [e for e in entries if e[1] == want] + [e for e in entries if e[1] != want]
        for rel, _hash in ordered:
            name = hive._name_at(rel)
            if name is None or fold(name) != folded:
                continue
            if lineage is None:
                lineage = self._child_lineage()
            if BASE_BLOCK_LEN + rel in lineage:
                continue
            child = hive._key_at_rel(rel, lineage=lineage)
            if child is not None:
                child._path = self._child_path(child.name)
                return child
        return None

    # -- values -----------------------------------------------------------------
    def _read_values(self):
        if self._values is not None:
            return self._values
        hive, buf, p = self._hive, self._hive._buf, self._p
        out = []
        count = _U32(buf, p + _NK_VALUE_COUNT)[0]
        if count and count != _NO_OFFSET:
            cell = hive._cell(_U32(buf, p + _NK_VALUE_LIST)[0])
            if cell is None:
                self._mark("value list out of bounds")
            else:
                start, stop = cell
                room = (stop - start) // 4
                if count > room:
                    self._mark("value count runs past its list")
                    count = room
                for rel in struct.unpack_from("<%dI" % count, buf, start):
                    value = hive._value_at_rel(rel)
                    if value is None:
                        self._mark("value entry is not a value")
                        continue
                    out.append(value)
        self._values = out
        return out

    def values(self):
        """The values, in list order; the default value is named ""."""
        return list(self._read_values())

    def value(self, name):
        """One value by name, case-insensitively.

        "" is the default value, and "(default)" in any case is an alias for
        it - unless a value is literally named "(default)", which winreg finds
        first and so does this. A miss raises ValueNotFound.
        """
        values = self._read_values()
        folded = fold(name)
        for value in values:
            if fold(value.name) == folded:
                return value
        if folded == "(DEFAULT)":
            for value in values:
                if value.name == "":
                    return value
        raise ValueNotFound("%s : %s" % (self.path, name))


# ---------------------------------------------------------------------------
# The hive
# ---------------------------------------------------------------------------

class _Mapped(object):
    """One mapped file and what goes with it: the handle, and the folder of a
    recovered copy. Released by close(), or when the Hive is collected."""

    def __init__(self, mapping, handle, workspace=None):
        self.mapping = mapping
        self.handle = handle
        self.workspace = workspace

    def release(self):
        # Unmapped before the recovered copy is removed: Windows will not
        # delete a file that is still mapped. A buffer still exported (a
        # memoryview of Hive.buffer held somewhere) keeps the mapping open;
        # that is said in words, and nothing is forgotten, so a later close()
        # finishes the job.
        if self.mapping is not None:
            try:
                self.mapping.close()
            except BufferError as exc:
                raise HiveError("the hive is still in use: a view of its buffer is held "
                                "(release it, then close again): %s" % exc)
            self.mapping = None
        if self.handle is not None:
            try:
                self.handle.close()
            except OSError:
                pass
            self.handle = None
        if self.workspace:
            shutil.rmtree(self.workspace, ignore_errors=True)
            if not os.path.exists(self.workspace):
                self.workspace = None


def _release_quietly(mapped):
    # At collection or interpreter exit there is no one to tell.
    try:
        mapped.release()
    except Exception:
        pass


class Hive(object):
    """An opened hive. Use as a context manager, or call close()."""

    def __init__(self, path, replay=True):
        self.path = path
        self.recovery = None
        self.replayed = False
        self._mapped = None
        self._finalizer = None
        self._adopt(self._map(path))
        try:
            self._read(path, replay)
        except HiveError:
            self._drop()
            raise
        except Exception as exc:
            # open_hive raises HiveError and nothing else, and never leaves
            # the file held when it does.
            self._drop()
            raise HiveError("cannot read %s: %s: %s" % (path, type(exc).__name__, exc))

    def _adopt(self, mapped):
        if self._finalizer is not None:
            self._finalizer.detach()
        self._mapped = mapped
        self._finalizer = weakref.finalize(self, _release_quietly, mapped)
        self._buf = mapped.mapping
        self._len = len(mapped.mapping)

    def _drop(self):
        try:
            self.close()
        except HiveError:
            pass

    def _read(self, path, replay):
        mapping = self._buf
        if mapping[0:4] != b"regf":
            raise HiveError("not a registry hive (no regf signature): %s" % path)
        # The facts of the GIVEN file: whether it is dirty is a statement
        # about the evidence, whatever the replay then makes of it.
        block = mapping[0:512]
        seq1, seq2 = _U32(block, 0x04)[0], _U32(block, 0x08)[0]
        self.sequence = (seq1, seq2)
        self.dirty = seq1 != seq2
        self.version = (_U32(block, 0x14)[0], _U32(block, 0x18)[0])
        self.checksum_ok = _U32(block, 508)[0] == _base_block_checksum(block)
        if replay:
            self._replay(path)
            if self.dirty and not self.replayed:
                # Never silent: the rows about to be read may not be the
                # registry's final state, and the caller may not record it.
                _warn_not_replayed(path, getattr(self.recovery, "reason", ""))
        self._load()

    @staticmethod
    def _map(path):
        try:
            size = os.path.getsize(path)
        except OSError as exc:
            raise HiveError("cannot read %s: %s" % (path, exc))
        if size < BASE_BLOCK_LEN + HBIN_HEADER_LEN:
            raise HiveError("not a registry hive (shorter than a base block and one hbin): %s" % path)
        try:
            handle = open(path, "rb")
        except OSError as exc:
            raise HiveError("cannot read %s: %s" % (path, exc))
        try:
            mapping = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        except (OSError, ValueError) as exc:
            handle.close()
            raise HiveError("cannot map %s: %s" % (path, exc))
        return _Mapped(mapping, handle)

    def _replay(self, path):
        # registry_transaction_log writes the recovered copy; it goes to a
        # folder of our own in the temp directory, never beside the evidence,
        # and is removed when the hive is closed. Without a folder (a full
        # disk) the hive is read as it is, and the recovery result says why.
        try:
            workspace = tempfile.mkdtemp(prefix="crow_regf_replay_")
        except OSError as exc:
            recovery = _rtl.RecoveryResult(path)
            recovery.sequence_1, recovery.sequence_2 = self.sequence
            recovery.was_dirty = self.dirty
            recovery.reason = "not replayed: no temporary folder for the recovered copy (%s)" % exc
            self.recovery = recovery
            return
        try:
            recovery = _rtl.recover_hive(path, os.path.join(workspace, "recovered.hve"))
        except Exception as exc:          # the replay must not cost the read
            recovery = _rtl.RecoveryResult(path)
            recovery.reason = "replay failed: %s" % exc
        self.recovery = recovery
        if not recovery.recovered:
            shutil.rmtree(workspace, ignore_errors=True)
            return
        try:
            mapped = self._map(recovery.recovered_path)
        except HiveError:
            shutil.rmtree(workspace, ignore_errors=True)
            recovery.reason = "recovered copy could not be read; the hive is read as it is"
            return
        mapped.workspace = workspace
        original = self._mapped
        self._adopt(mapped)
        original.release()            # nothing has seen the original's buffer yet
        self.replayed = True

    def _load(self):
        buf = self._buf
        self.minor = _U32(buf, 0x18)[0]
        self._hbins_size = _U32(buf, 0x28)[0]
        if buf[BASE_BLOCK_LEN:BASE_BLOCK_LEN + 4] != b"hbin":
            raise HiveError("not a registry hive (no hbin after the base block): %s" % self.path)
        root_rel = _U32(buf, 0x24)[0]
        self._root_rel = root_rel
        self._root_cell = BASE_BLOCK_LEN + root_rel
        root = self._key_at_rel(root_rel, path="", lineage=frozenset())
        if root is None:
            raise HiveError("the root offset is outside the file or not at a key: %s" % self.path)
        self._root_ref = weakref.ref(root)

    @property
    def root(self):
        """The root key.

        Held weakly: every Key holds its Hive, so a Hive holding its root
        strongly made a cycle, and a hive no one used any more stayed mapped -
        its file open, undeletable on Windows - until the cycle collector ran.
        A root no one holds is read again (one nk record) when next asked for.
        """
        root = self._root_ref()
        if root is None:
            root = self._key_at_rel(self._root_rel, path="", lineage=frozenset())
            if root is None:                  # checked at open; the mapping is read-only
                raise HiveError("the root key cannot be read: %s" % self.path)
            self._root_ref = weakref.ref(root)
        return root

    # -- lifetime ---------------------------------------------------------------
    def close(self):
        """Release the mapping (and a recovered copy, if the logs were replayed).

        Raises HiveError, in words, while a view of `buffer` is still held;
        close again once it is released.
        """
        if self._mapped is not None:
            self._mapped.release()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.close()
            return False
        # The with-body raised: that is the error the caller must see. A close
        # that fails on top of it (a view of the buffer still held) must not
        # replace it; the mapping stays registered, so a later close() or the
        # collector still releases it.
        try:
            self.close()
        except Exception as close_exc:        # noqa: BLE001
            _logger.debug("closing %s after an error in the with-body failed too: %s",
                          self.path, close_exc)
        return False

    @property
    def buffer(self):
        """The bytes read (the file, or its recovered copy when replayed): file offsets."""
        return self._buf

    # -- cells --------------------------------------------------------------------
    def _cell(self, rel):
        """(payload start, payload end) of the cell at hbin-relative `rel`, or None."""
        if rel == 0 or rel == _NO_OFFSET:
            return None
        at = BASE_BLOCK_LEN + rel
        if at + 4 > self._len:
            return None
        size = _I32(self._buf, at)[0]
        if size < 0:
            size = -size
        if size < 8 or at + size > self._len:
            return None
        return at + 4, at + size

    def _key_at_rel(self, rel, path=None, lineage=None):
        cell = self._cell(rel)
        if cell is None:
            return None
        start, stop = cell
        if stop - start < _NK_NAME or self._buf[start:start + 2] != b"nk":
            return None
        return Key(self, start - 4, start, stop, path=path, lineage=lineage)

    def _name_at(self, rel):
        cell = self._cell(rel)
        if cell is None:
            return None
        start, stop = cell
        buf = self._buf
        if stop - start < _NK_NAME or buf[start:start + 2] != b"nk":
            return None
        length = _U16(buf, start + _NK_NAME_LENGTH)[0]
        return _decode_name(buf[start + _NK_NAME:min(stop, start + _NK_NAME + length)],
                            _U16(buf, start + _NK_FLAGS)[0] & _NK_FLAG_COMPRESSED)

    def _value_at_rel(self, rel):
        cell = self._cell(rel)
        if cell is None:
            return None
        start, stop = cell
        if stop - start < _VK_NAME or self._buf[start:start + 2] != b"vk":
            return None
        return Value(self, start - 4, start, stop)

    def hbins(self):
        """Each hbin (.offset, .size), in file order, up to the size the base block declares."""
        out = []
        buf = self._buf
        end = min(self._len, BASE_BLOCK_LEN + self._hbins_size)
        at = BASE_BLOCK_LEN
        while at + HBIN_HEADER_LEN <= end and buf[at:at + 4] == b"hbin":
            size = _U32(buf, at + 8)[0]
            if size < 4096 or size % 4096 or at + size > end:
                break
            out.append(HBin(at, size))
            at += size
        return out

    def cells(self):
        """Every cell of every hbin in file order: .offset (its size field), .size, .allocated."""
        buf = self._buf
        for hbin in self.hbins():
            cell = hbin.offset + HBIN_HEADER_LEN
            stop = hbin.offset + hbin.size
            while cell + 4 <= stop:
                field = _I32(buf, cell)[0]
                length = -field if field < 0 else field
                if length < 8 or cell + length > stop:
                    break
                yield Cell(cell, length, field < 0)
                cell += length

    def key_at(self, offset):
        """The Key of the allocated nk cell at file offset `offset`; None for any other cell."""
        if offset < BASE_BLOCK_LEN + HBIN_HEADER_LEN or offset + 4 > self._len:
            return None
        if _I32(self._buf, offset)[0] >= 0:
            return None
        return self._key_at_rel(offset - BASE_BLOCK_LEN)

    # -- keys ---------------------------------------------------------------------
    def key(self, path):
        """The key at `path`, matched case-insensitively; "" and "\\" are the root."""
        key = self.root
        for part in path.split("\\"):
            if not part:
                continue
            found = key._find_subkey(fold(part))
            if found is None:
                raise KeyNotFound(path)
            key = found
        return key

    def walk(self):
        """Every reachable key exactly once, pre-order, subkeys in list order."""
        root = self.root
        seen = {root.cell_offset}
        stack = [root]
        while stack:
            key = stack.pop()
            yield key
            children = []
            for child in key._read_subkeys():
                if child.cell_offset in seen:
                    # Listed under two keys: reported once, where first reached.
                    key._mark("a subkey is listed under another key too")
                    continue
                seen.add(child.cell_offset)
                children.append(child)
            children.reverse()
            stack.extend(children)


def remove_tree(path):
    """Remove a temporary folder that held hive files; True when it is gone.

    A Hive and its root Key refer to each other, so a hive nobody holds any
    more is freed by the cycle collector, not the moment its last name goes -
    and until then its mapping keeps the file open, which Windows will not
    delete. The reader it replaced held bytes, not the file, so a folder of
    exported or replayed hives (a SAM copy among them) always went. Here a
    first attempt that leaves the folder is followed by a collection, which
    releases every hive no one holds, and a second attempt.
    """
    if not path:
        return True
    shutil.rmtree(path, ignore_errors=True)
    if not os.path.exists(path):
        return True
    import gc
    gc.collect()
    shutil.rmtree(path, ignore_errors=True)
    if os.path.exists(path):
        _logger.warning("Temporary hive folder could not be removed (a hive in it is still "
                        "open): %s", path)
        return False
    return True


def open_hive(path, replay=True):
    """Open a hive file for reading. With replay (the default) a dirty hive is
    read as its .LOG1/.LOG2 leave it. Raises HiveError for a file that is not
    a hive; nothing else."""
    return Hive(path, replay=replay)

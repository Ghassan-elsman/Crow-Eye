"""
Disk images as seekable streams, without AGPL code.

Crow-Eye used to open every container through dissect.target / dissect.hypervisor /
dissect.evidence, which are AGPL-3.0 and cannot ship in a closed product. The containers are
now read by the libyal libraries (LGPL-3.0, dynamically loaded Python bindings) and by
Crow-Eye's own code where a format is plain bytes:

    EWF (E01, Ex01, split segments)   pyewf
    VHD (fixed, dynamic) and VHDX     pyvhdi
    VMDK                              pyvmdk
    raw, split raw (.001, .002 ...)   in-house concatenation

Every stream here has ``name`` (the image file's name, for every message), ``size``, and
read / seek / tell / readinto / get_size, so it can be handed to the libyal file system
readers as a file object. A read of bytes the image declares but cannot give (a truncated
file, a missing piece or segment) raises ImageReadError naming the image; it is never
returned short.

libewf does not refuse a chunk whose stored checksum fails: it returns the chunk ZERO-FILLED,
and pyewf has no call to tell. So for EWF version 1 (E01) Crow-Eye checks each chunk itself,
the first time any read touches it (EwfChunkMap: the Adler-32 trailer of an uncompressed
chunk, zlib's own Adler-32 of a compressed one), and a chunk that fails raises ImageReadError
naming the image, the chunk number, its media offset and the segment file - its bytes are
never returned. EWF version 2 (Ex01) chunks are not checked here (their layout is not read
in-house); libewf's own behaviour applies to them, and the stream's notes say so.

``unreadable`` lists the byte ranges of the disk the image declares but does not hold (a
missing piece of a split raw image, the segments of an E01 after a missing or damaged one, or
its missing last segments): (start, end, issue code, reason). A partition over one of them,
or past the image's end, is marked incomplete (partition_detector).
"""

import bisect
import glob
import io
import logging
import os
import re
import struct
import threading
import zlib
from typing import Dict, List, Optional, Sequence

logger = logging.getLogger("image_parsing.disk_streams")


_LAST = threading.local()

# Corrupt EWF chunks found by any reader in this process, per image: {chunk number: message}.
# The key is the image as it is - every segment's path, size and modification time - so an
# image changed in place is checked afresh. The record is a HINT, never a verdict: a segment
# restored with copy2 (or Explorer, robocopy) keeps its path, size and time, so before a chunk
# is refused from the record it is read and checked again, and a refusal that no longer holds
# is dropped. image_integrity.check_ewf reports the ones that still hold.
CORRUPT_CHUNKS: Dict[tuple, Dict[int, str]] = {}

# Up to this media size image_integrity.check_ewf checks every chunk of an E01 (a whole read of
# the image) before the parse; above it, only the chunks reads have met are checked, and the
# record and the collector say the rest were not checked. (image_integrity takes its value.)
VERIFY_ALL_LIMIT = 2 * 1024 ** 3


def image_key(paths) -> tuple:
    """The identity of an image's files as they are now: (path, size, mtime) per file."""
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((os.path.abspath(p), st.st_size, st.st_mtime_ns))
        except OSError:
            out.append((os.path.abspath(p), None, None))
    return tuple(out)


class ImageReadError(IOError):
    """Bytes the image declares could not be read. The message names the image.

    The last one raised on this thread is kept (take_last_error): a libyal reader that calls
    back into a stream reports the failure in its own words, which may lose ours."""

    def __init__(self, *args):
        super().__init__(*args)
        _LAST.error = self


def take_last_error() -> Optional["ImageReadError"]:
    """The ImageReadError raised last on this thread, cleared as it is taken."""
    err = getattr(_LAST, "error", None)
    _LAST.error = None
    return err


def short_error(exc) -> str:
    """A libyal error is a chain of sentences; the first two say what failed."""
    text = " ".join(str(exc).split())
    parts = [p for p in re.split(r"(?<=\.)\s+", text) if p]
    out = " ".join(parts[:2]) if parts else (type(exc).__name__)
    return out[:400]


class ImageStream(io.RawIOBase):
    """A read-only, seekable view of a disk (or of part of one)."""

    kind = "raw"

    def __init__(self, name: str, size: int):
        super().__init__()
        self.name = name
        self.size = int(size)
        self._pos = 0
        # (start, end, issue code, reason): ranges the image declares but does not hold
        self.unreadable = []
        self.corrupt_chunks: Dict[int, str] = {}

    # file-object surface (io, libyal's file object IO handle) ---------------------------
    def readable(self):
        return True

    def seekable(self):
        return True

    def writable(self):
        return False

    def tell(self):
        return self._pos

    def get_size(self):
        return self.size

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            pos = offset
        elif whence == io.SEEK_CUR:
            pos = self._pos + offset
        elif whence == io.SEEK_END:
            pos = self.size + offset
        else:
            raise ValueError("invalid whence %r" % whence)
        if pos < 0:
            raise ValueError("%s: negative seek position %d" % (self.name, pos))
        self._pos = pos
        return pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self._pos
        n = max(0, min(n, self.size - self._pos))
        if n == 0:
            return b""
        data = self._read_at(self._pos, n)
        self._pos += len(data)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def read_at(self, offset: int, n: int) -> bytes:
        """``n`` bytes at ``offset`` without moving the stream's position (clamped to size).
        A negative offset is refused: on a partition (SliceStream) it would be the disk's
        bytes before the partition - another volume's, or the gap after the table."""
        if offset < 0:
            raise ValueError("%s: negative read offset %d" % (self.name, offset))
        n = max(0, min(n, self.size - offset))
        if n <= 0:
            return b""
        return self._read_at(offset, n)

    def _read_at(self, offset: int, n: int) -> bytes:
        raise NotImplementedError

    def _short(self, offset, wanted, got, why=""):
        raise ImageReadError("%s: %d bytes at offset %d cannot be read (the image gave %d)%s"
                             % (self.name, wanted, offset, got, (": " + why) if why else ""))


class FileStream(ImageStream):
    """One raw file (a dd image, or a fixed VHD's disk without its footer)."""

    def __init__(self, path: str, name: Optional[str] = None):
        self.path = path
        self._fh = open(path, "rb")
        try:
            size = os.fstat(self._fh.fileno()).st_size
        except OSError:
            self._fh.seek(0, io.SEEK_END)
            size = self._fh.tell()
        super().__init__(name or os.path.basename(path), size)
        self._lock = threading.Lock()

    def _read_at(self, offset, n):
        with self._lock:
            self._fh.seek(offset)
            data = self._fh.read(n)
        if len(data) != n:
            self._short(offset, n, len(data), "the file is shorter than it was when opened")
        return data

    def close(self):
        try:
            self._fh.close()
        except Exception:
            pass
        super().close()


class ConcatStream(ImageStream):
    """Split raw pieces (disk.001, disk.002, ...) as one disk, in the order given. ``pieces`` may
    hold a missing piece as (None, size, name): its bytes are a hole, and a read of them raises
    naming the piece."""

    kind = "split"

    def __init__(self, paths: Sequence[str], name: Optional[str] = None, pieces=None):
        if pieces is None:
            pieces = [(str(p), None, os.path.basename(str(p))) for p in paths]
        self.paths = [p for p, _s, _n in pieces if p]
        self._fhs, self._starts, self._sizes, self._names = [], [], [], []
        total = 0
        try:
            for path, size, label in pieces:
                fh = open(path, "rb") if path else None
                if fh is not None:
                    size = os.fstat(fh.fileno()).st_size
                self._fhs.append(fh)
                self._starts.append(total)
                self._sizes.append(size)
                self._names.append(label)
                total += size
        except Exception:
            for fh in self._fhs:
                if fh is not None:
                    fh.close()
            raise
        super().__init__(name or os.path.basename(self.paths[0]), total)
        self._lock = threading.Lock()
        for i, fh in enumerate(self._fhs):
            if fh is None:
                s = self._starts[i]
                self.unreadable.append((s, s + self._sizes[i], "missing_segments",
                                        "piece %s (bytes %d-%d of the disk) is missing"
                                        % (self._names[i], s, s + self._sizes[i] - 1)))

    def _read_at(self, offset, n):
        out = bytearray()
        pos, left = offset, n
        with self._lock:
            i = bisect.bisect_right(self._starts, pos) - 1
            while left > 0 and 0 <= i < len(self._fhs):
                end = self._starts[i] + self._sizes[i]
                take = min(left, end - pos)
                if take > 0:
                    fh = self._fhs[i]
                    if fh is None:
                        raise ImageReadError(
                            "%s: bytes %d-%d of the disk are in piece %s, which is missing"
                            % (self.name, pos, pos + take - 1, self._names[i]))
                    fh.seek(pos - self._starts[i])
                    data = fh.read(take)
                    out += data
                    pos += len(data)
                    left -= len(data)
                    if len(data) != take:
                        break
                i += 1
        if len(out) != n:
            self._short(offset, n, len(out), "a segment is shorter than it was when opened")
        return bytes(out)

    def close(self):
        for fh in self._fhs:
            try:
                if fh is not None:
                    fh.close()
            except Exception:
                pass
        super().close()


class LibyalStream(ImageStream):
    """A libyal container handle (pyewf / pyvhdi / pyvmdk) as a stream. The handle reads its
    own segment or extent files through the Python file objects in ``files``."""

    def __init__(self, handle, name: str, size: int, files=(), kind="container", extra=(),
                 chunks: "EwfChunkMap" = None):
        super().__init__(name, size)
        self.kind = kind
        self._handle = handle
        self._files = list(files)
        self._extra = list(extra)            # parent handles kept alive (VHD differencing)
        self._lock = threading.Lock()
        self.notes: List[str] = []
        self.chunks = chunks                 # EWF1: every chunk checked as it is first read
        if chunks is not None:
            self.corrupt_chunks = chunks.corrupt

    @property
    def handle(self):
        return self._handle

    def _read_at(self, offset, n):
        if self.chunks is not None:
            self.chunks.check(offset, n)         # raises on a chunk whose checksum fails
        try:
            with self._lock:
                data = self._handle.read_buffer_at_offset(n, offset)
        except Exception as exc:
            raise ImageReadError("%s: %d bytes at offset %d cannot be read: %s"
                                 % (self.name, n, offset, short_error(exc))) from None
        if data is None or len(data) != n:
            self._short(offset, n, len(data or b""))
        return data

    def close(self):
        for h in [self._handle] + self._extra:
            try:
                h.close()
            except Exception:
                pass
        for fh in self._files:
            try:
                fh.close()
            except Exception:
                pass
        self._files = []
        if self.chunks is not None:
            self.chunks.close()
        super().close()


class SliceStream(ImageStream):
    """One partition of a disk stream as a volume of its own. Bytes the partition table
    declares beyond the end of the image are refused, in words naming the image."""

    kind = "slice"

    def __init__(self, parent: ImageStream, offset: int, size: int, label: str = ""):
        super().__init__(getattr(parent, "name", "image"), size)
        self.parent = parent
        self.offset = int(offset)
        self.label = label or ("the partition at byte %d" % self.offset)

    def _read_at(self, offset, n):
        if offset < 0 or n < 0:
            # never the disk's bytes before the partition
            raise ImageReadError("%s: %d bytes at offset %d of %s: before the partition's start"
                                 % (self.name, n, offset, self.label))
        start = self.offset + offset
        psize = getattr(self.parent, "size", None)
        if psize is not None and start + n > psize:
            raise ImageReadError(
                "%s: %s runs past the end of the image (byte %d): %d bytes at offset %d of it "
                "cannot be read - the image is truncated or its partition table is wrong"
                % (self.name, self.label, psize, n, offset))
        if hasattr(self.parent, "read_at"):
            data = self.parent.read_at(start, n)
        else:
            self.parent.seek(start)
            data = self.parent.read(n)
        if len(data) != n:
            self._short(offset, n, len(data))
        return data

    def close(self):
        # the parent (the disk) belongs to whoever opened it
        super().close()


def slice_of(stream, offset: int, size: Optional[int] = None, label: str = "") -> ImageStream:
    """A partition (or the rest of the disk from ``offset``) of any disk stream."""
    total = stream_size(stream)
    if size is None or size <= 0:
        size = max(0, total - offset)
    if not isinstance(stream, ImageStream):
        stream = _Wrapped(stream, total)
    return SliceStream(stream, offset, size, label)


class _Wrapped(ImageStream):
    """Any seekable file object (a vss_reader SnapshotStream, a test's stream) as an
    ImageStream, so slices and readers see one surface."""

    def __init__(self, fh, size):
        super().__init__(getattr(fh, "name", None) or type(fh).__name__, size)
        self._fh = fh
        self._lock = threading.Lock()

    def _read_at(self, offset, n):
        with self._lock:
            self._fh.seek(offset)
            data = self._fh.read(n)
        if len(data) != n:
            self._short(offset, n, len(data))
        return data


def stream_size(stream) -> int:
    size = getattr(stream, "size", None)
    if isinstance(size, int):
        return size
    if callable(getattr(stream, "get_size", None)):
        return int(stream.get_size())
    here = stream.tell()
    stream.seek(0, io.SEEK_END)
    end = stream.tell()
    stream.seek(here)
    return end


# ------------------------------------------------------------------------------------------
# Opening each kind of image
# ------------------------------------------------------------------------------------------

_EWF_EXT = re.compile(r"^\.([EeLlSs])(x?)([0-9A-Za-z]{2})$")


def ewf_segment_number(path: str) -> Optional[int]:
    """The segment number an EWF file name carries: .E01-.E99 are 1-99, then .EAA... (libewf's
    naming), or None for a name that is not an EWF segment."""
    m = _EWF_EXT.match(os.path.splitext(path)[1])
    if not m:
        return None
    tail = m.group(3)
    if tail.isdigit():
        return int(tail)
    if tail.isalpha():
        a, b = tail.upper()
        return 100 + (ord(a) - 65) * 26 + (ord(b) - 65)
    return None


def ewf_segments(first_segment: str) -> List[str]:
    """Every segment file of an EWF image beside ``first_segment`` (same name, an EWF
    extension of the same letter), ordered by segment number. Gaps are kept as gaps: the
    caller decides what a missing number means."""
    first_segment = os.path.abspath(first_segment)
    folder = os.path.dirname(first_segment)
    stem, ext = os.path.splitext(os.path.basename(first_segment))
    m = _EWF_EXT.match(ext)
    if not m:
        return [first_segment]
    letter, x = m.group(1).lower(), m.group(2).lower()
    found = {}
    try:
        names = os.listdir(folder)
    except OSError:
        names = []
    for name in names:
        s, e = os.path.splitext(name)
        mm = _EWF_EXT.match(e)
        if s != stem or not mm or mm.group(1).lower() != letter or mm.group(2).lower() != x:
            continue
        num = ewf_segment_number(name)
        if num is not None and num not in found:
            found[num] = os.path.join(folder, name)
    if not found:
        return [first_segment]
    return [found[k] for k in sorted(found)]


_EWF_SIGNATURES = (b"EVF\x09\x0d\x0a\xff\x00", b"LVF\x09\x0d\x0a\xff\x00",
                   b"EVF2\x0d\x0a\x81\x00", b"LEF2\x0d\x0a\x81\x00")


def _ewf_header_ok(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError:
        return False
    return head in _EWF_SIGNATURES


EWF1_SIGNATURES = _EWF_SIGNATURES[:2]
EWF_SECTION = 76


class EwfChunkMap:
    """Where each chunk of an EWF version 1 image is stored, read from the segments' section
    headers and table sections (the layout libewf documents: a 13-byte file header, 76-byte
    section descriptors naming the next one; a table section holds a 24-byte header - entry
    count, base offset - then one 32-bit entry per chunk, its top bit the compressed flag).

    ``check(offset, n)`` checks every chunk the range touches that is not checked yet: an
    uncompressed chunk against its Adler-32 trailer, a compressed one by decompressing it
    (zlib verifies its own Adler-32) to the chunk's size. A chunk that fails raises
    ImageReadError naming the image, the chunk, its media bytes and the segment file. The
    entries are read from the segment files when needed, not held in memory."""

    def __init__(self, paths: Sequence[str], name: str):
        self.name = name
        self.key = image_key(paths) if paths else (name,)
        self.paths = list(paths)
        self.tables = []            # (first chunk, count, segment index, base, entries at)
        self.sections = []          # per segment: sorted [(start, end)] of its sections
        self.chunk_size = self.media_size = self.declared_chunks = None
        self.final = False
        self.problems: List[str] = []
        self.verified = set()
        self.corrupt: Dict[int, str] = CORRUPT_CHUNKS.setdefault(self.key, {})
        self._fhs: Dict[int, object] = {}
        self._lock = threading.Lock()
        first = 0
        for i, p in enumerate(self.paths):
            got = self._walk(i, p, first)
            if got is None:
                # a segment that cannot be walked: the chunks after it cannot be numbered
                self.paths = self.paths[:i]
                break
            first += got
        self.chunk_count = first
        if self.chunk_size is None:
            raise ValueError("%s: no volume section: not an EWF version 1 image" % name)

    def _walk(self, index, path, first) -> int:
        count = 0
        spans = []
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as fh:
                if fh.read(8) not in EWF1_SIGNATURES:
                    raise ValueError("%s is not an EWF version 1 segment" % os.path.basename(path))
                offset, seen = 13, set()
                while offset + EWF_SECTION <= size and offset not in seen and len(seen) < 1 << 20:
                    seen.add(offset)
                    fh.seek(offset)
                    desc = fh.read(EWF_SECTION)
                    kind = desc[:16].rstrip(b"\x00")
                    nxt, sec_size = struct.unpack_from("<QQ", desc, 16)
                    data_at = offset + EWF_SECTION
                    end = nxt if nxt > offset else offset + max(sec_size, EWF_SECTION)
                    spans.append((offset, min(end, size)))
                    if kind in (b"volume", b"disk", b"data") and self.chunk_size is None:
                        fh.seek(data_at)
                        vol = fh.read(24)
                        if len(vol) == 24:
                            chunks, spc, bps, sectors = struct.unpack_from("<IIIQ", vol, 4)
                            if spc and bps:
                                self.chunk_size = spc * bps
                                self.media_size = sectors * bps
                                self.declared_chunks = chunks
                    elif kind == b"table":
                        fh.seek(data_at)
                        head = fh.read(24)
                        if len(head) == 24:
                            n = struct.unpack_from("<I", head, 0)[0]
                            base = struct.unpack_from("<Q", head, 8)[0]
                            self.tables.append((first + count, n, index, base, data_at + 24))
                            count += n
                    if kind in (b"done", b"next"):
                        self.final = self.final or kind == b"done"
                        break
                    if nxt <= offset or nxt > size:
                        self.problems.append("%s: a section points outside the file"
                                             % os.path.basename(path))
                        break
                    offset = nxt
        except (OSError, ValueError) as exc:
            self.problems.append(str(exc))
            return None
        spans.sort()
        self.sections.append(spans)
        return count

    def _fh(self, index):
        fh = self._fhs.get(index)
        if fh is None:
            fh = self._fhs[index] = open(self.paths[index], "rb")
        return fh

    def locate(self, chunk):
        """(segment index, file offset, stored bytes at most, compressed) of a chunk, or None."""
        starts = [t[0] for t in self.tables]
        i = bisect.bisect_right(starts, chunk) - 1
        if i < 0:
            return None
        first, n, seg, base, ents_at = self.tables[i]
        if chunk >= first + n:
            return None
        k = chunk - first
        fh = self._fh(seg)
        fh.seek(ents_at + 4 * k)
        raw = fh.read(8 if k + 1 < n else 4)
        entry = struct.unpack_from("<I", raw, 0)[0]
        at = base + (entry & 0x7FFFFFFF)
        # the chunk ends where the next one starts, or at the end of the section holding it
        limit = None
        for s, e in self.sections[seg]:
            if s <= at < e:
                limit = e
                break
        if k + 1 < n and len(raw) == 8:
            nxt = base + (struct.unpack_from("<I", raw, 4)[0] & 0x7FFFFFFF)
            if nxt > at and (limit is None or nxt < limit):
                limit = nxt
        if limit is None:
            limit = at + self.chunk_size + 4
        return seg, at, limit - at, bool(entry & 0x80000000)

    def check(self, offset: int, n: int):
        if not self.chunk_size or n <= 0:
            return
        first = offset // self.chunk_size
        last = (offset + n - 1) // self.chunk_size
        for chunk in range(first, last + 1):
            if chunk in self.verified:
                continue
            with self._lock:
                if chunk in self.verified:
                    continue
                # a chunk recorded as corrupt is checked again all the same (the record is a
                # hint): a still-corrupt one is refused, a mended one is read
                why = self._verify(chunk)
                if why:
                    if self.corrupt.get(chunk) != why:
                        logger.warning("%s", why)
                    self.corrupt[chunk] = why
                    raise ImageReadError(why)
                self.corrupt.pop(chunk, None)
                self.verified.add(chunk)

    def _verify(self, chunk) -> Optional[str]:
        """None when the chunk checks (or is not in the segments held), else the message."""
        where = self.locate(chunk)
        if where is None:
            return None                       # in a missing segment: libewf refuses it itself
        seg, at, stored, compressed = where
        size = self.chunk_size
        if self.media_size is not None:
            size = max(0, min(size, self.media_size - chunk * self.chunk_size))
        start = chunk * self.chunk_size
        place = ("EWF chunk %d (media bytes %d-%d, 0x%x; stored in %s at byte %d)"
                 % (chunk, start, start + size - 1, start, os.path.basename(self.paths[seg]), at))
        fh = self._fh(seg)
        fh.seek(at)
        if compressed:
            data = fh.read(max(0, stored))
            try:
                d = zlib.decompressobj()
                out = d.decompress(data, size + 1)
                if not d.eof:
                    raise zlib.error("the compressed data ends early")
            except zlib.error as exc:
                return ("%s: %s is corrupt: it does not decompress (%s); its bytes are not used "
                        "(libewf would return the chunk zero-filled)" % (self.name, place, exc))
            if len(out) != size:
                return ("%s: %s is corrupt: it decompresses to %d bytes, not %d; its bytes are not "
                        "used" % (self.name, place, len(out), size))
            return None
        data = fh.read(size + 4)
        if len(data) != size + 4:
            return "%s: %s is cut short in its segment file" % (self.name, place)
        stored_sum = struct.unpack_from("<I", data, size)[0]
        got = zlib.adler32(data[:size]) & 0xFFFFFFFF
        if stored_sum != got:
            return ("%s: %s is corrupt: its Adler-32 checksum does not match (stored 0x%08x, the "
                    "data gives 0x%08x); its bytes are not used (libewf would return the chunk "
                    "zero-filled)" % (self.name, place, stored_sum, got))
        return None

    def verify_all(self, stop_after=None) -> Dict[int, str]:
        """Check every chunk the segments hold (a whole read of the image). {chunk: message}."""
        for chunk in range(self.chunk_count):
            if chunk in self.verified:
                continue
            why = self._verify(chunk)            # a recorded chunk is checked again too
            if why:
                self.corrupt[chunk] = why
            else:
                self.corrupt.pop(chunk, None)
                self.verified.add(chunk)
            if stop_after and len(self.corrupt) >= stop_after:
                break
        return dict(self.corrupt)

    def recheck_recorded(self) -> Dict[int, str]:
        """The chunks the record holds as corrupt, each read and checked again: those that
        still fail. {chunk: message}."""
        for chunk in sorted(self.corrupt):
            why = self._verify(chunk)
            if why:
                self.corrupt[chunk] = why
            else:
                self.corrupt.pop(chunk, None)
                self.verified.add(chunk)
        return dict(self.corrupt)

    def covered_bytes(self) -> int:
        return min(self.chunk_count * self.chunk_size, self.media_size or 0)

    def close(self):
        for fh in self._fhs.values():
            try:
                fh.close()
            except Exception:
                pass
        self._fhs = {}


def ewf_chunk_map(paths, name=None) -> Optional[EwfChunkMap]:
    """The chunk map of an EWF version 1 segment set, or None (Ex01, not EWF, unreadable)."""
    try:
        return EwfChunkMap(paths, name or os.path.basename(paths[0]))
    except Exception as exc:
        logger.debug("no EWF chunk map for %s: %s", paths[0] if paths else "?", exc)
        return None


def open_ewf(first_segment: str) -> LibyalStream:
    """An E01 / Ex01 image, all its segments, through pyewf.

    A set with a missing or damaged segment does not open in libewf. The segments before the
    first gap are then opened on their own - what they hold reads correctly, and every read
    past them fails in words naming the image - and the image is said to be incomplete in the
    log and in ``unreadable``. Each E01 chunk is checked as it is first read (EwfChunkMap)."""
    import pyewf
    name = os.path.basename(first_segment)
    segs = ewf_segments(first_segment)

    def attempt(paths):
        fobjs = [open(p, "rb") for p in paths]
        try:
            h = pyewf.handle()
            h.open_file_objects(fobjs)
            return h, fobjs
        except Exception:
            for f in fobjs:
                f.close()
            raise

    def finish(h, fobjs, opened, why=None):
        chunks = ewf_chunk_map(opened, name)
        stream = LibyalStream(h, name, h.get_media_size(), fobjs, kind="ewf", chunks=chunks)
        if chunks is None:
            stream.notes.append("the chunk checksums of %s are not checked by Crow-Eye (EWF "
                                "version 2 / Ex01, or no chunk table it can read): a corrupt "
                                "chunk may read as zeros (libewf's own reading applies)" % name)
        numbers = [ewf_segment_number(p) for p in segs]
        gap = numbers != list(range(numbers[0] or 1, (numbers[0] or 1) + len(numbers)))
        if chunks is not None and why is None and (not chunks.final or gap):
            why = ("%s; the segments held end at %s"
                   % ("a segment is missing from the set" if gap else
                      "the last segment is missing (no segment ends the set with a done section)",
                      os.path.basename(opened[-1])))
            logger.warning("%s: the EWF image is incomplete: %s", name, why)
        if why:
            stream.notes.append(why)
            covered = chunks.covered_bytes() if chunks is not None else 0
            if covered < stream.size:
                stream.unreadable.append((covered, stream.size, "missing_segments",
                                          "%s: media bytes %d-%d are in segments that are not "
                                          "there or cannot be read (%s)"
                                          % (name, covered, stream.size - 1, why)))
        return stream

    try:
        h, fobjs = attempt(segs)
        return finish(h, fobjs, segs)
    except Exception as exc:
        first_error = exc
    # the run of good segments from number 1, stopping at a gap or a damaged header
    prefix, expect = [], ewf_segment_number(segs[0]) or 1
    for p in segs:
        if ewf_segment_number(p) != expect or not _ewf_header_ok(p):
            break
        prefix.append(p)
        expect += 1
    if prefix and prefix != segs:
        try:
            h, fobjs = attempt(prefix)
            why = ("segments %s to %s open; the set does not open whole (%s), so data past "
                   "%s cannot be read" % (os.path.basename(prefix[0]), os.path.basename(prefix[-1]),
                                         short_error(first_error), os.path.basename(prefix[-1])))
            logger.warning("%s: the EWF image is incomplete or damaged: %s", name, why)
            return finish(h, fobjs, prefix, why)
        except Exception as exc:
            logger.warning("%s: the readable segments did not open either: %s", name, short_error(exc))
    raise ImageReadError("%s: the EWF image could not be opened: %s" % (name, short_error(first_error)))


def open_vhd(path: str) -> LibyalStream:
    """A VHD (fixed, dynamic, differencing) or VHDX image through pyvhdi."""
    import pyvhdi
    name = os.path.basename(path)
    fh = open(path, "rb")
    files, extra = [fh], []
    try:
        h = pyvhdi.file()
        h.open_file_object(fh)
        # A differencing disk reads through its parent, which sits beside it.
        try:
            parent_name = h.get_parent_filename()
        except Exception:
            parent_name = None
        if parent_name:
            base = parent_name.replace("\\", "/").split("/")[-1]
            parent_path = os.path.join(os.path.dirname(os.path.abspath(path)), base)
            if not os.path.exists(parent_path):
                raise ImageReadError("%s: a differencing disk whose parent %s is not beside it"
                                     % (name, base))
            parent = open_vhd(parent_path)
            h.set_parent(parent.handle)
            extra.append(parent)
        return LibyalStream(h, name, h.get_media_size(), files, kind="vhd", extra=extra)
    except ImageReadError:
        for f in files:
            f.close()
        raise
    except Exception as exc:
        for f in files:
            f.close()
        raise ImageReadError("%s: the virtual disk could not be opened: %s"
                             % (name, short_error(exc))) from None


def open_vmdk(path: str) -> LibyalStream:
    """A VMDK (descriptor with extents, or a monolithic sparse file) through pyvmdk."""
    import pyvmdk
    name = os.path.basename(path)
    folder = os.path.dirname(os.path.abspath(path))
    fh = open(path, "rb")
    files = [fh]
    try:
        h = pyvmdk.handle()
        h.open_file_object(fh)
        extents = []
        for desc in h.extent_descriptors:
            fname = getattr(desc, "filename", None)
            if not fname:
                continue
            base = fname.replace("\\", "/").split("/")[-1]
            p = os.path.join(folder, base)
            if not os.path.exists(p):
                raise ImageReadError("%s: its extent %s is not beside it" % (name, base))
            ef = open(p, "rb")
            files.append(ef)
            extents.append(ef)
        h.open_extent_data_files_as_file_objects(extents)
        return LibyalStream(h, name, h.get_media_size(), files, kind="vmdk")
    except ImageReadError:
        for f in files:
            f.close()
        raise
    except Exception as exc:
        for f in files:
            f.close()
        raise ImageReadError("%s: the VMDK could not be opened: %s" % (name, short_error(exc))) from None


def split_raw_segments(path: str) -> List[str]:
    """The pieces of a split raw image named like ``path`` (disk.001, disk.002 ...), or
    ``[path]`` for a single file."""
    folder = os.path.dirname(os.path.abspath(path))
    base, ext = os.path.splitext(os.path.basename(path))
    if re.match(r"^\.\d{2,3}$", ext):
        pattern = os.path.join(folder, glob.escape(base) + "." + "[0-9]" * (len(ext) - 1))
        found = sorted(glob.glob(pattern))
        if len(found) > 1:
            return found
    return [path]


def _piece_number(path) -> Optional[int]:
    m = re.search(r"\.(\d{2,3})$", str(path))
    return int(m.group(1)) if m else None


def _first_piece_number(paths) -> int:
    """The number a split set starts at: 0 when a .000 piece is there, else 1."""
    for p in paths:
        if _piece_number(p) == 0:
            return 0
    return 1


def open_raw(source) -> ImageStream:
    """A raw image: one file, or split pieces (a list, or found beside a .001).

    Pieces numbered with a gap (.001 and .003 without .002) are not run together - that would
    move every byte after the gap. When the pieces before the last are all one size (as every
    splitter writes them), the missing ones are holes of that size at their places, and a read
    of them raises naming the piece; otherwise only the pieces before the gap are read."""
    if isinstance(source, (list, tuple)):
        paths = [str(p) for p in source]
        if len(paths) == 1:
            paths = split_raw_segments(paths[0])
    else:
        paths = split_raw_segments(str(source))
    numbers = [_piece_number(p) for p in paths]
    first = _first_piece_number(paths)
    if len(paths) == 1:
        stream = FileStream(paths[0])
        if numbers[0] is not None and numbers[0] > first and \
                re.match(r"^\.\d{3}$", os.path.splitext(paths[0])[1]):
            logger.warning("%s: a piece of a split image on its own: the pieces before it are "
                           "missing, so it is not the start of the disk", stream.name)
            stream.unreadable.append((0, 0, "missing_segments",
                                      "the pieces before %s are missing" % stream.name))
        return stream
    if None in numbers or (numbers[0] == first and
                           numbers == list(range(numbers[0], numbers[0] + len(numbers)))):
        return ConcatStream(paths)
    order = sorted(zip(numbers, paths))
    sizes = [os.path.getsize(p) for _n, p in order]
    name = os.path.basename(order[0][1])
    base, ext = os.path.splitext(order[0][1])
    width = len(ext) - 1
    # pieces missing from the start (disk.001 when given .002 on) as well as inside the run
    start = min(first, order[0][0])
    missing = sorted(set(range(start, order[-1][0] + 1)) - set(numbers))
    # A missing piece's size is guessed only when every present piece before the last is one
    # size AND the run starts no later than the second piece (the size then follows from the
    # pieces around the gap). Otherwise no hole is sized by guess: the stream is no longer than
    # the pieces given, and the set is flagged.
    if len(set(sizes[:-1])) == 1 and order[0][0] <= first + 1:
        piece = sizes[0]
        have = dict(order)
        pieces = []
        for k in range(start, order[-1][0] + 1):
            label = os.path.basename("%s.%0*d" % (base, width, k))
            pieces.append((have.get(k), None if k in have else piece, label))
        stream = ConcatStream([p for _n, p in order], name=name, pieces=pieces)
    elif missing[0] < order[0][0]:
        # the first piece is missing and the others cannot be placed: nothing is at offset 0
        stream = ConcatStream([p for _n, p in order], name=name)
        stream.unreadable.append((0, stream.size, "missing_segments",
                                  "the pieces before %s are missing, so no byte of it can be "
                                  "placed on the disk" % name))
    else:
        upto = [p for (n, p) in order if n < missing[0]]
        stream = ConcatStream(upto, name=name)
        stream.unreadable.append((stream.size, stream.size, "missing_segments",
                                  "the pieces after the gap cannot be placed"))
    logger.warning("%s: the split image is missing piece(s) %s; their bytes cannot be read",
                   name, ", ".join("%0*d" % (width, k) for k in missing))
    return stream


def sniff_container(path: str) -> str:
    """'ewf', 'vhd', 'vmdk' or 'raw', by content (the extension decides only a raw file)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(2048)
            if head[:8] in _EWF_SIGNATURES:
                return "ewf"
            if head.startswith(b"vhdxfile") or head.startswith(b"conectix"):
                return "vhd"
            if head.startswith(b"KDMV") or b"# Disk DescriptorFile" in head:
                return "vmdk"
            fh.seek(0, io.SEEK_END)
            if fh.tell() >= 512:
                fh.seek(-512, io.SEEK_END)
                if fh.read(8) == b"conectix":
                    return "vhd"
    except OSError:
        pass
    return "raw"


def open_image(source) -> ImageStream:
    """Any supported disk image, by what it is. Raises naming the image when it cannot open."""
    first = source[0] if isinstance(source, (list, tuple)) else source
    kind = sniff_container(str(first))
    if kind == "ewf":
        return open_ewf(str(first))
    if kind == "vhd":
        return open_vhd(str(first))
    if kind == "vmdk":
        return open_vmdk(str(first))
    return open_raw(source)

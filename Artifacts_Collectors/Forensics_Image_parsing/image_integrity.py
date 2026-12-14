"""What can be said about an image's integrity before any of it is parsed.

``check_image`` is cheap - it reads section headers, not the media - and runs
for every image:

  stored hashes     the MD5 / SHA-1 an E01 carries in its ``hash`` and
                    ``digest`` sections, written by the acquisition tool
  completeness      whether the last segment is marked final (``done``) and
                    whether the chunks the segments hold cover the media size
                    the image declares. An acquisition stopped part-way can
                    still end in ``done``: the image opens, the first gigabytes
                    parse, and everything past them reads as nothing.
  the files         every segment's path, size and times, so the record says
                    which bytes were examined
  acquisition       the case number, examiner, description and dates the
                    acquisition tool wrote into the EWF header (pyewf)

  chunks            whether every chunk's stored checksum (Adler-32) holds. libewf
                    returns a chunk whose checksum fails zero-filled, so Crow-Eye
                    checks them itself (disk_streams.EwfChunkMap): every chunk
                    for an image up to VERIFY_ALL_LIMIT bytes, and for a larger
                    one the chunks already met by a read in this process (each
                    read checks the chunks it touches); "chunks_checked" says which

``recompute_ewf_hashes`` reads the whole media stream and compares it with the
stored hashes. That is hours for a large disk, so it is never run implicitly.

No AGPL code: the section headers of an EWF segment are walked
here - their layout is fixed by the EWF format (libewf documentation: a 13-byte
file header, then 76-byte section descriptors, each naming the next) - and the
media, the stored hashes and the header values are read by pyewf (libewf,
LGPL-3.0). hash = MD5[16] + unknown[16] + checksum; digest = MD5[16] +
SHA-1[20] + pad.
"""
import hashlib
import os
import struct

try:
    from utils.custody import file_times
except Exception:                                   # standalone use
    def file_times(path):
        try:
            st = os.stat(path)
            return {"size": st.st_size}
        except OSError as e:
            return {"error": str(e)}

try:
    from .disk_streams import ewf_segments, ewf_segment_number, short_error, ewf_chunk_map
    from .disk_streams import VERIFY_ALL_LIMIT
except ImportError:                                 # loaded by bare name
    from disk_streams import ewf_segments, ewf_segment_number, short_error, ewf_chunk_map
    from disk_streams import VERIFY_ALL_LIMIT

# Images up to VERIFY_ALL_LIMIT bytes have every chunk's checksum checked by check_ewf (a read
# of the whole image: seconds at that size). For a larger one, or one whose chunks Crow-Eye
# cannot check (Ex01), the record says so: chunks_verified False, a warning worded "not
# checked", and complete None - the chunks' soundness is not known, so it is not a clean bill.
NOT_CHECKED = ("chunks not checked: %s; a corrupt chunk among them would read as zeros "
               "(libewf zero-fills it)")

EWF_EXTENSIONS = (".e01", ".ex01", ".s01", ".l01", ".lx01")

EWF1_SIGNATURES = (b"EVF\x09\x0d\x0a\xff\x00", b"LVF\x09\x0d\x0a\xff\x00")
EWF2_SIGNATURES = (b"EVF2\x0d\x0a\x81\x00", b"LEF2\x0d\x0a\x81\x00")
SECTION_DESCRIPTOR = 76
MAX_SECTIONS = 1 << 20


def _is_ewf(path):
    return os.path.splitext(path)[1].lower() in EWF_EXTENSIONS


def _hex_or_none(raw):
    if not raw or not raw.strip(b"\x00"):
        return None                     # an all-zero field means "not recorded"
    return raw.hex()


class _Segment:
    """One EWF (version 1) segment file's sections, walked by their descriptors."""

    def __init__(self, path):
        self.path = path
        self.number = None
        self.sections = []          # (type, data offset, data size)
        self.chunk_count = 0
        self.final = False
        self.volume = None          # (chunks, sectors per chunk, bytes per sector, sectors)
        self.hashes = {}
        self.problem = None

    def walk(self):
        try:
            size = os.path.getsize(self.path)
            with open(self.path, "rb") as fh:
                head = fh.read(13)
                if head[:8] in EWF2_SIGNATURES:
                    self.problem = "EWF version 2 (Ex01): its sections are read by pyewf only"
                    return self
                if head[:8] not in EWF1_SIGNATURES:
                    self.problem = "%s: not an EWF segment (bad signature)" % os.path.basename(self.path)
                    return self
                self.number = struct.unpack_from("<H", head, 9)[0]
                offset, seen = 13, set()
                while offset + SECTION_DESCRIPTOR <= size and len(seen) < MAX_SECTIONS:
                    if offset in seen:
                        self.problem = "%s: its section chain loops" % os.path.basename(self.path)
                        break
                    seen.add(offset)
                    fh.seek(offset)
                    desc = fh.read(SECTION_DESCRIPTOR)
                    kind = desc[:16].rstrip(b"\x00")
                    nxt, sec_size = struct.unpack_from("<QQ", desc, 16)
                    data_at = offset + SECTION_DESCRIPTOR
                    self.sections.append((kind, data_at, max(0, sec_size - SECTION_DESCRIPTOR)))
                    if kind in (b"volume", b"disk", b"data") and self.volume is None:
                        fh.seek(data_at)
                        vol = fh.read(24)
                        if len(vol) == 24:
                            chunks, spc, bps, sectors = struct.unpack_from("<IIIQ", vol, 4)
                            self.volume = (chunks, spc, bps, sectors)
                    elif kind == b"table":
                        fh.seek(data_at)
                        n = fh.read(4)
                        if len(n) == 4:
                            self.chunk_count += struct.unpack("<I", n)[0]
                    elif kind in (b"hash", b"digest"):
                        fh.seek(data_at)
                        data = fh.read(36)
                        md5 = _hex_or_none(data[:16])
                        if md5:
                            self.hashes["md5"] = md5
                        if kind == b"digest":
                            sha1 = _hex_or_none(data[16:36])
                            if sha1:
                                self.hashes["sha1"] = sha1
                    if kind in (b"done", b"next"):
                        self.final = kind == b"done"
                        break
                    if nxt <= offset or nxt > size:
                        self.problem = ("%s: a section points outside the file (the segment is "
                                        "truncated or damaged)" % os.path.basename(self.path))
                        break
                    offset = nxt
                else:
                    if not self.final and self.problem is None:
                        self.problem = ("%s: the segment ends without a next or done section "
                                        "(truncated)" % os.path.basename(self.path))
        except OSError as e:
            self.problem = "%s: %s" % (os.path.basename(self.path), e)
        return self


def _pyewf_facts(paths):
    """(media size, {md5, sha1}, header values) through pyewf, or an error text."""
    try:
        import pyewf
    except Exception as e:
        return None, {}, {}, "pyewf is not available: %s" % e
    fobjs = []
    try:
        fobjs = [open(p, "rb") for p in paths]
        h = pyewf.handle()
        h.open_file_objects(fobjs)
        try:
            size = h.get_media_size()
            hashes = {}
            for k, v in (h.get_hash_values() or {}).items():
                if v and k.lower() in ("md5", "sha1"):
                    hashes[k.lower()] = v.lower()
            try:
                header = {k: v for k, v in (h.get_header_values() or {}).items() if v}
            except Exception:
                header = {}
            return size, hashes, header, None
        finally:
            h.close()
    except Exception as e:
        return None, {}, {}, short_error(e)
    finally:
        for fh in fobjs:
            try:
                fh.close()
            except Exception:
                pass


def check_ewf(first_segment):
    """Integrity facts for an EWF image. Never raises; problems are listed."""
    out = {"format": "EWF", "segments": [], "stored_hashes": {}, "complete": None,
           "declared_bytes": None, "covered_bytes": None, "coverage": None,
           "problems": []}
    try:
        paths = ewf_segments(first_segment) or [first_segment]
        for p in paths:
            entry = {"path": p}
            entry.update(file_times(p))
            out["segments"].append(entry)
        segments = [_Segment(p).walk() for p in paths]
        ewf2 = any(s.problem and s.problem.startswith("EWF version 2") for s in segments)
        size, lib_hashes, header, lib_error = _pyewf_facts(paths)
        if header:
            out["acquisition"] = header
        if ewf2:
            # Ex01: the set opens whole or it does not (libewf); its chunks are not checked here
            out["declared_bytes"] = size
            out["stored_hashes"] = lib_hashes
            out["segments_complete"] = lib_error is None
            out["complete"] = None if lib_error is None else False
            out["chunks_verified"] = False
            out.setdefault("warnings", []).append(NOT_CHECKED % (
                "Crow-Eye does not read the chunk table of an EWF version 2 (Ex01) image"))
            if lib_error:
                out["problems"].append("could not read the image structure: %s" % lib_error)
            elif not lib_hashes:
                out["problems"].append("image_no_stored_hash")
            return out
        volume = next((s.volume for s in segments if s.volume), None)
        if volume is None:
            raise ValueError("no volume section in %s" % os.path.basename(paths[0]))
        declared_chunks, spc, bps, sectors = volume
        chunk = spc * bps
        declared = sectors * bps
        readable = [s for s in segments if s.problem is None or s.final]
        covered_chunks = sum(s.chunk_count for s in readable)
        out["declared_bytes"] = declared
        out["covered_bytes"] = min(covered_chunks * chunk, declared)
        out["coverage"] = round(out["covered_bytes"] / float(declared), 6) if declared else None
        for s in segments:
            out["stored_hashes"].update(s.hashes)
        if not out["stored_hashes"] and lib_hashes:
            out["stored_hashes"] = dict(lib_hashes)
        final = any(s.final for s in segments)
        numbers = [ewf_segment_number(p) for p in paths]
        gap = numbers != list(range(1, len(numbers) + 1))
        damaged = [s.problem for s in segments if s.problem]
        out["complete"] = bool(final and not gap and not damaged and covered_chunks >= declared_chunks)
        if not final or gap:
            out["problems"].append("missing_segments")
        if covered_chunks < declared_chunks:
            out["problems"].append("image_incomplete")
        corrupt = {}
        limit = _verify_limit()
        chunks = ewf_chunk_map(paths)
        out["segments_complete"] = out["complete"]
        if chunks is not None:
            try:
                if declared and declared <= limit:
                    corrupt = chunks.verify_all()
                    out["chunks_checked"] = "all"
                    out["chunks_verified"] = True
                else:
                    corrupt = chunks.recheck_recorded()
                    out["chunks_checked"] = "those read so far"
                    out["chunks_verified"] = False
                    out.setdefault("warnings", []).append(NOT_CHECKED % (
                        "the image (%d bytes) is larger than the %d bytes up to which every "
                        "chunk is checked before the parse; %d of %d chunks were checked as "
                        "they were read" % (declared, limit, len(chunks.verified),
                                            chunks.chunk_count)))
            finally:
                chunks.close()
        else:
            out["chunks_verified"] = False
            out.setdefault("warnings", []).append(NOT_CHECKED % (
                "Crow-Eye could not read the image's chunk table"))
        if out["chunks_verified"] is False and out["complete"]:
            out["complete"] = None          # segments whole, chunks not known sound
        if corrupt:
            out["complete"] = False
            out["corrupt_chunks"] = {str(k): corrupt[k] for k in sorted(corrupt)}
        if damaged or corrupt:
            out["problems"].append("image_corrupted")
        if damaged:
            out["damaged_segments"] = damaged
        if not out["stored_hashes"]:
            out["problems"].append("image_no_stored_hash")
    except Exception as e:
        out["problems"].append("could not read the image structure: %s" % e)
    return out


def _verify_limit():
    """VERIFY_ALL_LIMIT as set now: this module's (which a caller may lower) or disk_streams'."""
    return VERIFY_ALL_LIMIT


def check_image(paths):
    """Integrity facts for any image; only EWF carries stored hashes."""
    paths = [p for p in (paths or []) if p]
    if not paths:
        return {"format": None, "segments": [], "problems": ["no image given"]}
    if _is_ewf(paths[0]):
        return check_ewf(paths[0])
    out = {"format": os.path.splitext(paths[0])[1].lstrip(".").upper() or "RAW",
           "segments": [], "stored_hashes": {}, "complete": None, "problems": []}
    for p in paths:
        entry = {"path": p}
        entry.update(file_times(p))
        out["segments"].append(entry)
    return out


def recompute_ewf_hashes(first_segment, progress=None, block=8 * 1024 * 1024):
    """Read the whole media stream: MD5 + SHA-1, compared with the stored ones.

    ``progress(done_bytes, total_bytes)`` is called per block and may return
    True to stop. Hours for a large disk - only on request. Raises, naming the
    image, when the media cannot be read whole.
    """
    import pyewf
    name = os.path.basename(first_segment)
    facts = check_ewf(first_segment)
    paths = ewf_segments(first_segment) or [first_segment]
    handles = [open(p, "rb") for p in paths]
    md5, sha1, done = hashlib.md5(), hashlib.sha1(), 0
    try:
        ewf = pyewf.handle()
        try:
            ewf.open_file_objects(handles)
        except Exception as e:
            raise IOError("%s: the EWF image does not open whole, so its media cannot be "
                          "hashed: %s" % (name, short_error(e))) from None
        try:
            total = ewf.get_media_size()
            while done < total:
                want = min(block, total - done)
                try:
                    data = ewf.read_buffer_at_offset(want, done)
                except Exception as e:
                    raise IOError("%s: the media cannot be read at byte %d: %s"
                                  % (name, done, short_error(e))) from None
                if not data:
                    break
                md5.update(data)
                sha1.update(data)
                done += len(data)
                if progress and progress(done, total):
                    return {"stopped": True, "read_bytes": done}
        finally:
            ewf.close()
    finally:
        for fh in handles:
            fh.close()
    got = {"md5": md5.hexdigest(), "sha1": sha1.hexdigest()}
    stored = facts.get("stored_hashes", {})
    return {
        "read_bytes": done,
        "computed": got,
        "stored": stored,
        "matches": {k: got[k] == v for k, v in stored.items()} or None,
    }

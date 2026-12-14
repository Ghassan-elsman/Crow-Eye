"""A Prefetch file's bytes past its NTFS valid data length (round IMGFIX, 0.2.47).

NTFS keeps, for a non-resident file, its size and its valid data length (the
"initialized size"): the bytes from the valid data length up to the size were
never written as far as the volume is concerned, and every reader - Windows
and the image readers - hands back zeros there. That is the volume's answer,
and the collected copy keeps it.

On a real Windows 10 image a Prefetch file (CMD.EXE-4A81B364.pf, 3082 bytes)
had a valid data length of 0: the copy is 3082 zeros and the Prefetch parse
fails ("Invalid signature: 00000000"), while the file's own clusters still hold
the Prefetch file the service wrote. Such a file is recovered, and flagged.

What happens, for Prefetch only:

  * at extraction (the image is open), when a collected Prefetch file's valid
    data length is short of its size and its copy does not parse - a new copy
    or one already in the case (a duplicate) - the file's own clusters from
    the valid data length up to its size are read through the image
    (read-only; the file's own runs, never past its size, never a sparse or
    unmapped range, never a run outside the volume), joined to the copy's
    bytes before it, and checked: they must parse as a Prefetch file whose
    header names the executable AND the hash of the file's name
    (NAME-HASH.pf, a name-conflict copy NAME-HASH_<n>.pf). Bytes that pass are
    kept outside the collected evidence, in
    Target_Artifacts/recovered_beyond_valid_length/, under a name of their own
    per copy (no parser takes it for a collected file), with a custody line
    (the file, its size, its valid data length, the SHA-256 of the bytes).
    Anything else is not recovered, and a custody line says why;
  * at parse, when that copy fails to parse, the Prefetch parser reads the
    kept bytes instead and stores the row with
    prefetch_data.recovered_beyond_valid_length = 1 - or says the flagged row
    was already in the case; the parse status and the parse's custody record
    name the file either way.

The copy itself is never changed. Registry hives, event logs and the SRUM
database never come here: past their valid data length lie other files' old
clusters (the real image's SAM tail is INF text), which would be stored as
their records.

Standard library and the engine's own NTFS helpers (utils/ntfs_runs).
"""

import hashlib
import json
import logging
import os
import re
import struct

logger = logging.getLogger(__name__)

PHRASE = "valid data length"
STORE_DIR = "recovered_beyond_valid_length"
SUFFIX = ".recovered"
# NAME-HASH.pf, and the name-conflict copy NAME-HASH_<n>.pf a collector makes
# when two files of that name meet in one case folder.
_PF_NAME = re.compile(r"^(?P<exe>.+)-(?P<hash>[0-9A-Fa-f]{8})(?:_\d+)?\.pf$", re.I)
# The Prefetch header holds the executable name in 60 bytes of UTF-16: 29
# characters at most, so a longer name is cut there.
_HEADER_NAME_CHARS = 29

# $DATA attribute flags: compressed, encrypted - a compressed or encrypted
# file's clusters are not its bytes; its tail is not read.
_FLAG_COMPRESSED = 0x0001
_FLAG_ENCRYPTED = 0x4000


class NotRecovered(Exception):
    """Why the bytes past a file's valid data length were not taken."""


def _ntfs_runs():
    try:
        from utils import ntfs_runs
    except ImportError:            # imported by bare name (the parser folder on sys.path)
        import sys
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from utils import ntfs_runs
    return ntfs_runs


# ------------------------------------------------------------------ the volume
def file_extent_facts(accessor, path):
    """{size, valid_length, read_tail(start) -> bytes} for a non-resident,
    uncompressed file of an NTFS volume opened by `accessor`
    (Forensics_Image_parsing.file_system_accessor.FileSystemAccessor), read
    from its own MFT record; None for anything else (a resident file, another
    file system, a record the reader cannot place). Reads only.

    read_tail raises NotRecovered when part of the range is sparse, not mapped
    by the record's runs, or outside the volume: a run before cluster 0 or past
    the volume's last cluster (the volume's cluster count from its own boot
    sector, not the partition table's extent) is never read."""
    fs = getattr(accessor, "fs_info", None)
    if fs is None or getattr(fs, "__type__", "") != "ntfs":
        return None
    stream = getattr(fs, "stream", None)
    if stream is None or not hasattr(stream, "read_at"):
        return None
    entry = fs.get(path)
    fe = getattr(entry, "_fe", None)
    if fe is None:
        return None
    rec_no = int(fe.file_reference) & 0xFFFFFFFFFFFF
    nr = _ntfs_runs()

    def read_at(offset, n):
        return stream.read_at(offset, n)

    boot = read_at(0, 512)
    if boot[3:11] != b"NTFS    ":
        return None
    bps = struct.unpack_from("<H", boot, 0x0B)[0]
    spc = boot[0x0D]
    spc = (1 << (256 - spc)) if spc > 0x80 else spc
    cluster = bps * spc
    if not cluster:
        return None
    total_clusters = struct.unpack_from("<Q", boot, 0x28)[0] // spc
    volume_bytes = total_clusters * cluster
    mft_lcn = struct.unpack_from("<Q", boot, 0x30)[0]
    cpr = struct.unpack_from("<b", boot, 0x40)[0]
    rec_size = (1 << -cpr) if cpr < 0 else cpr * cluster
    if not rec_size or not total_clusters:
        return None
    mft_map, _size, _alloc = nr.mft_layout(read_at, mft_lcn, cluster, rec_size)
    raw = nr.read_stream(read_at, mft_map, rec_no * rec_size, rec_size)
    if raw[:4] != b"FILE":
        return None
    usa_count = struct.unpack_from("<H", raw, 6)[0]
    rec, ok = nr.apply_fixups(raw, nr.fixup_stride(rec_size, usa_count))
    if not ok:
        return None
    if len(rec) >= 0x30 and struct.unpack_from("<I", rec, 0x2C)[0] not in (rec_no & 0xFFFFFFFF, 0):
        return None
    header, flags, runs = None, 0, []
    for a_type, off, a_len, non_res, name in nr._attributes(rec):
        if a_type != nr.ATTR_DATA or name:
            continue
        if not non_res:
            return None                      # resident: no clusters, no stale tail
        h = nr.nonresident_header(rec, off)
        runs.extend(nr.decode_runlist(rec[off:off + a_len], h["runlist_offset"], h["first_vcn"]))
        if h["first_vcn"] == 0:
            header = h
            flags = struct.unpack_from("<H", rec, off + 0x0C)[0]
    if header is None or flags & (_FLAG_COMPRESSED | _FLAG_ENCRYPTED):
        return None
    size, valid = header["data_size"], header["initialized_size"]
    runmap = nr.RunMap(runs, cluster)

    def read_tail(start):
        """The file's own clusters from `start` up to its size."""
        if start >= size:
            return b""
        for _vcn, lcn, count in runs:
            if lcn is not None and (lcn < 0 or lcn + count > total_clusters):
                raise NotRecovered("its data run at cluster %d (%d cluster(s)) lies outside the "
                                   "volume (clusters 0 to %d)" % (lcn, count, total_clusters - 1))
        out = bytearray()
        for disk_off, n in runmap.pieces(start, size - start):
            if disk_off is None:
                raise NotRecovered("part of it past the valid data length is sparse or not mapped")
            if disk_off < 0 or disk_off + n > volume_bytes:
                raise NotRecovered("part of it lies outside the volume")
            data = read_at(disk_off, n)
            if len(data) != n:
                raise NotRecovered("its clusters could not be read whole")
            out += data
        return bytes(out)

    return {"size": size, "valid_length": valid, "read_tail": read_tail, "record": rec_no}


# ------------------------------------------------------------------ Prefetch
def _prefetch_class():
    try:
        from Artifacts_Collectors.Prefetch_claw import PrefetchFile
    except ImportError:
        from Prefetch_claw import PrefetchFile
    return PrefetchFile


def name_parts(file_name):
    """(executable, hash) of NAME-HASH.pf / NAME-HASH_<n>.pf, or None."""
    m = _PF_NAME.match(os.path.basename(file_name or ""))
    return (m.group("exe"), m.group("hash")) if m else None


def check_prefetch(data, file_name):
    """The parsed PrefetchFile when `data` is a whole Prefetch file (signature,
    version, body all read) whose header names the executable and the hash of
    `file_name` (NAME-HASH.pf, or a name-conflict copy NAME-HASH_<n>.pf).
    Raises NotRecovered saying why not."""
    parts = name_parts(file_name)
    if parts is None:
        raise NotRecovered("its name is not NAME-HASH.pf, so there is nothing to check the bytes "
                           "against")
    exe, want_hash = parts
    if not data or not data.strip(b"\0"):
        raise NotRecovered("the bytes are all zeros")
    try:
        pf = _prefetch_class().from_bytes(bytes(data))
    except Exception as e:
        raise NotRecovered("the bytes do not parse as a Prefetch file (%s)" % e)
    if pf is None or getattr(pf, "parsing_error", False) or getattr(pf, "header", None) is None:
        raise NotRecovered("the bytes do not parse as a whole Prefetch file")
    try:
        got_hash = int(str(getattr(pf.header, "hash", "")), 16)
    except ValueError:
        got_hash = None
    if got_hash != int(want_hash, 16):
        raise NotRecovered("their header names hash %s, not the file name's %s"
                           % (getattr(pf.header, "hash", "?"), want_hash.upper()))
    got_exe = str(getattr(pf.header, "executable_filename", "") or "").strip().upper()
    exe = exe.upper()
    if not got_exe or not (got_exe == exe or (len(got_exe) >= _HEADER_NAME_CHARS
                                              and exe.startswith(got_exe))):
        raise NotRecovered("their header names the executable %s, not the file name's %s"
                           % (got_exe or "(none)", exe))
    return pf


def prefetch_parses(data, file_name=None):
    """check_prefetch's answer as the PrefetchFile or None."""
    try:
        return check_prefetch(data, file_name)
    except NotRecovered:
        return None


def _store(case_root):
    return os.path.join(case_root, "Target_Artifacts", STORE_DIR)


def _copy_key(copy_path, case_root):
    return os.path.normcase(os.path.relpath(os.path.abspath(copy_path), case_root)).replace("\\", "/")


def kept_path(copy_path, case_root):
    """Where the bytes recovered for this copy are kept: the copy's name and a
    digest of its place in the case, so two copies of one name (two images,
    two folders) never share - or overwrite - a kept file."""
    tag = hashlib.sha1(_copy_key(copy_path, case_root).encode("utf-8")).hexdigest()[:10]
    return os.path.join(_store(case_root), "%s.%s%s" % (os.path.basename(copy_path), tag, SUFFIX))


def note_kept(name, size, valid, sha256):
    """The extraction's custody sentence: the bytes are recovered and kept;
    whether a row is stored is the parse's to say."""
    return ("%s: size %d bytes, valid data length %d - the copy is zeros past its valid data "
            "length (the volume's view, kept unchanged); the file's own clusters past the valid "
            "data length were read from the image and parse as this Prefetch file: recovered "
            "bytes (offset 0 to the file's size) SHA-256 %s, kept outside the collected evidence "
            "for the Prefetch parser" % (name, size, valid, sha256))


def note_not_recovered(name, size, valid, why, sha256=None):
    return ("%s: size %d bytes, valid data length %d - the copy does not parse; %s%s: not "
            "recovered, no row" % (name, size, valid, why,
                                   (" (bytes past it: SHA-256 %s)" % sha256) if sha256 else ""))


def note_stored(name, size, valid, sha256):
    """The parse's sentence when it stored the row."""
    return ("%s: size %d bytes, valid data length %d - parsed from the bytes recovered past its "
            "valid data length (SHA-256 %s); the row is stored flagged "
            "recovered_beyond_valid_length = 1" % (name, size, valid, sha256))


def note_already(name, size, valid, sha256):
    """The parse's sentence when the flagged row was in the case already."""
    return ("%s: size %d bytes, valid data length %d - the bytes recovered past its valid data "
            "length (SHA-256 %s) give a row the case already holds (same file name and hash): "
            "already there, not added again" % (name, size, valid, sha256))


def _custody():
    try:
        from utils import custody
        return custody.active()
    except Exception:
        return None


def recover_prefetch(accessor, entry_path, copy_path, case_root, source=None):
    """At extraction: keep the recoverable bytes of one collected Prefetch copy
    (new, or the copy already in the case it duplicates; see the module doc).
    Returns the kept file's path, or None. Reads the image only; never writes
    the copy."""
    facts = file_extent_facts(accessor, entry_path)
    if not facts or facts["valid_length"] >= facts["size"]:
        return None
    size, valid = facts["size"], facts["valid_length"]
    with open(copy_path, "rb") as fh:
        copy = fh.read()
    name = os.path.basename(copy_path)
    if len(copy) != size or prefetch_parses(copy, name) is not None:
        return None                        # the copy parses (or is not the volume's view): nothing to do
    rec = _custody()

    def refuse(why, sha=None):
        text = note_not_recovered(name, size, valid, why, sha)
        logger.info(text)
        if rec is not None:
            rec.warn(text)
        return None

    if name_parts(name) is None:
        return refuse("its name is not NAME-HASH.pf, so there is nothing to check the bytes past "
                      "the valid data length against")
    try:
        tail = facts["read_tail"](valid)
    except NotRecovered as e:
        return refuse("the bytes past the valid data length were not read: %s" % e)
    data = copy[:valid] + tail
    sha = hashlib.sha256(data).hexdigest()
    try:
        check_prefetch(data, name)
    except NotRecovered as e:
        return refuse("the file's own clusters past the valid data length are not this Prefetch "
                      "file: %s" % e, sha)
    kept = kept_path(copy_path, case_root)
    os.makedirs(os.path.dirname(kept), exist_ok=True)
    with open(kept, "wb") as fh:
        fh.write(data)
    with open(copy_path, "rb") as fh:
        copy_sha = hashlib.sha256(fh.read()).hexdigest()
    meta = {"copy": _copy_key(copy_path, case_root), "copy_sha256": copy_sha,
            "source": source or entry_path, "size": size, "valid_length": valid, "sha256": sha,
            "mft_record": facts.get("record")}
    with open(kept + ".json", "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=1)
    text = note_kept(name, size, valid, sha)
    logger.info(text)
    if rec is not None:
        try:
            rec.add_source(source or entry_path, method="image extraction, past the valid data length",
                           times={"size": size}, hash_source=False, source_sha256=sha, note=text,
                           extra={"kept_at": kept, "valid_length": valid})
        except Exception as e:
            logger.debug("custody line for %s not recorded: %s", name, e)
    return kept


def _case_root_of(path):
    p = os.path.dirname(os.path.abspath(path))
    while True:
        if os.path.basename(p).lower() == "live_acquisition":
            return os.path.dirname(p)
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent


def recovered_for(copy_path, case_root=None):
    """At parse: (bytes, meta) kept for this collected copy at extraction, or
    None. Only for the same, unchanged copy, and only bytes whose SHA-256 is
    the one recorded."""
    case_root = case_root or _case_root_of(copy_path)
    if not case_root:
        return None
    kept = kept_path(copy_path, case_root)
    try:
        with open(kept + ".json", encoding="utf-8") as fh:
            meta = json.load(fh)
        if _copy_key(copy_path, case_root) != meta.get("copy", ""):
            return None
        with open(copy_path, "rb") as fh:
            if hashlib.sha256(fh.read()).hexdigest() != meta.get("copy_sha256"):
                return None
        with open(kept, "rb") as fh:
            data = fh.read()
    except (OSError, ValueError, TypeError):
        return None
    if hashlib.sha256(data).hexdigest() != meta.get("sha256"):
        return None
    meta["kept_at"] = kept
    return data, meta

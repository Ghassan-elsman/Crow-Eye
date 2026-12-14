"""
NTFS $Secure: which account owns each file, from the volume's own security
descriptors.

Every file record's $STANDARD_INFORMATION carries a security_id (offset 52,
already stored in mft_standard_info.security_id). The descriptor it names is
not in the record: NTFS keeps each distinct descriptor once, in the $Secure
metafile (record 9):

  $SDS  a named $DATA stream of entries, each a 20-byte header - hash (4),
        security_id (4), its own offset in the stream (8), length incl. the
        header (4) - then a self-relative SECURITY_DESCRIPTOR. Entries are
        16-byte aligned inside 256 KiB blocks, and each block is followed by
        a 256 KiB mirror copy of itself.
  $SII  an index keyed on security_id whose entries carry the same 20-byte
        header, i.e. where in $SDS that id's descriptor is. It is what
        Windows itself uses to look an id up ($INDEX_ROOT "$SII" plus the
        INDX blocks of $INDEX_ALLOCATION "$SII").

The owner is the descriptor's Owner SID. Ids are read from $SII first; a
$SDS-only copy (a collected "$Secure_$SDS" file, as KAPE names it) is
scanned entry by entry instead - its headers carry the ids too. Every
descriptor's hash is recomputed and compared with the stored one, so a
misread offset is refused rather than decoded into a plausible wrong SID.

Pure: bytes in, dicts out. ASCII only (parsers print to cp1252 consoles).
"""

import struct
from typing import Callable, Dict, Iterable, Optional, Tuple

SECURE_RECORD = 9
ATTR_DATA = 0x80
ATTR_INDEX_ROOT = 0x90
ATTR_INDEX_ALLOCATION = 0xA0
SDS_NAME = "$SDS"
SII_NAME = "$SII"
SDS_BLOCK = 0x40000                 # 256 KiB of entries, then its mirror
HEADER = struct.Struct("<IIQI")     # hash, security_id, offset, length
SE_SELF_RELATIVE = 0x8000

# Names a SID has on every Windows machine. Anything else is named by the
# case (live: the machine's own account database) or left as the SID.
WELL_KNOWN = {
    "S-1-1-0": "Everyone",
    "S-1-3-0": "CREATOR OWNER",
    "S-1-5-18": "NT AUTHORITY\\SYSTEM",
    "S-1-5-19": "NT AUTHORITY\\LOCAL SERVICE",
    "S-1-5-20": "NT AUTHORITY\\NETWORK SERVICE",
    "S-1-5-32-544": "BUILTIN\\Administrators",
    "S-1-5-32-545": "BUILTIN\\Users",
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464":
        "NT SERVICE\\TrustedInstaller",
}


def sid_text(buf: bytes, off: int = 0) -> Optional[str]:
    """A binary SID at ``off`` as 'S-1-5-21-...', or None when it is not one."""
    if off < 0 or off + 8 > len(buf):
        return None
    rev, count = buf[off], buf[off + 1]
    if rev != 1 or count > 15 or off + 8 + 4 * count > len(buf):
        return None
    authority = int.from_bytes(buf[off + 2:off + 8], "big")
    subs = struct.unpack_from("<%dI" % count, buf, off + 8) if count else ()
    return "S-1-%d%s" % (authority, "".join("-%d" % s for s in subs))


def owner_of(sd: bytes) -> Optional[str]:
    """The Owner SID of a self-relative SECURITY_DESCRIPTOR, or None."""
    if len(sd) < 20 or sd[0] != 1:
        return None
    control, owner_off = struct.unpack_from("<HI", sd, 2)
    if not control & SE_SELF_RELATIVE or not owner_off:
        return None
    return sid_text(sd, owner_off)


def sd_hash(sd: bytes) -> int:
    """NTFS's descriptor hash: over each little-endian dword, rotate the hash
    left by 3 and add the dword (mod 2**32). Stored in both $SDS and $SII."""
    h = 0
    n = len(sd) // 4
    for (w,) in struct.iter_unpack("<I", sd[:n * 4]):
        h = (((h << 3) | (h >> 29)) + w) & 0xFFFFFFFF
    return h


def _entry_at(read: Callable[[int, int], bytes], size: int, offset: int, length: int,
              security_id: Optional[int] = None, want_hash: Optional[int] = None):
    """(owner SID, stored hash) of the $SDS entry at ``offset``, checked
    against its own header (and the index's id and hash when given); None
    when anything disagrees."""
    if offset < 0 or length < HEADER.size + 20 or offset + length > size:
        return None
    raw = read(offset, length)
    if len(raw) < length:
        return None
    h, sid_id, own_off, own_len = HEADER.unpack_from(raw, 0)
    if own_off != offset or own_len != length:
        return None
    if security_id is not None and sid_id != security_id:
        return None
    if want_hash is not None and h != want_hash:
        return None
    sd = raw[HEADER.size:length]
    if sd_hash(sd) != h:
        return None
    owner = owner_of(sd)
    return (owner, h) if owner else None


def scan_sds(read: Callable[[int, int], bytes], size: int) -> Dict[int, dict]:
    """Every entry of a $SDS stream, by security_id - for a $SDS with no
    $SII beside it. Reads only the primary half of each 512 KiB pair."""
    out: Dict[int, dict] = {}
    block = 0
    while block < size:
        data = read(block, min(SDS_BLOCK, size - block))
        pos = 0
        while pos + HEADER.size <= len(data):
            h, sec_id, off, length = HEADER.unpack_from(data, pos)
            if length < HEADER.size or off != block + pos or pos + length > len(data):
                break                                     # the rest of this block is unused
            sd = data[pos + HEADER.size:pos + length]
            if sd_hash(sd) == h:
                owner = owner_of(sd)
                if owner and sec_id not in out:
                    out[sec_id] = {"owner_sid": owner, "sds_offset": off, "hash": h,
                                   "source": "$SDS scan"}
            pos += (length + 15) & ~15
        block += 2 * SDS_BLOCK
    return out


def _index_entries(buf: bytes, start: int, end: int) -> Iterable[Tuple[int, int, int, int]]:
    """(security_id, hash, sds offset, length) of the $SII entries in one
    index node (``start`` = its first entry, ``end`` = its used end)."""
    pos = start
    end = min(end, len(buf))
    while pos + 16 <= end:
        data_off, data_len, _r, e_len, key_len, flags = struct.unpack_from("<HHIHHH", buf, pos)
        if e_len < 16 or pos + e_len > len(buf):
            return
        if flags & 2:                                   # the node's last (empty) entry
            return
        if key_len >= 4 and data_len >= HEADER.size and pos + data_off + HEADER.size <= len(buf):
            h, sec_id, off, length = HEADER.unpack_from(buf, pos + data_off)
            key_id = struct.unpack_from("<I", buf, pos + 16)[0]
            if key_id == sec_id:
                yield sec_id, h, off, length
        pos += e_len


def indx_fixups(blk: bytes, stride: int = 512) -> Optional[bytes]:
    """An INDX block with its update sequence undone, or None when a stride
    does not end with the sequence number (a torn block). An INDX header puts
    the array at 0x28 - utils.ntfs_runs.apply_fixups is written for FILE
    records, whose array starts at 0x30 or later, and refuses it."""
    if len(blk) < 0x28 or blk[:4] != b"INDX":
        return None
    usa_off, usa_count = struct.unpack_from("<HH", blk, 4)
    if usa_count < 2 or usa_off < 0x28 or usa_off + 2 * usa_count > len(blk):
        return None
    buf = bytearray(blk)
    usn = blk[usa_off:usa_off + 2]
    for i in range(1, usa_count):
        end = i * stride - 2
        if end + 2 > len(buf):
            break
        if bytes(buf[end:end + 2]) != usn:
            return None
        buf[end:end + 2] = blk[usa_off + 2 * i:usa_off + 2 * i + 2]
    return bytes(buf)


def sii_entries(root: Optional[bytes], alloc_read: Optional[Callable[[int, int], bytes]],
                alloc_size: int, fixups: Callable[[bytes], Optional[bytes]] = indx_fixups):
    """Every (security_id, hash, offset, length) the $SII index holds: its
    $INDEX_ROOT node, then every INDX block of $INDEX_ALLOCATION (``fixups``
    applies the update sequence and returns None for a block that fails)."""
    found = {}
    block_size = 4096
    if root and len(root) >= 0x20:
        block_size = struct.unpack_from("<I", root, 8)[0] or 4096
        first, used = struct.unpack_from("<II", root, 0x10)
        for e in _index_entries(root, 0x10 + first, 0x10 + used):
            found.setdefault(e[0], e)
    if alloc_read is not None and alloc_size > 0 and 512 <= block_size <= 65536:
        for at in range(0, alloc_size - block_size + 1, block_size):
            blk = alloc_read(at, block_size)
            if blk[:4] != b"INDX":
                continue
            blk = fixups(blk)
            if blk is None:
                continue
            first, used = struct.unpack_from("<II", blk, 0x18)
            for e in _index_entries(blk, 0x18 + first, 0x18 + used):
                found.setdefault(e[0], e)
    return list(found.values())


def owners(sds_read: Callable[[int, int], bytes], sds_size: int,
           sii: Optional[Iterable[Tuple[int, int, int, int]]] = None) -> Dict[int, dict]:
    """{security_id: {owner_sid, sds_offset, hash, source}}: through $SII
    when its entries are given (each checked against $SDS), else a scan of
    $SDS. An id whose entry does not check out is left out - never guessed."""
    if not sii:
        return scan_sds(sds_read, sds_size)
    out: Dict[int, dict] = {}
    for sec_id, h, off, length in sii:
        got = _entry_at(sds_read, sds_size, off, length, sec_id, h)
        if got:
            out[sec_id] = {"owner_sid": got[0], "sds_offset": off, "hash": got[1],
                           "source": "$SII"}
    return out


def account_name(sid: str, lookup: Optional[Callable[[str], Optional[str]]] = None) -> str:
    """The SID's account name: a well-known one, else ``lookup`` (live: the
    machine's own account database), else ''."""
    if sid in WELL_KNOWN:
        return WELL_KNOWN[sid]
    if lookup is not None:
        try:
            return lookup(sid) or ""
        except Exception:
            return ""
    return ""


def live_lookup(sid: str) -> Optional[str]:
    """DOMAIN\\name of a SID from the running machine's account database."""
    try:
        import win32security
        name, domain, _t = win32security.LookupAccountSid(
            None, win32security.ConvertStringSidToSid(sid))
        return "%s\\%s" % (domain, name) if domain else name
    except Exception:
        return None


# A collected copy of the stream, beside the $MFT it belongs to. KAPE writes
# `$Secure_$SDS`, and so does Crow-Claw (its MFT artifact collects
# `$Secure:$SDS` with the ':' made '_', raw, after the $MFT); a copy of the
# $Secure file may keep it as its `:$SDS` alternate stream.
# "$Secure~$SDS" is the Sentinel agent's raw-store name for the same stream
# (rawstore.safe_name makes ':' a '~').
SDS_FILE_NAMES = ("$Secure_$SDS", "$Secure$SDS", "$SDS", "$Secure:$SDS", "$Secure~$SDS")

# The share of a volume's security ids its $SDS must hold to be taken as that
# volume's: a copy from another volume (or one far older than the $MFT) names
# a different set, and its owners would be wrong, not missing.
SDS_MATCH_SHARE = 0.99


def sds_beside(mft_file_path: str) -> Optional[str]:
    """The collected $SDS that pairs with a collected $MFT, or None.

    Paired by name: `$MFT` with `$Secure_$SDS`, and a copy renamed on a clash
    with the same tail (`$MFT_1` with `$Secure_$SDS_1`, `$MFT_copy` with
    `$Secure_$SDS_copy`). An $MFT of another name (mft.bin) takes a plain
    name only when it is the only $MFT in its folder. Either way the caller
    still checks the ids (volume_ids_match): a name is a guess at the pair."""
    import os
    folder = os.path.dirname(os.path.abspath(mft_file_path))
    name = os.path.basename(mft_file_path)
    if name.upper().startswith("$MFT"):
        tail = name[4:]
        candidates = [n + tail for n in SDS_FILE_NAMES]
    else:
        try:
            mfts = [f for f in os.listdir(folder) if "MFT" in f.upper()
                    and not any(f.startswith(n) for n in SDS_FILE_NAMES)]
        except OSError:
            mfts = []
        if len(mfts) != 1:
            return None
        candidates = list(SDS_FILE_NAMES)
    for cand in candidates:
        path = os.path.join(folder, cand)
        try:
            if os.path.isfile(path) and os.path.getsize(path) > 0:
                return path
        except OSError:
            continue
    return None


def sds_size_in_mft(mft_file_path: str) -> Optional[int]:
    """The $SDS stream's size as the collected $MFT itself records it (record
    9's $DATA "$SDS": its data size, or its length when resident), or None
    when the record does not say. A copy of the stream that belongs to this
    volume has exactly this size."""
    try:
        from utils.ntfs_runs import (apply_fixups, attribute_stream, fixup_stride,
                                     record_size_from_header)
        with open(mft_file_path, "rb") as fh:
            size = record_size_from_header(fh.read(1024))
            fh.seek(SECURE_RECORD * size)
            raw = fh.read(size)
        if len(raw) < size or raw[:4] != b"FILE":
            return None
        usa_count = struct.unpack_from("<H", raw, 6)[0]
        rec, ok = apply_fixups(raw, fixup_stride(size, usa_count))
        if not ok:
            return None
        content, _runs, header = attribute_stream(rec, ATTR_DATA, SDS_NAME)
        if content is not None:
            return len(content)
        if header:
            return int(header["data_size"])
        # On a used volume $Secure has an attribute list and its $SDS sits in
        # an extension record (the list itself is non-resident, on the volume,
        # not in the $MFT file): find the record whose base is record 9.
        return _sds_size_in_extension(mft_file_path, size, struct.unpack_from("<H", raw, 0x10)[0])
    except Exception:
        return None


def _sds_size_in_extension(mft_file_path: str, size: int, base_seq: int) -> Optional[int]:
    from utils.ntfs_runs import apply_fixups, attribute_stream, fixup_stride
    want = SECURE_RECORD | (base_seq << 48)
    chunk = size * 4096
    with open(mft_file_path, "rb") as fh:
        while True:
            buf = fh.read(chunk)
            if not buf:
                return None
            for off in range(0, len(buf) - size + 1, size):
                if buf[off:off + 4] != b"FILE":
                    continue
                if struct.unpack_from("<Q", buf, off + 0x20)[0] != want:
                    continue
                raw = buf[off:off + size]
                usa_count = struct.unpack_from("<H", raw, 6)[0]
                rec, ok = apply_fixups(raw, fixup_stride(size, usa_count))
                if not ok:
                    continue
                content, _runs, header = attribute_stream(rec, ATTR_DATA, SDS_NAME)
                if content is not None:
                    return len(content)
                if header and header.get("first_vcn") == 0:
                    return int(header["data_size"])


def sds_belongs(mft_file_path: str, sds_path: str, owners: Dict[int, dict],
                volume_ids) -> Tuple[bool, str]:
    """Whether a collected $SDS is the one of the volume this $MFT came from:
    its size is the size the $MFT records for it (when the record says), and
    it holds the ids the volume's records use (volume_ids_match)."""
    import os
    expected = sds_size_in_mft(mft_file_path)
    try:
        actual = os.path.getsize(sds_path)
    except OSError as e:
        return False, "the $SDS cannot be read (%s)" % e
    if expected is not None and actual != expected:
        return False, ("the $SDS is %d bytes, and this $MFT records its volume's $SDS as %d: "
                       "it is another volume's, or copied at another time" % (actual, expected))
    return volume_ids_match(owners, volume_ids)


def volume_ids_match(owners: Dict[int, dict], volume_ids) -> Tuple[bool, str]:
    """Whether a $SDS's owners belong to the volume whose records use
    `volume_ids` (the distinct non-zero security_ids of its $MFT): at least
    SDS_MATCH_SHARE of them must be in it. (ok, sentence)."""
    ids = {int(i) for i in volume_ids if i}
    if not owners:
        return False, "the $SDS holds no readable descriptor"
    if not ids:
        return False, "the $MFT's records carry no security id to check the $SDS against"
    missing = len(ids - set(owners))
    share = 1.0 - missing / float(len(ids))
    if share < SDS_MATCH_SHARE:
        return False, ("the $SDS is not this volume's: %d of the %d security ids its "
                       "records use are not in it" % (missing, len(ids)))
    return True, "%d of %d security ids found" % (len(ids) - missing, len(ids))


def file_owners(sds_path: str) -> Dict[int, dict]:
    """{security_id: owner} of a collected $SDS file (scanned: a copy has no
    $SII beside it, and each entry's header carries its id)."""
    import os
    size = os.path.getsize(sds_path)
    with open(sds_path, "rb") as fh:
        def read(o, n):
            fh.seek(o)
            return fh.read(n)
        return scan_sds(read, size)

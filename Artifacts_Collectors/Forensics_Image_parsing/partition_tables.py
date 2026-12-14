"""
Partition tables, read without AGPL code.

MBR is Crow-Eye's own parser: four 16-byte entries at byte 446 of sector 0, and the logical
partitions of an extended partition as a chain of EBRs (each EBR's first entry is a logical
partition relative to that EBR, its second the link to the next EBR, relative to the start of
the extended partition). libvsmbr has no Linux wheel for the server image, and the format is
small enough to read here, as vss_reader reads VSS.

GPT: both copies of the table (the primary after sector 0, the backup at the disk's end) are
checked here - header CRC32 and entry-array CRC32 - and the entries (type GUID, first and last
LBA, name) are read from the copy that checks: the primary, or the backup when the primary does
not, said in a WARNING naming the image. A table neither copy of which checks lists no
partition. pyvsgpt (libvsgpt, LGPL-3.0) is the cross-check of the partitions' places when it
opens the disk; its type identifier is not used (pyvsgpt 20260911's get_type_identifier()
returns the entry's unique GUID, not its type).

Numbering is the old chain's, so a partition number stored by Sentinel across versions still
names the same partition: a GPT partition is its entry index + 1 (an empty entry leaves its
number unused); an MBR primary is its slot number (1-4), and an extended partition's logical
partitions are numbered on from the extended entry's slot, in chain order (the container itself
is not a partition). A number the old chain would have given twice (a primary in a slot after
the extended partition) is given the next free number instead. A damaged table is never a crash
or a hang: an EBR chain that loops, an entry that starts past the end of the disk or one listed
twice is refused in a WARNING naming the image, and the good partitions are still listed.
"""

import logging
import struct
import uuid
import zlib
from dataclasses import dataclass
from typing import List, Optional, Tuple

logger = logging.getLogger("image_parsing.partition_tables")

SECTOR = 512
EXTENDED_TYPES = (0x05, 0x0F, 0x85)
MAX_LOGICAL = 128

MBR_TYPE_NAMES = {
    0x01: "FAT12", 0x04: "FAT16", 0x06: "FAT16", 0x07: "NTFS/exFAT", 0x0B: "FAT32",
    0x0C: "FAT32 (LBA)", 0x0E: "FAT16 (LBA)", 0x11: "hidden FAT12", 0x12: "OEM/recovery",
    0x14: "hidden FAT16", 0x16: "hidden FAT16", 0x17: "hidden NTFS", 0x1B: "hidden FAT32",
    0x1C: "hidden FAT32", 0x1E: "hidden FAT16", 0x27: "Windows recovery", 0x42: "dynamic disk",
    0x82: "Linux swap", 0x83: "Linux", 0x8E: "Linux LVM", 0xA5: "FreeBSD", 0xA8: "Mac OS X",
    0xAF: "HFS+", 0xEF: "EFI system", 0xFD: "Linux RAID",
}

GPT_TYPE_NAMES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI system partition",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Microsoft reserved partition",
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Basic data partition",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Windows recovery environment",
    "5808c8aa-7e8f-42e0-85d2-e1e90434cfb3": "LDM metadata partition",
    "af9b60a0-1431-4f62-bc68-3311714a69ad": "LDM data partition",
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux filesystem",
    "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f": "Linux swap",
    "e6d6d379-f507-44c2-a23c-238f2a3df928": "Linux LVM",
    "48465300-0000-11aa-aa11-00306543ecac": "Apple HFS+",
    "7c3457ef-0000-11aa-aa11-00306543ecac": "Apple APFS",
}


@dataclass
class TableEntry:
    number: int
    offset: int                 # bytes from the start of the disk
    size: int                   # bytes
    scheme: str                 # "MBR" or "GPT"
    type_code: str              # "0x07" / a GPT type GUID
    name: Optional[str] = None  # the GPT entry's own name; MBR entries have none
    active: bool = False        # MBR boot indicator 0x80
    logical: bool = False       # inside an MBR extended partition

    @property
    def type_name(self) -> str:
        if self.scheme == "MBR":
            try:
                return MBR_TYPE_NAMES.get(int(self.type_code, 16), "type %s" % self.type_code)
            except ValueError:
                return self.type_code
        return GPT_TYPE_NAMES.get(self.type_code.lower(), self.type_code)


def _read(stream, offset: int, n: int) -> bytes:
    if hasattr(stream, "read_at"):
        return stream.read_at(offset, n)
    stream.seek(offset)
    return stream.read(n)


def _size(stream) -> int:
    size = getattr(stream, "size", None)
    if isinstance(size, int):
        return size
    here = stream.tell()
    stream.seek(0, 2)
    end = stream.tell()
    stream.seek(here)
    return end


def _name(stream, image_name: Optional[str]) -> str:
    return image_name or getattr(stream, "name", None) or "the image"


def _entries(sector: bytes):
    """The four 16-byte entries of an MBR or EBR: (boot, type, lba, count)."""
    out = []
    for i in range(4):
        e = sector[446 + 16 * i: 462 + 16 * i]
        out.append((e[0], e[4], struct.unpack_from("<I", e, 8)[0], struct.unpack_from("<I", e, 12)[0]))
    return out


def _is_mbr(sector: bytes) -> bool:
    if len(sector) < SECTOR or sector[510:512] != b"\x55\xaa":
        return False
    # A volume boot record (a volume imaged on its own) also ends in 55 AA: its OEM id or
    # BPB says what it is, and its "entries" are boot code.
    if sector[3:11] in (b"NTFS    ", b"EXFAT   ", b"-FVE-FS-") or sector[82:90] == b"FAT32   " \
            or sector[54:62] in (b"FAT16   ", b"FAT12   ", b"FAT     "):
        return False
    ents = _entries(sector)
    if any(boot not in (0x00, 0x80) for boot, _t, _l, _c in ents):
        return False
    return any(t != 0 and c != 0 for _b, t, _l, c in ents)


def read_partition_table(stream, image_name: Optional[str] = None) -> Tuple[Optional[str], List[TableEntry]]:
    """(scheme, partitions) of a disk stream: ("MBR" | "GPT", [TableEntry]) or (None, []) when
    the disk holds no partition table (a volume image, a wiped disk)."""
    name = _name(stream, image_name)
    disk = _size(stream)
    sector0 = _read(stream, 0, SECTOR)
    if len(sector0) < SECTOR:
        return None, []
    ents = _entries(sector0) if sector0[510:512] == b"\x55\xaa" else []
    protective = any(t == 0xEE for _b, t, _l, _c in ents)
    if protective or (not _is_mbr(sector0) and _has_gpt_header(stream)):
        parts = _read_gpt(stream, disk, name)
        if parts is not None:
            return "GPT", parts
        if protective:
            logger.warning("%s: sector 0 is a protective MBR but no GPT partition table could be "
                           "read after it; no partition is listed", name)
            return None, []
    if not _is_mbr(sector0):
        return None, []
    return "MBR", _read_mbr(stream, sector0, disk, name)


# ------------------------------------------------------------------------------------------
# MBR (in-house)
# ------------------------------------------------------------------------------------------

def _read_mbr(stream, sector0: bytes, disk: int, name: str) -> List[TableEntry]:
    out: List[TableEntry] = []
    seen_offsets = set()

    used = set()

    def add(offset, size, type_code, active, logical, where, number):
        if size <= 0:
            return
        if offset >= disk:
            logger.warning("%s: partition table %s (type 0x%02X) starts at byte %d, past the end of "
                           "the disk (%d bytes); the partition is not listed",
                           name, where, type_code, offset, disk)
            return
        if offset in seen_offsets:
            logger.warning("%s: partition table %s (type 0x%02X) starts at byte %d, where a "
                           "partition already listed starts; it is not listed twice",
                           name, where, type_code, offset)
            return
        if offset + size > disk:
            logger.warning("%s: partition table %s (type 0x%02X) at byte %d declares %d bytes, "
                           "past the end of the image (%d bytes): the image is truncated or the "
                           "table is wrong; what lies past the end cannot be read",
                           name, where, type_code, offset, size, disk)
        seen_offsets.add(offset)
        if number in used:
            number = max(used) + 1
            logger.info("%s: partition table %s would repeat a number; it is partition %d",
                        name, where, number)
        used.add(number)
        out.append(TableEntry(number=number, offset=offset, size=size, scheme="MBR",
                              type_code="0x%02X" % type_code, active=active, logical=logical))

    for slot, (boot, ptype, lba, count) in enumerate(_entries(sector0)):
        if ptype == 0 or count == 0:
            continue
        where = "entry %d" % (slot + 1)
        if ptype in EXTENDED_TYPES:
            ext_offset = lba * SECTOR
            if ext_offset >= disk:
                logger.warning("%s: partition table %s, an extended partition, starts at byte %d, "
                               "past the end of the disk (%d bytes); its logical partitions are "
                               "not listed", name, where, ext_offset, disk)
                continue
            _read_logical_chain(stream, lba, disk, name, add, slot + 1)
            continue
        add(lba * SECTOR, count * SECTOR, ptype, boot == 0x80, False, where, slot + 1)
    return out


def _read_logical_chain(stream, ext_lba: int, disk: int, name: str, add, first_number: int):
    """The logical partitions of the extended partition at ``ext_lba``: EBR by EBR, each EBR
    read once - a link back to one already read ends the chain."""
    visited = set()
    ebr_lba = ext_lba
    n = 0
    while True:
        if ebr_lba in visited:
            logger.warning("%s: the extended partition's chain of logical partition entries loops "
                           "back to the EBR at sector %d; the partition table is damaged, and the "
                           "%d logical partition(s) read before the loop are listed",
                           name, ebr_lba, n)
            return
        if n >= MAX_LOGICAL:
            logger.warning("%s: more than %d logical partitions in the extended partition; the "
                           "partition table is damaged, the rest are not listed", name, MAX_LOGICAL)
            return
        visited.add(ebr_lba)
        at = ebr_lba * SECTOR
        if at + SECTOR > disk:
            logger.warning("%s: the extended partition's EBR at byte %d lies past the end of the "
                           "disk; the logical partitions after it are not listed", name, at)
            return
        try:
            ebr = _read(stream, at, SECTOR)
        except Exception as exc:
            logger.warning("%s: the EBR at byte %d of the partition table cannot be read (%s); "
                           "the logical partitions after it are not listed", name, at, exc)
            return
        if len(ebr) < SECTOR or ebr[510:512] != b"\x55\xaa":
            if n == 0 or any(ebr[446:510]):
                logger.warning("%s: the EBR at byte %d of the partition table has no 55 AA "
                               "signature; the logical partitions after it are not listed", name, at)
            return
        (boot, ptype, lba, count), (_b2, ltype, llba, lcount) = _entries(ebr)[:2]
        if ptype != 0 and count != 0 and ptype not in EXTENDED_TYPES:
            add((ebr_lba + lba) * SECTOR, count * SECTOR, ptype, boot == 0x80, True,
                "logical entry %d (EBR at byte %d)" % (n + 1, at), first_number + n)
            n += 1
        if ltype not in EXTENDED_TYPES:
            return              # the last logical partition
        ebr_lba = ext_lba + llba


# ------------------------------------------------------------------------------------------
# GPT (pyvsgpt; names and a damaged backup read here)
# ------------------------------------------------------------------------------------------

def _gpt_header(stream, bps: int, at_lba: int = 1):
    hdr = _read(stream, at_lba * bps, bps)
    if len(hdr) < 92 or hdr[:8] != b"EFI PART":
        return None
    return hdr


def _has_gpt_header(stream) -> bool:
    for bps in (512, 4096):
        try:
            if _gpt_header(stream, bps):
                return True
        except Exception:
            continue
    return False


class _GptCopy:
    """One copy of the GPT (primary or backup), checked: header CRC32 over its own size with the
    CRC field zeroed, and the entry array's CRC32 as the header records it."""

    def __init__(self, stream, bps, lba, which):
        self.which, self.lba, self.entries, self.problem = which, lba, None, None
        try:
            hdr = _gpt_header(stream, bps, lba)
        except Exception as exc:
            hdr, self.problem = None, "cannot be read (%s)" % exc
        if hdr is None:
            self.problem = self.problem or "is not there (no EFI PART header at sector %d)" % lba
            return
        hsize = struct.unpack_from("<I", hdr, 12)[0]
        stored = struct.unpack_from("<I", hdr, 16)[0]
        if not 92 <= hsize <= len(hdr):
            self.problem = "has a header of impossible size %d" % hsize
            return
        check = bytearray(hdr[:hsize])
        check[16:20] = bytes(4)
        if zlib.crc32(bytes(check)) & 0xFFFFFFFF != stored:
            self.problem = "fails its header CRC check"
            return
        self.backup_lba = struct.unpack_from("<Q", hdr, 32)[0]
        entries_lba, count, esize, ecrc = struct.unpack_from("<QIII", hdr, 72)
        if esize < 128 or esize > 4096 or count == 0 or count > 4096:
            self.problem = "declares an impossible entry array (%d entries of %d bytes)" % (count, esize)
            return
        try:
            data = _read(stream, entries_lba * bps, count * esize)
        except Exception as exc:
            self.problem = "has an entry array that cannot be read (%s)" % exc
            return
        if len(data) != count * esize or zlib.crc32(data) & 0xFFFFFFFF != ecrc:
            self.problem = "fails its entry array CRC check"
            return
        self.entries = {}
        for i in range(count):
            e = data[i * esize:(i + 1) * esize]
            if not any(e[:16]):
                continue
            first, last = struct.unpack_from("<QQ", e, 32)
            nm = e[56:128].decode("utf-16-le", "replace").split("\x00", 1)[0].strip() or None
            self.entries[i] = (str(uuid.UUID(bytes_le=bytes(e[:16]))), first, last, nm)


def _read_gpt(stream, disk: int, name: str) -> Optional[List[TableEntry]]:
    bps = 512 if _gpt_header(stream, 512) else (4096 if _gpt_header(stream, 4096) else None)
    if bps is None:
        bps = 512
    primary = _GptCopy(stream, bps, 1, "primary")
    last_lba = disk // bps - 1
    backup_lba = getattr(primary, "backup_lba", None) or last_lba
    if backup_lba * bps >= disk:
        backup_lba = last_lba
    backup = _GptCopy(stream, bps, backup_lba, "backup")
    if primary.entries is not None:
        table = primary
        if backup.entries is None:
            logger.warning("%s: the GPT partition table's backup copy %s (the image is truncated "
                           "or damaged); the partitions are listed from the primary copy, whose "
                           "CRCs check", name, backup.problem)
        elif backup.entries != primary.entries:
            logger.warning("%s: the GPT's backup copy lists other partitions than the primary; "
                           "the primary, whose CRCs check, is used", name)
    elif backup.entries is not None:
        table = backup
        logger.warning("%s: the primary GPT partition table %s; the partitions are read "
                       "from the backup copy at sector %d, whose CRCs check", name,
                       primary.problem, backup_lba)
    else:
        logger.warning("%s: the primary GPT partition table %s, and the backup copy %s; "
                       "no partition is listed from an unchecked table", name, primary.problem,
                       backup.problem)
        return []
    # pyvsgpt places the same partitions; a disagreement is said, the checked table is kept
    try:
        import pyvsgpt
        vol = pyvsgpt.volume()
        vol.open_file_object(stream)
        try:
            places = {p.get_entry_index(): (p.get_volume_offset(), p.get_size()) for p in vol.partitions}
        finally:
            try:
                vol.close()
            except Exception:
                pass
        mine = {i: (f * bps, (l - f + 1) * bps) for i, (_t, f, l, _n) in table.entries.items()}
        if places != mine:
            logger.warning("%s: libvsgpt places the GPT partitions differently (%s) from the table "
                           "Crow-Eye checked (%s); the checked table is used", name, places, mine)
    except Exception as exc:
        logger.debug("%s: pyvsgpt did not open the GPT: %s", name, exc)
    out: List[TableEntry] = []
    seen = set()
    for idx, (tguid, first, last, entry_name) in sorted(table.entries.items()):
        where = "GPT entry %d" % (idx + 1)
        if last < first:
            logger.warning("%s: partition table %s ends before it starts; not listed", name, where)
            continue
        offset, size = first * bps, (last - first + 1) * bps
        if offset >= disk:
            logger.warning("%s: partition table %s starts at byte %d, past the end of the disk "
                           "(%d bytes); the partition is not listed", name, where, offset, disk)
            continue
        if offset in seen:
            logger.warning("%s: partition table %s starts where a partition already listed "
                           "starts; it is not listed twice", name, where)
            continue
        if offset + size > disk:
            logger.warning("%s: partition table %s at byte %d declares %d bytes, past the end of "
                           "the image (%d bytes): the image is truncated or the table is wrong",
                           name, where, offset, size, disk)
        seen.add(offset)
        out.append(TableEntry(number=idx + 1, offset=offset, size=size, scheme="GPT",
                              type_code=tguid, name=entry_name))
    return out

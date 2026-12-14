"""Round LIC part 3 (0.2.47): the images, the AGPL import blocker and
the observer the golden is captured with and the tests compare against.

Everything here goes THROUGH Crow-Eye's own image chain, never around it
(CLAUDE.md): ImageParser -> the access strategies -> FileSystemAccessor, the
ImageCollectionCoordinator -> ParserInvoker, image_integrity, image_preflight,
and app_acquisition.sources (ImageSource and the agent's HiddenShadowSource).
What a chain gives back is recorded field by field, keyed on a stable identity
(the path in the volume, the partition number, the artifact's source path), so
a parity check is a check of content, not of counts.

The observer runs in a child process (lic_runner.py), optionally with the AGPL
blocker installed before anything is imported: the blocked run is the shipped
condition (no dissect.target, ntfs, volume, evidence, hypervisor, fat, extfs,
regf, eventlog, no flow.record).

Standard library only, plus the chain itself. Output stays ASCII.
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import traceback
import zlib

TESTS = os.path.dirname(os.path.abspath(__file__))
CROW_EYE = os.path.dirname(os.path.dirname(TESTS))
IMAGES = os.path.join(TESTS, "lic_images")
GOLDEN = os.path.join(IMAGES, "lic_golden.json")
RUNNER = os.path.join(TESTS, "lic_runner.py")
# The Crow-Eye tree whose chain a run imports: this tree, unless the runner
# is told to use another (the open run uses the old engine, see old_engine).
ENGINE = CROW_EYE

# The engine the golden was captured from: the 0.2.46 engine, origin/main
# e19fbfe. The open run (the proof that the golden is right) runs that chain,
# not this tree's: once the tree no longer has a dissect chain, running "the
# current chain" would run the new one. Found as a read-only snapshot folder of
# this name beside the repository (or named by LIC_OLD_ENGINE), checked file by
# file against e19fbfe, and copied before use, so nothing ever writes into it.
OLD_ENGINE_NAME = "engine-src-e19fbfed42fb460a6d46b5d6f69a56f161e69bf9"
OLD_ENGINE_FILES = {
    "Artifacts_Collectors/Forensics_Image_parsing/file_system_accessor.py":
        "29afb8be3d2db5525553a86aaad2883019f3c150de9603e458179576a0a5cf32",
    "Artifacts_Collectors/Forensics_Image_parsing/partition_detector.py":
        "987275e4ba407943299f5a260dcc088f22865b6f9f0b25914a39dfd2e5322ff6",
    "Artifacts_Collectors/Forensics_Image_parsing/image_integrity.py":
        "6c1a9aeb57f787bd67edc61c2dd83481e1843fa475bfec71ce493adfe9f79d60",
    "Artifacts_Collectors/Forensics_Image_parsing/image_parser.py":
        "0809e33e6f0b0b978f8fc27e4673f23abf6f9595fc61c36e16c6b48073b2e1ba",
    "Artifacts_Collectors/Forensics_Image_parsing/image_collection_wrapper.py":
        "d1a51101748c2896dcca2da0500dce6788db0f99acfcd299213e6b077fb9a755",
    "Artifacts_Collectors/Forensics_Image_parsing/strategies/e01_access_strategy.py":
        "c8f811c0591b65b77cde81842b19a8fafd2962490462612f845ae88ab7de66d5",
    "Artifacts_Collectors/Forensics_Image_parsing/strategies/raw_access_strategy.py":
        "22478b80c150b2e7e0ba8e09538acdca575d7539e8aedf1aea8a7ed6fbaf1107",
    "Artifacts_Collectors/Forensics_Image_parsing/strategies/vhdx_access_strategy.py":
        "ccac2d1b868bef19e571ac4a2de794394fb73efa9b0db9a09ef09997c5b80798",
    "Artifacts_Collectors/Forensics_Image_parsing/strategies/vmdk_access_strategy.py":
        "24c4ef42c25fd6bda333352a26f3a963e89749edcbe6dd2824b72c65b822294f",
    "Artifacts_Collectors/app_acquisition/sources.py":
        "617542956cefcad45399c6649b22b1ebbe95ba8ec82517542c4b627cf75b29e1",
    "Artifacts_Collectors/shadow_copies.py":
        "43258d791952a3bed9174131701c22cf9ea2d98466926c2676caf8afa4666a8e",
    "Artifacts_Collectors/vss_reader.py":
        "d72ae5aee72eee16d3a7e24bece3491f7925fb7ebbdb7a8d090cd96e210804f9",
}

# AGPL-3.0-or-later at the pins the 0.2.46 engine ships (lic-inventory.md). The
# Apache-2.0 members of the family (dissect.cstruct, .util, .esedb, .database)
# stay allowed.
AGPL_MODULES = ("dissect.target", "dissect.ntfs", "dissect.volume",
                "dissect.evidence", "dissect.hypervisor", "dissect.fat",
                "dissect.extfs", "dissect.regf", "dissect.eventlog",
                "flow.record")

# Acting TA, 12-10: the libyal readers this tree's chain reads the images with
# as Crow-Eye/requirements.txt pins them. A blocked run of a
# Python without one of them skips, naming the reader, instead of failing as if
# the chain were wrong (see skip_unless_readers).
READERS = ("pyewf", "pyvhdi", "pyvmdk", "pyvsgpt", "pyfsntfs", "pyfsfat", "pyfsext")
# What the e19fbfe chain imports to open a container, its volumes and their
# file systems: the open run skips, naming the import error (dissect.target
# needs msgpack), where a run cannot import them.
OLD_ENGINE_MODULES = ("dissect.target.container", "dissect.target.volume",
                      "dissect.target.filesystem")
REQUIREMENTS = "Crow-Eye/requirements.txt"

# One folder per image: dissect's EWF segment search globbed disk.[Ee]?? and,
# on a case-blind file system, took disk.raw and disk.vhd for segments.
SYNTH = "synthetic-images.tar.gz"
WINDOWS = "windows-images.tar.gz"
IMAGE_KEYS = ("synth-raw", "synth-split", "synth-vhd", "synth-vhdx",
              "synth-vmdk", "synth-e01", "win-gpt-raw", "win-gpt-vhd",
              "win-mbr-raw", "win-mbr-vhd", "win-dyn-vhdx")

# The NTFS partition of win-gpt (GPT entry 2) that the shadow-copy session is
# given as its snapshot stream, and the shadow copy the session believes it is.
SHADOW_IMAGE = "win-gpt-raw"
SHADOW_PARTITION = 2
SHADOW_COPY = {"volume": "Q", "shadow_id": "{0C0FFEE0-1111-2222-3333-444455556666}",
               "created": "2026-02-05T10:00:00Z", "number": 7}

# M2: (the file whose read fails part-way, the folder copied around it) per case
PARTIAL = {"truncated-half": ("/$LogFile", "/"),
           "e01-bad-chunk": ("/Windows/System32/config/SYSTEM", "/Windows/System32/config"),
           "e01z-bad-chunk": ("/Windows/System32/config/SYSTEM", "/Windows/System32/config")}

# Streams read on the NTFS metafiles: the ones the chain collects.
META_STREAMS = {"/$Extend/$UsnJrnl": ("$J", "$Max"), "/$Secure": ("$SDS",)}


# --------------------------------------------------------------------------
# The images
# --------------------------------------------------------------------------

def _extract(archive, names, into):
    os.makedirs(into, exist_ok=True)
    with open(os.path.join(IMAGES, archive), "rb") as raw, \
            tarfile.open(fileobj=raw, mode="r:gz") as tar:
        for member in tar.getmembers():
            base = os.path.basename(member.name)
            if base in names and member.isfile():
                with tar.extractfile(member) as src, \
                        open(os.path.join(into, base), "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
    return [os.path.join(into, n) for n in names]


def _strip_vhd_footer(vhd, raw):
    """A fixed VHD is the disk followed by a 512-byte footer: the raw disk is
    the file without it - an independent derivation, no reader involved."""
    with open(vhd, "rb") as src:
        src.seek(-512, 2)
        if src.read(8) != b"conectix":
            raise RuntimeError("%s is not a fixed VHD" % vhd)
        left = os.path.getsize(vhd) - 512
        src.seek(0)
        with open(raw, "wb") as dst:
            while left:
                block = src.read(min(left, 1 << 20))
                dst.write(block)
                left -= len(block)
    return raw


def materialise(root):
    """Every image of the round under `root`, each in its own folder.
    Returns {key: [paths]} (one path, or the segments in order)."""
    out = {}

    def folder(key):
        path = os.path.join(root, key)
        os.makedirs(path, exist_ok=True)
        return path

    out["synth-raw"] = _extract(SYNTH, ["disk.raw"], folder("synth-raw"))
    out["synth-vhd"] = _extract(SYNTH, ["disk.vhd"], folder("synth-vhd"))
    out["synth-vhdx"] = _extract(SYNTH, ["disk.vhdx"], folder("synth-vhdx"))
    out["synth-vmdk"] = _extract(SYNTH, ["disk.vmdk"], folder("synth-vmdk"))
    out["synth-e01"] = _extract(SYNTH, ["disk.E%02d" % n for n in range(1, 10)],
                                folder("synth-e01"))
    # split raw: the 8 MiB disk cut into 3 MiB pieces, as the server's test does
    split = folder("synth-split")
    parts = []
    with open(out["synth-raw"][0], "rb") as src:
        n = 1
        while True:
            block = src.read(3 * 1024 * 1024)
            if not block:
                break
            parts.append(os.path.join(split, "disk.%03d" % n))
            with open(parts[-1], "wb") as dst:
                dst.write(block)
            n += 1
    out["synth-split"] = parts
    gpt = _extract(WINDOWS, ["win-gpt.vhd"], folder("win-gpt-vhd"))
    mbr = _extract(WINDOWS, ["win-mbr.vhd"], folder("win-mbr-vhd"))
    out["win-gpt-vhd"], out["win-mbr-vhd"] = gpt, mbr
    out["win-gpt-raw"] = [_strip_vhd_footer(gpt[0], os.path.join(
        folder("win-gpt-raw"), "win-gpt.raw"))]
    out["win-mbr-raw"] = [_strip_vhd_footer(mbr[0], os.path.join(
        folder("win-mbr-raw"), "win-mbr.raw"))]
    out["win-dyn-vhdx"] = _extract(WINDOWS, ["win-dyn.vhdx"], folder("win-dyn-vhdx"))
    return out


def manifest():
    """What Windows said of the disks it built (build_lic_images.py)."""
    with open(os.path.join(IMAGES, "windows-images.json"), encoding="ascii") as fh:
        return json.load(fh)


def windows_partition(key, number):
    """(offset, size) of partition `number` of a Windows-built disk, in the
    order the partition table lists its entries (MBR: primaries, then the
    logical chain; the extended container is not counted)."""
    disk = {"win-gpt-raw": "win-gpt.vhd", "win-gpt-vhd": "win-gpt.vhd",
            "win-mbr-raw": "win-mbr.vhd", "win-mbr-vhd": "win-mbr.vhd",
            "win-dyn-vhdx": "win-dyn.vhdx"}[key]
    rows = [r for r in manifest()[disk]["partitions"] if not r.get("extended")]
    rows.sort(key=lambda r: r["offset"])
    row = rows[number - 1]
    return row["offset"], row["size"]


def chain_source(key, paths):
    """What the chain is handed for an image: the file, the first E01 segment
    (it finds the rest), or the split raw's segment list."""
    if key == "synth-split":
        return list(paths)
    return paths[0]         # synth-split-from: the analyst points at one piece


def damaged(root, images):
    """The robustness cases (section 5 of the contract), each its own folder.
    {case: (image key it came from, [paths], partition number)}."""
    cases = {}

    def copy_set(case, key):
        into = os.path.join(root, "robust-" + case)
        os.makedirs(into, exist_ok=True)
        got = []
        for p in images[key]:
            dst = os.path.join(into, os.path.basename(p))
            shutil.copyfile(p, dst)
            got.append(dst)
        return got

    # 1 truncated: the GPT disk cut 256 KiB into its NTFS partition - the
    # boot sector is there, the MFT and everything after it are not.
    p = copy_set("truncated", "win-gpt-raw")
    with open(p[0], "r+b") as fh:
        fh.truncate(windows_partition("win-gpt-raw", 2)[0] + 256 * 1024)
    cases["truncated"] = ("win-gpt-raw", p, 2)
    # 2 truncated in the middle of the data: half of the synthetic disk
    p = copy_set("truncated-half", "synth-raw")
    with open(p[0], "r+b") as fh:
        fh.truncate(4 * 1024 * 1024)
    cases["truncated-half"] = ("synth-raw", p, 1)
    # 3 a bad E01 segment: disk.E05's header and first section overwritten
    p = copy_set("bad-e01-segment", "synth-e01")
    with open(p[4], "r+b") as fh:
        fh.write(b"\xa5" * 4096)
    cases["bad-e01-segment"] = ("synth-e01", p, 1)
    # 4 a missing E01 segment: disk.E05 gone
    p = copy_set("missing-e01-segment", "synth-e01")
    os.remove(p[4])
    del p[4]
    cases["missing-e01-segment"] = ("synth-e01", p, 1)
    # 5 a corrupt NTFS boot sector: still says NTFS, but 0 bytes per sector,
    # 0 sectors per cluster and no MFT cluster (its backup at the volume's end
    # is left as it is)
    p = copy_set("corrupt-ntfs-boot", "synth-raw")
    with open(p[0], "r+b") as fh:
        fh.seek(1048576 + 11)
        fh.write(b"\x00\x00\x00")           # bytes per sector, sectors per cluster
        fh.seek(1048576 + 48)
        fh.write(b"\x00" * 16)              # $MFT and $MFTMirr cluster numbers
    cases["corrupt-ntfs-boot"] = ("synth-raw", p, 1)
    # 6 a corrupt partition table: the last EBR of the MBR disk's logical
    # chain links back to the first, so the chain never ends
    p = copy_set("mbr-loop", "win-mbr-raw")
    ebrs = ebr_chain(p[0])
    with open(p[0], "r+b") as fh:
        first, last = ebrs[0], ebrs[-1]
        fh.seek(last + 446 + 16)
        fh.write(bytes([0, 0xFE, 0xFF, 0xFF, 0x05, 0xFE, 0xFF, 0xFF])
                 + (0).to_bytes(4, "little") + (2048).to_bytes(4, "little"))
    cases["mbr-loop"] = ("win-mbr-raw", p, 1)
    # 7 a corrupt partition table: an NTFS entry that starts past the end of
    # the disk, in the MBR's free third slot
    p = copy_set("mbr-beyond-end", "win-mbr-raw")
    sectors = os.path.getsize(p[0]) // 512
    with open(p[0], "r+b") as fh:
        fh.seek(446 + 2 * 16)
        fh.write(bytes([0, 0xFE, 0xFF, 0xFF, 0x07, 0xFE, 0xFF, 0xFF])
                 + (sectors + 4096).to_bytes(4, "little") + (8192).to_bytes(4, "little"))
    cases["mbr-beyond-end"] = ("win-mbr-raw", p, 1)

    # --- revision 2 -------------------------------------------------------
    # H1: one corrupt chunk of the E01. Chunk HIVE_CHUNK of the synthetic disk
    # holds the SYSTEM hive (found by its bytes in disk.raw, not by a reader).
    hive_at = hive_offset(images["synth-raw"][0])
    chunk = hive_at // EWF_CHUNK
    # 8 an uncompressed chunk with one byte flipped (its Adler-32 no longer matches)
    p = copy_set("e01-bad-chunk", "synth-e01")
    seg, at, _tables = ewf_chunk(p, chunk)
    with open(seg, "r+b") as fh:
        fh.seek(at + (hive_at - chunk * EWF_CHUNK) + 100)
        b = fh.read(1)
        fh.seek(-1, 1)
        fh.write(bytes([b[0] ^ 0xFF]))
    cases["e01-bad-chunk"] = ("synth-e01", p, 1)
    # 9 the same E01 with the hive chunk stored zlib-compressed: the control
    p = copy_set("e01z-intact", "synth-e01")
    compress_chunk(p, chunk)
    cases["e01z-intact"] = ("synth-e01", p, 1)
    # 10 ... and with one byte of that compressed chunk flipped
    p = copy_set("e01z-bad-chunk", "synth-e01")
    seg, at, size = compress_chunk(p, chunk)
    with open(seg, "r+b") as fh:
        fh.seek(at + size // 2)
        b = fh.read(1)
        fh.seek(-1, 1)
        fh.write(bytes([b[0] ^ 0xFF]))
    cases["e01z-bad-chunk"] = ("synth-e01", p, 1)
    # M3: only the LAST E01 segment missing
    p = copy_set("missing-last-e01-segment", "synth-e01")
    os.remove(p[-1])
    del p[-1]
    cases["missing-last-e01-segment"] = ("synth-e01", p, 1)
    # M3: split raw with a gap in the piece numbers (.002 gone)
    p = copy_set("split-gap", "synth-split")
    os.remove(p[1])
    del p[1]
    cases["split-gap"] = ("synth-split", p, 1)
    # L1: a GPT whose first entry is empty (the ESP's entry zeroed, CRCs right)
    p = copy_set("gpt-empty-entry", "win-gpt-raw")
    gpt_edit(p[0], lambda entries, esize: entries[:0] + bytes(esize) + entries[esize:])
    cases["gpt-empty-entry"] = ("win-gpt-raw", p, 2)
    # L1: an MBR whose first slot is empty (the one entry moved to slot 2)
    p = copy_set("mbr-empty-slot", "synth-raw")
    with open(p[0], "r+b") as fh:
        fh.seek(446)
        e = fh.read(16)
        fh.seek(446)
        fh.write(bytes(16) + e)
    cases["mbr-empty-slot"] = ("synth-raw", p, 2)
    # L6: the primary GPT's entry array damaged (CRC no longer matches), the
    # backup intact
    p = copy_set("gpt-bad-primary", "win-gpt-raw")
    gpt_damage_primary_entries(p[0])
    cases["gpt-bad-primary"] = ("win-gpt-raw", p, 2)
    # L6: the same, and the backup header gone: nothing to check it against
    p = copy_set("gpt-bad-primary-no-backup", "win-gpt-raw")
    gpt_damage_primary_entries(p[0])
    size = os.path.getsize(p[0])
    with open(p[0], "r+b") as fh:
        fh.seek(size - 512)
        fh.write(bytes(512))
    cases["gpt-bad-primary-no-backup"] = ("win-gpt-raw", p, 2)

    # --- revision 3 -------------------------------------------------------
    # R-M1: the intact E01, read with the chain's verify-everything limit
    # lowered below its size (the runner's --verify-limit), standing for an
    # image too large to have every chunk checked before the parse
    cases["e01-large"] = ("synth-e01", copy_set("e01-large", "synth-e01"), 1)
    # R-M2: a corrupt copy that is then mended in place (lic_runner "recheck")
    p = copy_set("recheck", "synth-e01")
    for src, dst in zip(cases["e01-bad-chunk"][1], p):
        shutil.copyfile(src, dst)
    cases["recheck"] = ("synth-e01", p, 1)
    # LOW: a split raw whose FIRST piece is missing, the analyst pointing at .002
    p = copy_set("split-no-first", "synth-split")
    os.remove(p[0])
    del p[0]
    cases["split-no-first"] = ("synth-split-from", p, 1)

    # --- revision 4 -------------------------------------------------------
    # R-M2b: a corrupt copy that will carry the good segments' modification
    # times, then be mended by copy2 (lic_runner "recheck_same_key")
    p = copy_set("recheck-same-key", "synth-e01")
    for src, dst in zip(cases["e01-bad-chunk"][1], p):
        shutil.copyfile(src, dst)
    cases["recheck-same-key"] = ("synth-e01", p, 1)
    # LOW (b): the synthetic disk split into UNEQUAL pieces - .001 and .002 of
    # 1 MiB, .003 and .004 of 3 MiB - of which only .003 and .004 are given:
    # the run starts after .002, so no size may be guessed for what is missing
    into = os.path.join(root, "robust-split-unequal")
    os.makedirs(into, exist_ok=True)
    with open(images["synth-raw"][0], "rb") as fh:
        disk = fh.read()
    cuts = [(1, 0, 1 << 20), (2, 1 << 20, 2 << 20), (3, 2 << 20, 5 << 20), (4, 5 << 20, 8 << 20)]
    p = []
    for n, a, b in cuts:
        if n >= 3:
            path = os.path.join(into, "disk.%03d" % n)
            with open(path, "wb") as fh:
                fh.write(disk[a:b])
            p.append(path)
    cases["split-unequal"] = ("synth-split", p, 1)
    return cases


# --- the test's own readers of the bytes it damages (never a reader under test)

EWF_CHUNK = 32768           # ewfacquire's default: 64 sectors of 512 bytes
SYSTEM_SHA256 = "f29fe219c3420b6b69b76a7d76390f218425be56c78391cb34cb4980d0fb771a"


def hive_offset(raw_path):
    """Byte offset of the SYSTEM hive in the synthetic disk, by its bytes."""
    with open(raw_path, "rb") as fh:
        data = fh.read()
    pos = data.find(b"regf")
    while pos >= 0:
        if hashlib.sha256(data[pos:pos + 8192]).hexdigest() == SYSTEM_SHA256:
            return pos
        pos = data.find(b"regf", pos + 1)
    raise RuntimeError("the SYSTEM hive is not in %s" % raw_path)


def _ewf_sections(data):
    out, off = {}, 13
    while off + 76 <= len(data):
        typ = bytes(data[off:off + 16]).rstrip(b"\0")
        nxt = int.from_bytes(data[off + 16:off + 24], "little")
        out.setdefault(typ, off)
        if typ in (b"done", b"next") or nxt <= off:
            break
        off = nxt
    return out


def _ewf_table(data, off):
    n = int.from_bytes(data[off + 76:off + 80], "little")
    base = int.from_bytes(data[off + 84:off + 92], "little")
    at = off + 76 + 24
    ents = [int.from_bytes(data[at + 4 * i:at + 4 * i + 4], "little") for i in range(n)]
    return base, at, ents


def ewf_chunk(paths, number):
    """(segment path, file offset of chunk `number`, table entries count)."""
    first = 0
    for seg in paths:
        with open(seg, "rb") as fh:
            data = fh.read()
        secs = _ewf_sections(data)
        if b"table" not in secs:
            continue
        base, _at, ents = _ewf_table(data, secs[b"table"])
        if first <= number < first + len(ents):
            return seg, base + (ents[number - first] & 0x7FFFFFFF), len(ents)
        first += len(ents)
    raise RuntimeError("chunk %d is in no segment" % number)


def compress_chunk(paths, number):
    """Store chunk `number` zlib-compressed in place, both tables flagged and
    their checksums rewritten - libewf and dissect.evidence both read the
    result as the same disk. (segment, offset, compressed length)."""
    first = 0
    for seg in paths:
        with open(seg, "rb") as fh:
            data = bytearray(fh.read())
        secs = _ewf_sections(data)
        if b"table" not in secs:
            continue
        base, _at, ents = _ewf_table(data, secs[b"table"])
        if not first <= number < first + len(ents):
            first += len(ents)
            continue
        idx = number - first
        at = base + (ents[idx] & 0x7FFFFFFF)
        chunk = bytes(data[at:at + EWF_CHUNK])
        if zlib.adler32(chunk) != int.from_bytes(data[at + EWF_CHUNK:at + EWF_CHUNK + 4], "little"):
            raise RuntimeError("chunk %d's checksum does not match before it is touched" % number)
        comp = zlib.compress(chunk, 9)
        data[at:at + EWF_CHUNK + 4] = comp + bytes(EWF_CHUNK + 4 - len(comp))
        for name in (b"table", b"table2"):
            if name not in secs:
                continue
            _b, eat, tents = _ewf_table(data, secs[name])
            tents[idx] |= 0x80000000
            raw = b"".join(e.to_bytes(4, "little") for e in tents)
            data[eat:eat + len(raw)] = raw
            data[eat + len(raw):eat + len(raw) + 4] = zlib.adler32(raw).to_bytes(4, "little")
        with open(seg, "wb") as fh:
            fh.write(data)
        return seg, at, len(comp)
    raise RuntimeError("chunk %d is in no segment" % number)


def _gpt_headers(fh, size):
    out = []
    for lba_at in (512, size - 512):
        fh.seek(lba_at)
        hdr = bytearray(fh.read(512))
        if hdr[:8] == b"EFI PART":
            out.append((lba_at, hdr))
    return out


def _gpt_fix(fh, lba_at, hdr, entries):
    hsize = int.from_bytes(hdr[12:16], "little")
    hdr[88:92] = zlib.crc32(entries).to_bytes(4, "little")
    hdr[16:20] = bytes(4)
    hdr[16:20] = zlib.crc32(bytes(hdr[:hsize])).to_bytes(4, "little")
    fh.seek(lba_at)
    fh.write(hdr)


def gpt_edit(raw_path, change):
    """Apply `change(entries, entry_size) -> entries` to both GPT entry arrays
    and rewrite both headers' CRCs: a well-formed table with other content."""
    size = os.path.getsize(raw_path)
    with open(raw_path, "r+b") as fh:
        for lba_at, hdr in _gpt_headers(fh, size):
            elba = int.from_bytes(hdr[72:80], "little")
            count = int.from_bytes(hdr[80:84], "little")
            esize = int.from_bytes(hdr[84:88], "little")
            fh.seek(elba * 512)
            entries = fh.read(count * esize)
            entries = change(entries, esize)
            fh.seek(elba * 512)
            fh.write(entries)
            _gpt_fix(fh, lba_at, hdr, entries)


def gpt_damage_primary_entries(raw_path):
    """One byte of the primary entry array's first name changed; its CRC (in
    the primary header) left as it was, so the primary no longer checks."""
    with open(raw_path, "r+b") as fh:
        fh.seek(512)
        hdr = fh.read(92)
        elba = int.from_bytes(hdr[72:80], "little")
        fh.seek(elba * 512 + 56)
        b = fh.read(1)
        fh.seek(-1, 1)
        fh.write(bytes([b[0] ^ 0x20]))


def gpt_raw_entries(raw_path):
    """[{index, type, first, last, name}] of the primary GPT entry array, read
    from the bytes by the test (no reader under test)."""
    import uuid
    with open(raw_path, "rb") as fh:
        fh.seek(512)
        hdr = fh.read(92)
        if hdr[:8] != b"EFI PART":
            return []
        elba = int.from_bytes(hdr[72:80], "little")
        count = int.from_bytes(hdr[80:84], "little")
        esize = int.from_bytes(hdr[84:88], "little")
        fh.seek(elba * 512)
        data = fh.read(count * esize)
    out = []
    for i in range(count):
        e = data[i * esize:(i + 1) * esize]
        if not any(e[:16]):
            continue
        out.append({"index": i, "type": str(uuid.UUID(bytes_le=bytes(e[:16]))),
                    "first": int.from_bytes(e[32:40], "little"),
                    "last": int.from_bytes(e[40:48], "little"),
                    "name": e[56:128].decode("utf-16-le").split("\x00", 1)[0] or None})
    return out


def mbr_raw_types(raw_path):
    """The type bytes of an MBR disk's partitions in table order: the primary
    slots, an extended slot replaced by its logical chain."""
    with open(raw_path, "rb") as fh:
        mbr = fh.read(512)
        out = []
        for i in range(4):
            e = mbr[446 + 16 * i: 462 + 16 * i]
            if e[4] == 0:
                continue
            if e[4] in (0x05, 0x0F, 0x85):
                for at in ebr_chain(raw_path):
                    fh.seek(at)
                    ebr = fh.read(512)
                    if ebr[446 + 4]:
                        out.append(ebr[446 + 4])
                continue
            out.append(e[4])
    return out


def blob(n, seed):
    """build_lic_images.blob: the builder's deterministic content."""
    out = bytearray()
    counter = 0
    while len(out) < n:
        out += hashlib.sha256(b"%s:%d" % (seed.encode(), counter)).digest()
        counter += 1
    return bytes(out[:n])


def ebr_chain(raw):
    """Byte offsets of the EBRs of an MBR disk's logical chain, in order: the
    test's own reading of the table it then damages (no reader under test)."""
    with open(raw, "rb") as fh:
        mbr = fh.read(512)
        ext = None
        for i in range(4):
            e = mbr[446 + 16 * i: 462 + 16 * i]
            if e[4] in (0x05, 0x0F, 0x85):
                ext = int.from_bytes(e[8:12], "little")
        out, rel = [], 0
        while ext is not None and len(out) < 64:
            at = (ext + rel) * 512
            out.append(at)
            fh.seek(at)
            ebr = fh.read(512)
            link = ebr[446 + 16: 462 + 16]
            if link[4] not in (0x05, 0x0F, 0x85):
                break
            rel = int.from_bytes(link[8:12], "little")
        return out


# --------------------------------------------------------------------------
# The AGPL blocker
# --------------------------------------------------------------------------

class AgplImportBlocked(ImportError):
    pass


class AgplBlocker:
    """A sys.meta_path finder that refuses every AGPL module of the old stack
    and records who asked (the first frame inside Crow-Eye)."""

    def __init__(self, names=AGPL_MODULES):
        self.names = tuple(names)
        self.attempts = []

    def blocked(self, fullname):
        return any(fullname == n or fullname.startswith(n + ".") for n in self.names)

    def find_spec(self, fullname, path=None, target=None):
        if not self.blocked(fullname):
            return None
        where = "?"
        for frame in reversed(traceback.extract_stack()[:-1]):
            fn = os.path.abspath(frame.filename)
            tree = next((t for t in (ENGINE, CROW_EYE) if fn.startswith(t)), None)
            if tree and os.path.basename(fn) not in ("lic_fixture.py", "lic_runner.py"):
                where = "%s:%d" % (os.path.relpath(fn, tree).replace("\\", "/"),
                                   frame.lineno)
                break
        if (fullname, where) not in [tuple(a) for a in self.attempts]:
            self.attempts.append([fullname, where])
        raise AgplImportBlocked("round LIC: %s is AGPL and is not shipped" % fullname)

    def install(self):
        loaded = sorted(m for m in sys.modules if self.blocked(m))
        if loaded:
            raise RuntimeError("AGPL modules were imported before the blocker: %s"
                               % ", ".join(loaded))
        sys.meta_path.insert(0, self)
        return self


# --------------------------------------------------------------------------
# The observer
# --------------------------------------------------------------------------

def _chain():
    if ENGINE not in sys.path:
        sys.path.insert(0, ENGINE)
    from Artifacts_Collectors.Forensics_Image_parsing.image_parser import ImageParser
    from Artifacts_Collectors.Forensics_Image_parsing.file_system_accessor import \
        FileSystemAccessor
    return ImageParser, FileSystemAccessor


def _err(exc):
    return {"type": type(exc).__name__, "text": (str(exc) or "")[:400]}


def _sha1_file(path):
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _stream_read(acc, path, tmp, compact=False):
    """One stream through FileSystemAccessor.read_file_streaming: what the
    chain extracts. (bytes, sha1, first 16 bytes hex) or an error."""
    dest = os.path.join(tmp, "read.bin")
    if os.path.exists(dest):
        os.remove(dest)
    try:
        n = acc.read_file_streaming(path, dest, compact=compact)
    except Exception as exc:
        return {"error": _err(exc)}
    if not os.path.exists(dest):
        return {"error": {"type": "NoOutput", "text": "nothing written"}}
    with open(dest, "rb") as fh:
        head = fh.read(16)
    return {"bytes": n, "sha1": _sha1_file(dest), "head": head.hex()}


TIME_FIELDS = ("born", "mtime", "ctime", "atime")
_ST = {"born": "st_birthtime", "mtime": "st_mtime", "ctime": "st_ctime", "atime": "st_atime"}
# Seconds. A float of a 2026 timestamp resolves 0.24 us, and the old chain's
# floats are up to 2.4 us off its own exact (100 ns) values: 5 us is
# microsecond parity without failing on float rounding.
TIME_TOLERANCE = 5e-6


def _stat(st):
    out = {"size": getattr(st, "st_size", None), "ino": getattr(st, "st_ino", None)}
    for field, name in _ST.items():
        v = getattr(st, name, None)
        out[field] = None if v is None else float(v)
        ns = getattr(st, name + "_ns", None)
        if ns is not None and v is not None:
            out[field + "_ns"] = int(ns)        # exact, where the reader gives it
    return out


def walk_volume(acc, tmp, streams_of=None):
    """Every entry of one opened volume, keyed on its path from the root.

    The listing (names per folder) comes from scandir(); the record of each
    entry from the entry looked up by its path (fs_info.get(path)), which is
    how the chain reads metadata (ImageSource._times, the collector's stat)
    - a folder index's copy of a file's times and size is not the file's.
    `streams_of(path, entry)` names the entry's named streams (capture), or
    None to take them from the golden.
    """
    entries, listing = {}, {}
    stack = ["/"]
    while stack:
        cur = stack.pop()
        try:
            node = acc.fs_info.get(cur)
            names = []
            for child in node.scandir():
                name = getattr(child, "name", "")
                if name in ("", ".", ".."):
                    continue
                names.append(name)
        except Exception as exc:
            listing[cur] = {"error": _err(exc)}
            continue
        listing[cur] = sorted(names)
        for name in names:
            path = cur.rstrip("/") + "/" + name
            rec = {}
            try:
                entry = acc.fs_info.get(path)
            except Exception as exc:
                entries[path] = {"lookup_error": _err(exc)}
                continue
            try:
                link = bool(entry.is_symlink())
            except Exception:
                link = False
            try:
                rec["dir"] = bool(entry.is_dir())
            except Exception as exc:
                rec["dir"] = None
                rec["dir_error"] = _err(exc)
            try:
                st = entry.lstat() if link else entry.stat()
                rec.update(_stat(st))
            except Exception as exc:
                rec["stat_error"] = _err(exc)
            if link:
                try:
                    rec["link"] = str(entry.readlink())
                except Exception as exc:
                    rec["link"] = None
                    rec["link_error"] = _err(exc)
            if not rec.get("dir") and not link:
                rec["content"] = _stream_read(acc, path, tmp)
            names_ = streams_of(path, entry) if streams_of else None
            if names_:
                rec["streams"] = {}
                for sname in names_:
                    rec["streams"][sname] = _stream_read(acc, path + ":" + sname, tmp)
            entries[path] = rec
            if rec.get("dir") and not link:
                stack.append(path)
    return {"entries": entries, "listing": listing}


def _partition_out(p):
    return {"number": int(p.partition_number), "offset": int(p.start_offset or 0),
            "size": int(p.size_bytes or 0), "file_system": str(p.file_system_type),
            "boot_kind": getattr(p, "boot_kind", None),
            "has_windows": getattr(p, "has_windows", None),
            "verified": bool(getattr(p, "verified", True)),
            "description": str(getattr(p, "description", "")),
            "bootable": bool(getattr(p, "is_bootable", False)),
            "incomplete": getattr(p, "incomplete", None) or None}


def observe_image(key, paths, work, golden_image=None, streams_of=None, collect=True):
    """Everything the chain says about one image."""
    ImageParser, FileSystemAccessor = _chain()
    src = chain_source(key, paths)
    out = {"source": [os.path.basename(p) for p in paths]}
    parser = ImageParser()
    out["format"] = parser.detect_format(src)
    try:
        parts = parser.list_partitions(src)
        out["partitions"] = [_partition_out(p) for p in parts]
    except Exception as exc:
        out["partitions_error"] = _err(exc)
        parts = []
    # the media through the container: every format of one disk is one disk
    strategy = parser.get_strategy(file_source=src)
    tmp = tempfile.mkdtemp(prefix="lic_", dir=work)
    try:
        opened = bool(strategy is not None and strategy._open_image(src))
        out["opened"] = opened
        img = strategy.get_img_info() if opened else None
        if img is not None:
            h = hashlib.sha1()
            img.seek(0)
            total = 0
            while True:
                block = img.read(1 << 20)
                if not block:
                    break
                h.update(block)
                total += len(block)
            out["media"] = {"bytes": total, "sha1": h.hexdigest()}
        out["volumes"] = {}
        for p in parts:
            acc = FileSystemAccessor(img)
            vol = {"opened": bool(img is not None and acc.open_partition(p.start_offset))}
            if vol["opened"]:
                which = streams_of
                if which is None and golden_image is not None:
                    gents = (golden_image.get("volumes", {}).get(str(p.partition_number), {})
                             .get("entries", {}))

                    def which(path, _entry, _g=gents):
                        return sorted((_g.get(path) or {}).get("streams", {}) or {})
                vol.update(walk_volume(acc, tmp, which))
                # the accessor's own surfaces, beside fs_info
                vol["root_listing"] = sorted(
                    m.file_path for m in acc.list_directory("/"))
                vol["exists"] = {q: acc.file_exists(q) for q in (
                    "/Windows/System32/config/SYSTEM", "/Users/tester/NTUSER.DAT",
                    "/nope/missing.txt")}
                vol["case_blind"] = acc.find_path_case_insensitive(
                    "/windows/system32/CONFIG/system")
            out["volumes"][str(p.partition_number)] = vol
    finally:
        if strategy is not None and hasattr(strategy, "_close_image"):
            strategy._close_image()
    out["integrity"] = observe_integrity(paths)
    out["preflight"] = observe_preflight(paths)
    if collect:
        chosen = [p.partition_number for p in parts if getattr(p, "has_windows", None)]
        out["collection"] = observe_collection(key, src, chosen, work) if chosen else None
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def observe_integrity(paths):
    from Artifacts_Collectors.Forensics_Image_parsing import image_integrity as ii
    try:
        facts = ii.check_image(list(paths))
    except Exception as exc:
        return {"error": _err(exc)}
    out = {"format": facts.get("format"),
           "segments": [[os.path.basename(s.get("path", "")), s.get("size")]
                        for s in facts.get("segments", [])],
           "stored_hashes": facts.get("stored_hashes"),
           "complete": facts.get("complete"),
           "declared_bytes": facts.get("declared_bytes"),
           "covered_bytes": facts.get("covered_bytes"),
           "coverage": facts.get("coverage"),
           "problems": facts.get("problems")}
    if facts.get("format") == "EWF":
        try:
            got = ii.recompute_ewf_hashes(paths[0])
            out["recomputed"] = {"read_bytes": got.get("read_bytes"),
                                 "computed": got.get("computed"),
                                 "matches": got.get("matches")}
        except Exception as exc:
            out["recomputed"] = {"error": _err(exc)}
    return out


def observe_preflight(paths):
    from Artifacts_Collectors.Forensics_Image_parsing import image_preflight as pf
    try:
        pre = pf.preflight_image(list(paths))
    except Exception as exc:
        return {"error": _err(exc)}
    return {"kind": getattr(pre.sniff, "kind", None),
            "issues": sorted(getattr(i, "code", str(i)) for i in pre.issues)}


def observe_collection(key, src, partitions, work):
    """The collector over the Windows partitions, then the parsers over what it
    collected - the server's image child, step for step (image_child.run_parse)."""
    from Artifacts_Collectors.Forensics_Image_parsing.image_collection_wrapper import \
        ImageCollectionCoordinator
    from Artifacts_Collectors.Offline_Importer.artifact_scan_index import ScannedArtifact
    from Artifacts_Collectors.Offline_Importer.parser_invoker import ParserInvoker
    case = tempfile.mkdtemp(prefix="case_", dir=work)
    out = {"partitions": partitions}
    here = os.getcwd()
    os.chdir(case)
    try:
        coordinator = ImageCollectionCoordinator(case, calculate_hashes=True,
                                                 validate_artifacts=False)
        try:
            summary = coordinator.collect_from_image(src, partitions,
                                                     artifact_type_filter=None)
        except Exception as exc:
            out["error"] = _err(exc)
            return out
        arts, scanned = [], []
        for info in summary.artifacts or []:
            arts.append({"type": info.artifact_type, "status": info.collection_status,
                         "source": info.source_path, "size": info.file_size,
                         "sha256": info.file_hash or None})
            if info.collection_status in ("success", "skipped_duplicate") \
                    and info.destination_path:
                aid = hashlib.md5(("%s|%s" % (key, info.source_path)).encode()).hexdigest()[:16]
                scanned.append(ScannedArtifact(
                    artifact_id=aid, artifact_type=info.artifact_type,
                    original_path=info.source_path, current_path=info.destination_path,
                    file_size=info.file_size, file_hash=info.file_hash,
                    scan_timestamp="2026-01-01T00:00:00", collected=True, parsed=False))
        out["artifacts"] = sorted(arts, key=lambda a: (a["source"], a["type"]))
        out["issues"] = sorted(getattr(i, "code", str(i)) for i in coordinator.session_issues)
        meta = os.path.join(case, "partition_info.json")
        if os.path.exists(meta):
            with open(meta, encoding="utf-8") as fh:
                rows = json.load(fh).get("partitions", [])
            out["partition_info"] = [[p.get("offset"), p.get("size")] for p in rows]
            # revision 2 (M1): the whole record, compared with the raw table, not the golden
            out["partition_table"] = rows
        else:
            out["partition_info"] = None
        invoker = ParserInvoker(case)
        invoker.mode = "image"
        results = invoker.parse_artifacts_batch(
            scanned, error_log_path=os.path.join(case, "parse_errors.log"))
        out["parsed"] = sorted([[getattr(r, "artifact_type", None),
                                 bool(getattr(r, "success", False))]
                                for r in results or []], key=str)
        out["prefetch_rows"] = _prefetch_rows(case)
        return out
    finally:
        os.chdir(here)


def _prefetch_rows(case):
    import glob
    import sqlite3
    rows = []
    for db in glob.glob(os.path.join(case, "Target_Artifacts", "prefetch_data.db")):
        con = sqlite3.connect(db)
        try:
            cols = [r[1] for r in con.execute("PRAGMA table_info(prefetch_data)")]
            want = [c for c in ("executable_name", "run_count", "last_executed")
                    if c in cols]
            for r in con.execute("SELECT %s FROM prefetch_data" % ", ".join(want)):
                rows.append(dict(zip(want, [str(x) for x in r])))
        finally:
            con.close()
    return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))


# --------------------------------------------------------------------------
# app_acquisition: ImageSource and the agent's shadow-copy session
# --------------------------------------------------------------------------

class SliceStream(io.RawIOBase):
    """A read-only window on a file: the partition handed to the session as the
    shadow copy's snapshot stream (vss_reader.SnapshotStream's surface)."""

    def __init__(self, path, offset, size):
        super().__init__()
        self._fh = open(path, "rb")
        self.offset, self.size, self._pos = offset, size, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            self._pos = offset
        elif whence == io.SEEK_CUR:
            self._pos += offset
        else:
            self._pos = self.size + offset
        return self._pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self._pos
        n = max(0, min(n, self.size - self._pos))
        self._fh.seek(self.offset + self._pos)
        data = self._fh.read(n)
        self._pos += len(data)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def close(self):
        try:
            self._fh.close()
        finally:
            super().close()


class FakeStore:
    """What shadow_copies.find_store returns: a readable store whose open() is
    the snapshot stream (shadow_copies.snapshot_stream calls store.open())."""

    readable = True
    problems = []

    def __init__(self, path, offset, size, copy):
        self._args = (path, offset, size)
        self.copy_id = copy["shadow_id"]
        self.store_id = "store-1"
        self.created = copy["created"]
        self.index = 0
        self.opened = 0

    def open(self):
        self.opened += 1
        return SliceStream(*self._args)


class FakeRawVolume:
    closed = False

    def close(self):
        self.closed = True


def _source_calls(source, tmp):
    """The calls the catalog, footprint, collector and file browser make."""
    out = {"describe": source.describe(), "tag": source.tag}
    docs = "Users\\tester\\Documents"
    out["listdir"] = {rel: sorted(source.listdir(rel)) for rel in (
        "", "Users", "Users\\tester", docs)}
    out["entries"] = {}
    for rel in ("Users\\tester", docs):
        rows = source.entries(rel)
        out["entries"][rel] = sorted(
            [{"name": e["name"], "is_dir": e["is_dir"], "link": e.get("link")}
             for e in rows], key=lambda e: e["name"])
    out["isdir"] = {rel: source.isdir(rel) for rel in (docs, docs + "\\notes.txt", "nope")}
    out["isfile"] = {rel: source.isfile(rel) for rel in (docs, docs + "\\notes.txt", "nope")}
    out["size"] = {rel: source.size(rel) for rel in (
        docs + "\\big.bin", docs + "\\notes.txt", docs + "\\sparse.dat")}
    out["times"] = {rel: source._times(rel) for rel in (
        docs + "\\big.bin", docs + "\\notes.txt", "Users\\tester\\NTUSER.DAT")}
    out["user_profiles"] = sorted(list(p) for p in source.user_profiles())
    out["walk_files"] = sorted([r, s] for r, s in source.walk_files("Users\\tester\\AppData"))
    found, folders, unreadable, capped = source.search("*.txt", "Users")
    out["search"] = sorted("%s\\%s" % (f, e["name"]) for f, e in found)
    copies = {}
    for rel in (docs + "\\notes.txt", docs + "\\compressed.txt", docs + "\\sparse.dat",
                "Windows\\Prefetch\\CALC.EXE-77EF9DB4.pf"):
        dest = os.path.join(tmp, "copy", rel.replace("\\", "_"))
        ok, method, detail = source.copy_file(rel, dest)
        copies[rel] = {"ok": ok, "method": method,
                       "sha1": _sha1_file(dest) if ok and os.path.exists(dest) else None,
                       "times": detail.get("times"),
                       "shadow_copy_id": detail.get("shadow_copy_id"),
                       "shadow_copy_created_utc": detail.get("shadow_copy_created_utc"),
                       "error": detail.get("error")}
    out["copy_file"] = copies
    hive = source.hive_file("Users\\tester\\NTUSER.DAT")
    out["hive_file"] = _sha1_file(hive) if hive else None
    # named streams, through the source's accessor, as the collector reads them
    out["streams"] = {}
    for path in ("/Users/tester/Documents/notes.txt:hidden",
                 "/Users/tester/Documents/notes.txt:Zone.Identifier",
                 "/Users/tester/Documents/big.bin:payload",
                 "/Users/tester/Desktop:folderstream"):
        out["streams"][path] = _stream_read(source.accessor, path, tmp)
    return out


def observe_sources(images, work):
    """ImageSource over the image, and HiddenShadowSource - the Sentinel
    agent's shadow-copy session (crow_eye.open_shadow_copy) - over the same
    NTFS partition handed in as the snapshot stream."""
    _chain()
    from Artifacts_Collectors.app_acquisition import sources
    from Artifacts_Collectors import shadow_copies
    path = images[SHADOW_IMAGE][0]
    out = {}
    tmp = tempfile.mkdtemp(prefix="src_", dir=work)
    try:
        src = sources.ImageSource(path, SHADOW_PARTITION)
        try:
            out["image_source"] = _source_calls(src, os.path.join(tmp, "image"))
        finally:
            src.close()
    except Exception as exc:
        out["image_source"] = {"error": _err(exc)}

    # the partition's place on the disk as Windows created it (the build's
    # manifest), not as a reader under test reports it
    offset, size = windows_partition(SHADOW_IMAGE, SHADOW_PARTITION)
    store = FakeStore(path, offset, size, SHADOW_COPY)
    raw = FakeRawVolume()
    saved = (shadow_copies.raw_volume, shadow_copies.find_store)
    shadow_copies.raw_volume = lambda letter: raw
    shadow_copies.find_store = lambda volume, shadow_id=None, index=None: store
    try:
        # Sentinel agent/sentinel_agent/crow_eye.py open_shadow_copy, verbatim
        session = sources.HiddenShadowSource({"volume": SHADOW_COPY["volume"],
                                              "shadow_id": SHADOW_COPY["shadow_id"]})
        try:
            out["shadow_kind"] = type(session).__name__
            out["shadow_session"] = _source_calls(session, os.path.join(tmp, "shadow"))
            out["shadow_session"]["store_opened"] = store.opened
        finally:
            session.close()
        out["shadow_raw_closed"] = raw.closed
    except Exception as exc:
        out["shadow_session"] = {"error": _err(exc), "trace": traceback.format_exc()[-1500:]}
    finally:
        shadow_copies.raw_volume, shadow_copies.find_store = saved
        shutil.rmtree(tmp, ignore_errors=True)
    return out


# --------------------------------------------------------------------------
# Robustness
# --------------------------------------------------------------------------

def observe_damaged(case, key, paths, number, work):
    """What the chain does with one damaged image. Every call is caught; an
    exception is recorded with its type and words."""
    ImageParser, _fsa = _chain()
    src = chain_source(key, paths)
    out = {"image": os.path.basename(paths[0])}
    try:
        parts = ImageParser().list_partitions(src)
        out["list_partitions"] = [_partition_out(p) for p in parts]
    except Exception as exc:
        out["list_partitions"] = {"error": _err(exc)}
    from Artifacts_Collectors.app_acquisition import sources
    try:
        s = sources.ImageSource(src, number)
        try:
            rows = s.entries("")
            out["image_source"] = {"opened": True, "root": sorted(e["name"] for e in rows),
                                   "refusal": s.refusal("")}
            dest = os.path.join(work, "dmg_" + case + ".bin")
            ok, _m, detail = s.copy_file("Windows\\System32\\config\\SYSTEM", dest)
            out["image_source"]["copy"] = {"ok": ok, "error": detail.get("error"),
                                           "sha1": _sha1_file(dest) if ok and os.path.exists(dest) else None}
        finally:
            s.close()
    except Exception as exc:
        out["image_source"] = {"error": _err(exc)}
    from Artifacts_Collectors.Forensics_Image_parsing.image_collection_wrapper import \
        ImageCollectionCoordinator
    case_dir = tempfile.mkdtemp(prefix="dmgcase_", dir=work)
    here = os.getcwd()
    os.chdir(case_dir)
    try:
        c = ImageCollectionCoordinator(case_dir, calculate_hashes=True, validate_artifacts=False)
        summary = c.collect_from_image(src, [number], artifact_type_filter=None)
        out["collect"] = {
            "returned": True,
            "collected": sorted([a.source_path, a.collection_status, a.file_hash or None]
                                for a in summary.artifacts or []),
            "errors": dict((a.source_path, a.error_message) for a in summary.artifacts or []
                           if a.error_message),
            "issues": [{"code": getattr(i, "code", None), "text": str(getattr(i, "detail", "") or i)}
                       for i in c.session_issues]}
    except Exception as exc:
        out["collect"] = {"error": _err(exc)}
    finally:
        os.chdir(here)
    meta = os.path.join(case_dir, "partition_info.json")
    if os.path.exists(meta):
        with open(meta, encoding="utf-8") as fh:
            out["partition_info"] = json.load(fh).get("partitions")
    out["preflight"] = observe_preflight(paths)
    out["integrity"] = observe_integrity(paths)
    out["integrity_raw"] = integrity_raw(paths)
    return out


def integrity_raw(paths):
    """check_image's whole record but the segment list (revision 3)."""
    from Artifacts_Collectors.Forensics_Image_parsing import image_integrity as ii
    try:
        facts = ii.check_image(list(paths))
    except Exception as exc:
        return {"error": _err(exc)}
    return dict((k, v) for k, v in facts.items() if k != "segments")


def _recheck_look(paths, work, tag):
    """One reading of an E01 in this process: SYSTEM through ImageSource, the
    integrity record, and a collection."""
    from Artifacts_Collectors.app_acquisition import sources
    from Artifacts_Collectors.Forensics_Image_parsing.image_collection_wrapper import \
        ImageCollectionCoordinator
    rec = {}
    try:
        s = sources.ImageSource(paths[0], 1)
        try:
            dest = os.path.join(work, "recheck_%s.bin" % tag)
            ok, _m, detail = s.copy_file("Windows\\System32\\config\\SYSTEM", dest)
            rec["copy"] = {"ok": ok, "error": detail.get("error"),
                           "sha1": _sha1_file(dest) if ok and os.path.exists(dest) else None}
        finally:
            s.close()
    except Exception as exc:
        rec["copy"] = {"error": _err(exc)}
    rec["integrity"] = integrity_raw(paths)
    case_dir = tempfile.mkdtemp(prefix="recheck_", dir=work)
    here = os.getcwd()
    os.chdir(case_dir)
    try:
        c = ImageCollectionCoordinator(case_dir, calculate_hashes=True, validate_artifacts=False)
        summary = c.collect_from_image(paths[0], [1], artifact_type_filter=None)
        rec["collected"] = sorted([a.source_path, a.collection_status, a.file_hash or None]
                                  for a in summary.artifacts or [])
    except Exception as exc:
        rec["collected"] = {"error": _err(exc)}
    finally:
        os.chdir(here)
    return rec


def observe_recheck_same_key(paths, good_paths, work):
    """R-M2b: the cache of corrupt chunks is a hint. In one process: a corrupt
    E01 whose files carry the good files' modification times is refused; the
    good files copied over it with copy2 (path, size and modification time all
    as before) read; the corrupt bytes put back (times again the good ones) are
    refused, and refused again on a second reading."""
    _chain()
    import time

    def same_times(dst, src):
        st = os.stat(src)
        os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))

    bad = [p + ".bad" for p in paths]
    for p, b, g in zip(paths, bad, good_paths):
        shutil.copyfile(p, b)
        same_times(p, g)
    keys = {"corrupt": [os.stat(p).st_mtime_ns for p in paths]}
    out = {"corrupt": _recheck_look(paths, work, "s_corrupt")}
    time.sleep(0.05)
    for p, g in zip(paths, good_paths):
        shutil.copy2(g, p)
    keys["mended"] = [os.stat(p).st_mtime_ns for p in paths]
    out["mended"] = _recheck_look(paths, work, "s_mended")
    for p, b, g in zip(paths, bad, good_paths):
        shutil.copyfile(b, p)
        same_times(p, g)
    keys["corrupt_again"] = [os.stat(p).st_mtime_ns for p in paths]
    out["corrupt_again"] = _recheck_look(paths, work, "s_corrupt_again")
    out["corrupt_still"] = _recheck_look(paths, work, "s_corrupt_still")
    out["same_key"] = keys["corrupt"] == keys["mended"] == keys["corrupt_again"] and \
        [os.path.getsize(p) for p in paths] == [os.path.getsize(g) for g in good_paths]
    return out


def observe_split_unequal(paths, work):
    """LOW (b): pieces of unequal size, the run starting after .002, opened as
    raw by hand: the stream's size, and what list_partitions makes of it."""
    ImageParser, _fsa = _chain()
    out = {"present_bytes": sum(os.path.getsize(p) for p in paths)}
    for form, src in (("list", list(paths)), ("piece", paths[0])):
        rec = {}
        try:
            strategy = ImageParser().get_strategy(format_name="RAW")
            rec["opened"] = bool(strategy._open_image(src))
            img = strategy.get_img_info() if rec["opened"] else None
            if img is not None:
                img.seek(0, 2)
                rec["size"] = img.tell()
            strategy._close_image()
        except Exception as exc:
            rec["open_error"] = _err(exc)
        try:
            rec["partitions"] = [_partition_out(p) for p in
                                 ImageParser().list_partitions(src, format_name="RAW")]
        except Exception as exc:
            rec["partitions"] = {"error": _err(exc)}
        out[form] = rec
    return out


VERIFY_LIMIT = None         # set by lic_runner --verify-limit


def apply_verify_limit():
    """Set VERIFY_ALL_LIMIT in every loaded copy of the chain's modules: the
    image window imports image_integrity under its bare name too, a second
    module object with its own constant. [module names set]"""
    done = []
    if VERIFY_LIMIT is None:
        return done
    for name, mod in list(sys.modules.items()):
        if mod is not None and name.rsplit(".", 1)[-1] in ("image_integrity", "disk_streams") \
                and hasattr(mod, "VERIFY_ALL_LIMIT"):
            mod.VERIFY_ALL_LIMIT = VERIFY_LIMIT
            done.append(name)
    return sorted(done)


def observe_custody_record(paths, work):
    """LOW (a): the image window's collection worker begins the case's
    chain-of-custody record with check_image; its warnings must be warning
    lines of the record. The worker's run() is called as it is (no thread),
    its extraction (_run) replaced by nothing."""
    _chain()
    import glob
    import importlib
    from Artifacts_Collectors.Forensics_Image_parsing import image_parsing_dialog as dlg
    for bare in ("image_integrity", "disk_streams"):       # as the worker imports them
        try:
            importlib.import_module(bare)
        except Exception:
            pass
    case = tempfile.mkdtemp(prefix="custody_", dir=work)
    out = {"verify_limit_set": apply_verify_limit()}
    worker = dlg.CollectionWorker(case, paths[0], [1])
    worker._run = lambda: None
    worker.run()
    records = sorted(glob.glob(os.path.join(case, "logs", "custody_*.json")))
    records = [r for r in records if "ledger" not in os.path.basename(r)]
    out["records"] = len(records)
    if records:
        with open(records[-1], encoding="utf-8") as fh:
            data = json.load(fh)
        out["warnings"] = data.get("warnings")
        out["image_warnings"] = (data.get("image") or {}).get("warnings")
    return out


def observe_recheck(paths, good_paths, work):
    """R-M2: one process reads a corrupt E01, the segment is mended in place
    (the intact image's copied over it: same size, new modification time),
    and the image is read again; then the reverse (mended -> corrupt again)."""
    _chain()
    from Artifacts_Collectors.app_acquisition import sources
    from Artifacts_Collectors.Forensics_Image_parsing.image_collection_wrapper import \
        ImageCollectionCoordinator
    import time
    bad = [p + ".bad" for p in paths]
    for p, b in zip(paths, bad):
        shutil.copyfile(p, b)

    def look(tag):
        return _recheck_look(paths, work, tag)

    out = {"corrupt": look("corrupt")}
    time.sleep(0.05)
    for p, g in zip(paths, good_paths):
        shutil.copyfile(g, p)
    out["mended"] = look("mended")
    time.sleep(0.05)
    for p, b in zip(paths, bad):
        shutil.copyfile(b, p)
    out["corrupt_again"] = look("corrupt_again")
    return out


def observe_split_first(paths, work):
    """LOW (revision 3): a split raw whose first piece is missing, opened as
    raw by hand (the format chosen in the image window), as the list and as
    the one piece the analyst points at."""
    ImageParser, _fsa = _chain()
    out = {}
    for form, src in (("list", list(paths)), ("piece", paths[0])):
        try:
            parts = ImageParser().list_partitions(src, format_name="RAW")
            out[form] = [_partition_out(p) for p in parts]
        except Exception as exc:
            out[form] = {"error": _err(exc)}
    return out


def observe_partial(case, key, paths, number, file_path, folder, work):
    """M2: a read that fails part-way, through every path that copies files
    out of an image. What is left on disk, and what said so."""
    ImageParser, FileSystemAccessor = _chain()
    from Artifacts_Collectors.app_acquisition import sources
    from Artifacts_Collectors.Forensics_Image_parsing.image_collection_wrapper import \
        ImageCollectionCoordinator
    src = chain_source(key, paths)
    parser = ImageParser()
    part = next(p for p in parser.list_partitions(src) if p.partition_number == number)
    strategy = parser.get_strategy(file_source=src)
    strategy._open_image(src)
    acc = FileSystemAccessor(strategy.get_img_info())
    out = {"opened": acc.open_partition(part.start_offset)}
    base = tempfile.mkdtemp(prefix="partial_", dir=work)

    def left(root):
        """Files left under `root`: [path in the volume, bytes, bytes the volume says]."""
        rows = []
        for top, _dirs, names in os.walk(root):
            for n in names:
                full = os.path.join(top, n)
                rel = "/" + os.path.relpath(full, root).replace("\\", "/")
                try:
                    want = acc.fs_info.get(folder.rstrip("/") + rel).stat().st_size
                except Exception:
                    want = None
                rows.append([rel, os.path.getsize(full), want])
        return sorted(rows)

    # 1 FileSystemAccessor.read_file_streaming, one file
    dest = os.path.join(base, "single.bin")
    try:
        n = acc.read_file_streaming(file_path, dest, compact=False)
        out["read_file_streaming"] = {"raised": False, "bytes": n}
    except Exception as exc:
        out["read_file_streaming"] = {"raised": True, "error": _err(exc)}
    out["read_file_streaming"]["left"] = os.path.getsize(dest) if os.path.exists(dest) else None
    # 2 ImageSource.copy_file
    try:
        s = sources.ImageSource(src, number)
        try:
            dest2 = os.path.join(base, "source.bin")
            ok, _m, detail = s.copy_file(file_path.strip("/").replace("/", "\\"), dest2)
            out["copy_file"] = {"ok": ok, "error": detail.get("error"),
                                "left": os.path.getsize(dest2) if os.path.exists(dest2) else None}
        finally:
            s.close()
    except Exception as exc:
        out["copy_file"] = {"error": _err(exc)}
    # 3 the collector's tree copy (browser profiles, AI agent folders)
    case_dir = tempfile.mkdtemp(prefix="pcase_", dir=work)
    here = os.getcwd()
    os.chdir(case_dir)
    try:
        coll = ImageCollectionCoordinator(case_dir, calculate_hashes=True,
                                          validate_artifacts=False).artifact_collector
        vol_root = os.path.join(base, "tree")
        try:
            files, size, failed = coll._copy_tree(acc, folder, vol_root, True,
                                                  lambda _n, _c: False, None)
            out["copy_tree"] = {"files": files, "failed": failed}
        except Exception as exc:
            out["copy_tree"] = {"error": _err(exc)}
        out.setdefault("copy_tree", {})["left"] = left(os.path.join(vol_root, *folder.strip("/").split("/"))) \
            if folder.strip("/") else left(vol_root)
    finally:
        os.chdir(here)
    # 4 FileSystemAccessor.read_directory_recursive
    rec_root = os.path.join(base, "recursive")
    try:
        count = acc.read_directory_recursive(folder, rec_root)
        out["read_directory_recursive"] = {"files": count}
    except Exception as exc:
        out["read_directory_recursive"] = {"error": _err(exc)}
    out["read_directory_recursive"]["left"] = left(rec_root)
    strategy._close_image()
    return out


def observe_short_names(images, work):
    """L4: FAT 8.3 short names looked up as dissect.fat looked them up."""
    ImageParser, FileSystemAccessor = _chain()
    tmp = tempfile.mkdtemp(prefix="short_", dir=work)
    out = {}
    for key, number, short, long_ in (
            ("win-mbr-raw", 2, "/photos/HOLIDA~1.JPG", "/photos/Holiday Photo 01.jpg"),
            ("win-mbr-raw", 2, "/PHOTOS/HOLIDA~1.JPG", "/photos/Holiday Photo 01.jpg"),
            ("win-gpt-raw", 1, "/LONGFI~1.TXT", "/Long File Name Test.txt"),
            ("win-gpt-raw", 1, "/longfi~1.txt", "/Long File Name Test.txt")):
        src = chain_source(key, images[key])
        parser = ImageParser()
        part = next(p for p in parser.list_partitions(src) if p.partition_number == number)
        strategy = parser.get_strategy(file_source=src)
        strategy._open_image(src)
        acc = FileSystemAccessor(strategy.get_img_info())
        acc.open_partition(part.start_offset)
        rec = {"exists": acc.file_exists(short)}
        try:
            rec["size"] = acc.fs_info.get(short).stat().st_size
        except Exception as exc:
            rec["size_error"] = _err(exc)
        rec["content"] = _stream_read(acc, short, tmp)
        rec["long_content"] = _stream_read(acc, long_, tmp)
        out["%s %s" % (key, short)] = rec
        strategy._close_image()
    return out


def _private_prefixes():
    """Folders whose names say whose machine this is: the temp folder, the
    home folder and the tree itself. Never written into a record."""
    out = set()
    for p in (tempfile.gettempdir(), os.path.expanduser("~"), CROW_EYE):
        if p and len(p) > 3:
            p = os.path.abspath(p)
            out.add(p)
            try:
                out.add(os.path.realpath(p))
            except OSError:
                pass
    return sorted(out, key=len, reverse=True)


def scrub(text):
    """`text` (JSON or plain) with every private folder replaced by <local>."""
    for p in _private_prefixes():
        for form in (p, p.replace("\\", "/"), p.replace("\\", "\\\\"),
                     p.replace("\\", "\\\\\\\\")):
            for variant in (form, form.lower(), form.upper()):
                text = text.replace(variant, "<local>")
    return text


def dump(obj, path):
    text = scrub(json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True, default=str))
    with open(path, "w", encoding="ascii") as fh:
        fh.write(text)


# --------------------------------------------------------------------------
# The golden, and comparing an observation with it
# --------------------------------------------------------------------------

def load_golden():
    with open(GOLDEN, encoding="ascii") as fh:
        return json.load(fh)


def _walk_to(doc, at):
    for step in at:
        doc = doc[step]
    return doc


def _rename(vol, old, new):
    """Rename an entry (and everything under it) in one volume's record."""
    ents = vol.get("entries", {})
    for path in sorted(list(ents)):
        if path == old or path.startswith(old + "/"):
            ents[new + path[len(old):]] = ents.pop(path)
    listing = vol.get("listing", {})
    for path in sorted(list(listing)):
        if path == old or path.startswith(old + "/"):
            listing[new + path[len(old):]] = listing.pop(path)
    parent = old.rsplit("/", 1)[0] or "/"
    old_name, new_name = old.rsplit("/", 1)[1], new.rsplit("/", 1)[1]
    if isinstance(listing.get(parent), list):
        listing[parent] = sorted(new_name if n == old_name else n for n in listing[parent])
    if isinstance(vol.get("root_listing"), list):
        vol["root_listing"] = sorted(new if n == old else n for n in vol["root_listing"])


def expected(golden, current_chain):
    """The golden as a chain must give it back. The golden holds the true
    values; for the CURRENT chain (the open run) its known defects - the
    "corrections" - are put back, so the open run proves everything else."""
    import copy
    doc = copy.deepcopy(golden)
    if not current_chain:
        return doc
    for c in golden.get("corrections", []):
        if c.get("op") == "rename":
            _rename(_walk_to(doc, c["at"]), c["new"], c["old"])
        else:
            _walk_to(doc, c["at"][:-1])[c["at"][-1]] = copy.deepcopy(c["current_chain"])
    return doc


def ignored_entries(golden, key, number):
    return {e["path"] for e in golden.get("excluded", [])
            if e.get("kind") == "entry" and e["image"] == key
            and str(e["volume"]) == str(number)}


def _time(rec, field):
    ns = rec.get(field + "_ns")
    if ns is not None:
        return ns / 1e9
    return rec.get(field)


def _times_differ(a, b):
    if a is None or b is None:
        return (a is None) != (b is None)
    return abs(float(a) - float(b)) > TIME_TOLERANCE


def compare_volume(tag, exp, obs, fs, ignore=()):
    """Field by field, keyed on the path in the volume."""
    diffs = []
    if bool(obs.get("opened")) != bool(exp.get("opened")):
        return ["%s: opened %s, golden %s" % (tag, obs.get("opened"), exp.get("opened"))]
    if not exp.get("opened"):
        return diffs
    ign_names = {}
    for p in ignore:
        parent, name = (p.rsplit("/", 1)[0] or "/"), p.rsplit("/", 1)[1]
        ign_names.setdefault(parent, set()).add(name)
    olist = obs.get("listing", {})
    for d, names in exp.get("listing", {}).items():
        if not isinstance(names, list):
            continue
        got = olist.get(d)
        if not isinstance(got, list):
            diffs.append("%s %s: not listed (%s)" % (tag, d, got))
            continue
        got = sorted(n for n in got if n not in ign_names.get(d, ()))
        if got != sorted(names):
            diffs.append("%s %s: listing differs in %s" % (tag, d, sorted(set(got) ^ set(names))))
    oents = obs.get("entries", {})
    for path, e in exp.get("entries", {}).items():
        if path in ignore:
            continue
        o = oents.get(path)
        if o is None:
            diffs.append("%s %s: missing" % (tag, path))
            continue
        if "lookup_error" in e:
            continue
        if "lookup_error" in o:
            diffs.append("%s %s: cannot be looked up: %s" % (tag, path, o["lookup_error"]))
            continue
        if e.get("link") is not None or o.get("link") is not None:
            if e.get("link") != o.get("link"):
                diffs.append("%s %s: link %r, golden %r" % (tag, path, o.get("link"), e.get("link")))
        if e.get("dir") is not None and bool(o.get("dir")) != bool(e.get("dir")):
            diffs.append("%s %s: dir %s, golden %s" % (tag, path, o.get("dir"), e.get("dir")))
        if "stat_error" not in e:
            if "stat_error" in o:
                diffs.append("%s %s: stat failed: %s" % (tag, path, o["stat_error"]))
            else:
                if not e.get("dir") and e.get("link") is None and o.get("size") != e.get("size"):
                    diffs.append("%s %s: size %s, golden %s" % (tag, path, o.get("size"), e.get("size")))
                if fs in ("NTFS", "EXT") and o.get("ino") != e.get("ino"):
                    diffs.append("%s %s: entry number %s, golden %s"
                                 % (tag, path, o.get("ino"), e.get("ino")))
                fields = TIME_FIELDS if fs != "FAT" else ("mtime",)
                for f in fields:
                    if _times_differ(_time(o, f), _time(e, f)):
                        diffs.append("%s %s: %s %s, golden %s" % (tag, path, f, _time(o, f), _time(e, f)))
        ec, oc = e.get("content"), o.get("content")
        if ec is not None and "sha1" in ec:
            if not oc or oc.get("sha1") != ec["sha1"] or oc.get("bytes") != ec["bytes"] \
                    or oc.get("head") != ec["head"]:
                diffs.append("%s %s: content %s, golden %s bytes sha1 %s" % (
                    tag, path, oc, ec["bytes"], ec["sha1"]))
        for sname, es in (e.get("streams") or {}).items():
            if "sha1" not in (es or {}):
                continue
            os_ = (o.get("streams") or {}).get(sname)
            if not os_ or os_.get("sha1") != es["sha1"] or os_.get("bytes") != es["bytes"]:
                diffs.append("%s %s:%s: stream %s, golden %s bytes sha1 %s" % (
                    tag, path, sname, os_, es["bytes"], es["sha1"]))
    for f in ("root_listing", "exists", "case_blind"):
        ev, ov = exp.get(f), obs.get(f)
        if f == "root_listing" and ev is not None and ov is not None:
            drop = {"/" + n for n in ign_names.get("/", ())}
            ev = [x for x in ev if x not in drop]
            ov = [x for x in ov if x not in drop]
        if ev != ov:
            diffs.append("%s accessor %s: %s, golden %s" % (tag, f, ov, ev))
    return diffs


PARTITION_FIELDS = ("offset", "size", "file_system", "boot_kind", "has_windows",
                    "verified", "bootable", "description")


def compare_partitions(key, exp, obs):
    diffs = []
    eparts = {p["number"]: p for p in exp.get("partitions", [])}
    oparts = {p["number"]: p for p in obs.get("partitions", []) or []}
    if sorted(eparts) != sorted(oparts):
        diffs.append("%s: partitions %s, golden %s" % (key, sorted(oparts), sorted(eparts)))
    for n, ep in eparts.items():
        op = oparts.get(n)
        if op is None:
            continue
        for f in PARTITION_FIELDS:
            if f == "description" and ep.get(f) is None:
                continue
            if op.get(f) != ep.get(f):
                diffs.append("%s partition %s: %s %r, golden %r" % (key, n, f, op.get(f), ep.get(f)))
    return diffs


def compare_image(key, exp, obs, golden):
    diffs = []
    if obs.get("format") != exp.get("format"):
        diffs.append("%s: format %s, golden %s" % (key, obs.get("format"), exp.get("format")))
    if "partitions_error" in obs:
        return diffs + ["%s: list_partitions raised %s" % (key, obs["partitions_error"])]
    diffs += compare_partitions(key, exp, obs)
    eparts = {p["number"]: p for p in exp.get("partitions", [])}
    if obs.get("media") != exp.get("media"):
        diffs.append("%s: media %s, golden %s" % (key, obs.get("media"), exp.get("media")))
    for n, ev in exp.get("volumes", {}).items():
        ov = obs.get("volumes", {}).get(n)
        if ov is None:
            diffs.append("%s volume %s: not opened at all" % (key, n))
            continue
        fs = eparts.get(int(n), {}).get("file_system")
        diffs += compare_volume("%s p%s" % (key, n), ev, ov, fs, ignored_entries(golden, key, n))
    for section in ("integrity", "preflight"):
        if obs.get(section) != exp.get(section):
            diffs.append("%s %s: %s, golden %s" % (key, section, obs.get(section), exp.get(section)))
    ec, oc = exp.get("collection"), obs.get("collection")
    if ec is not None or oc is not None:
        for f in ("partitions", "artifacts", "issues", "partition_info", "parsed",
                  "prefetch_rows", "error"):
            if (ec or {}).get(f) != (oc or {}).get(f):
                diffs.append("%s collection %s: %s, golden %s" % (
                    key, f, (oc or {}).get(f), (ec or {}).get(f)))
    return diffs


def _iso_differ(a, b):
    import datetime as _dt
    if a is None or b is None:
        return (a is None) != (b is None)
    try:
        return abs((_dt.datetime.fromisoformat(a) - _dt.datetime.fromisoformat(b))
                   .total_seconds()) > TIME_TOLERANCE
    except Exception:
        return a != b


def compare_source(tag, exp, obs):
    """ImageSource / the shadow-copy session, call by call."""
    if "error" in obs:
        return ["%s: raised %s" % (tag, obs["error"])]
    diffs = []
    for f in ("describe", "tag", "listdir", "entries", "isdir", "isfile", "size",
              "user_profiles", "walk_files", "search", "hive_file"):
        if json.dumps(obs.get(f), sort_keys=True) != json.dumps(exp.get(f), sort_keys=True):
            diffs.append("%s %s: %s, golden %s" % (tag, f, obs.get(f), exp.get(f)))
    for path, es in (exp.get("streams") or {}).items():
        os_ = (obs.get("streams") or {}).get(path) or {}
        if "sha1" in es and (os_.get("sha1"), os_.get("bytes")) != (es["sha1"], es["bytes"]):
            diffs.append("%s stream %s: %s, golden %s" % (tag, path, os_, es))
    for rel, et in (exp.get("times") or {}).items():
        ot = (obs.get("times") or {}).get(rel) or {}
        for k, v in (et or {}).items():
            if k == "size":
                if ot.get(k) != v:
                    diffs.append("%s times %s size %s, golden %s" % (tag, rel, ot.get(k), v))
            elif _iso_differ(ot.get(k), v):
                diffs.append("%s times %s %s %s, golden %s" % (tag, rel, k, ot.get(k), v))
    for rel, ec in (exp.get("copy_file") or {}).items():
        oc = (obs.get("copy_file") or {}).get(rel) or {}
        for k in ("ok", "method", "sha1", "shadow_copy_id", "shadow_copy_created_utc"):
            if oc.get(k) != ec.get(k):
                diffs.append("%s copy_file %s %s %s, golden %s" % (tag, rel, k, oc.get(k), ec.get(k)))
        for k, v in (ec.get("times") or {}).items():
            got = (oc.get("times") or {}).get(k)
            if (k == "size" and got != v) or (k != "size" and _iso_differ(got, v)):
                diffs.append("%s copy_file %s times %s %s, golden %s" % (tag, rel, k, got, v))
    return diffs


# --------------------------------------------------------------------------
# The test session: images materialised once, each run in a child, cached
# --------------------------------------------------------------------------

_SESSION = {}


def session():
    """(root, {key: paths}, {case: (key, paths, partition)}) for this process."""
    if "root" not in _SESSION:
        import atexit
        root = tempfile.mkdtemp(prefix="lic_tests_")
        atexit.register(shutil.rmtree, root, True)
        images = materialise(root)
        cases = damaged(root, images)
        with open(os.path.join(root, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"images": images,
                       "damaged": {k: [v[0], v[1], v[2]] for k, v in cases.items()}}, fh)
        _SESSION.update(root=root, images=images, damaged=cases)
    return _SESSION["root"], _SESSION["images"], _SESSION["damaged"]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _check_engine(tree):
    """None when `tree` holds e19fbfe's image chain, else why not."""
    for rel, want in OLD_ENGINE_FILES.items():
        path = os.path.join(tree, *rel.split("/"))
        if not os.path.isfile(path):
            return "%s is not in %s" % (rel, os.path.basename(os.path.dirname(tree)))
        if _sha256(path) != want:
            return "%s in %s is not e19fbfe's" % (rel, os.path.basename(os.path.dirname(tree)))
    return None


def find_old_engine():
    """(Crow-Eye folder of the e19fbfe snapshot, None) or (None, why not)."""
    named = os.environ.get("LIC_OLD_ENGINE")
    candidates = []
    if named:
        candidates += [named, os.path.join(named, "Crow-Eye")]
    here = os.path.dirname(CROW_EYE)                  # the repository root
    for _ in range(4):
        candidates.append(os.path.join(here, OLD_ENGINE_NAME, "Crow-Eye"))
        here = os.path.dirname(here)
    for tree in candidates:
        if os.path.isdir(os.path.join(tree, "Artifacts_Collectors")):
            why = _check_engine(tree)
            if why is None:
                return tree, None
            return None, why
    return None, ("no snapshot of the e19fbfe engine (%s) beside the repository, and "
                  "LIC_OLD_ENGINE is not set" % OLD_ENGINE_NAME)


def old_engine():
    """(a private copy of the e19fbfe engine for the open run, None), or
    (None, why not). The snapshot itself is only read: no bytecode or state
    file of a run can land in it."""
    if "old_engine" not in _SESSION:
        tree, why = find_old_engine()
        copy = None
        if tree is not None:
            why = cannot_import(OLD_ENGINE_MODULES,
                                "dissect.target and what it needs, for the old chain only")
            if why is not None:
                tree = None
        if tree is not None:
            root, _images, _cases = session()
            copy = os.path.join(root, "old-engine", "Crow-Eye")
            shutil.copytree(tree, copy, ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", "crow_eye_venv", "node_modules"))
            why = _check_engine(copy)
            if why is not None:
                copy = None
        _SESSION["old_engine"] = (copy, why)
    return _SESSION["old_engine"]


def skip_unless_old_engine():
    """The open run's tests skip, saying why, where the e19fbfe engine is not."""
    import unittest
    engine, why = old_engine()
    if engine is None:
        raise unittest.SkipTest("the open run needs the e19fbfe engine: %s" % why)


def import_errors(names):
    """{name: "Type: text"} for each module of `names` that a run cannot
    import; {} when every one imports. Tried in a child started as the runs
    are (-I -B, lic_runner.py --probe), so a module only the user's site or
    the parent's path could give counts as missing, as it is for a run. A
    probe that does not finish is an error, never a reason to skip. Cached
    per process."""
    import subprocess
    key = ("import_errors", tuple(names))
    if key not in _SESSION:
        proc = subprocess.run([sys.executable, "-I", "-B", RUNNER, "--probe"] + list(names),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
        text = proc.stdout.decode("utf-8", "replace")
        lines = [ln for ln in text.splitlines() if ln.startswith("LIC-PROBE ")]
        if proc.returncode != 0 or not lines:
            raise RuntimeError("the import probe did not finish (exit %s):\n%s"
                               % (proc.returncode, say(text.splitlines()[-15:])))
        _SESSION[key] = json.loads(lines[-1][len("LIC-PROBE "):])
    return dict(_SESSION[key])


def _not_installed(name, error):
    """True when `error` says `name` itself (or a package it is in) is absent,
    not that it is there and failed to load."""
    prefix = "ModuleNotFoundError: No module named '"
    if not error.startswith(prefix):
        return False
    absent = error[len(prefix):].split("'", 1)[0]
    return name == absent or name.startswith(absent + ".")


def cannot_import(names, where):
    """None when a run can import every module of `names`, else one ASCII
    sentence naming each one it cannot and why, and `where` it comes from."""
    errors = import_errors(names)
    absent = [n for n in names if n in errors and _not_installed(n, errors[n])]
    broken = {}
    for n in names:
        if n in errors and n not in absent:
            broken.setdefault(errors[n], []).append(n)
    if not absent and not broken:
        return None
    parts = []
    if absent:
        parts.append("%s not installed" % ", ".join(absent))
    for error, mods in sorted(broken.items()):
        parts.append("%s cannot be imported (%s)" % (", ".join(mods), error))
    return say(["%s (%s)" % ("; ".join(parts), where)])


def skip_unless_readers():
    """A blocked run's test skips, naming the reader, where a pinned reader of
    this tree's chain cannot be imported. Where every one can, nothing changes:
    the test runs exactly as before."""
    import unittest
    why = cannot_import(READERS, REQUIREMENTS)
    if why is not None:
        raise unittest.SkipTest(why)


def run(blocked, what, timeout=1200, extra=()):
    """lic_runner.py in a child process. blocked: the shipped condition, this
    tree's chain with no AGPL module importable. open: the chain the golden
    was captured from (old_engine, with dissect), so that the proof that the
    golden is right never depends on this tree; {"skipped": why} where that
    engine is not here. Cached per process. A crash or a hang is a result too
    ("crashed", "timed_out"). A blocked run skips the calling test, naming the
    reader, where a pinned reader cannot be imported (skip_unless_readers)."""
    import subprocess
    if blocked:
        skip_unless_readers()
    key = (bool(blocked), tuple(what), tuple(extra))
    if key in _SESSION:
        return _SESSION[key]
    engine = CROW_EYE
    if not blocked:
        engine, why = old_engine()
        if engine is None:
            _SESSION[key] = {"skipped": why}
            return _SESSION[key]
    root, _images, _cases = session()
    name = "%s-%s%s" % ("blocked" if blocked else "open",
                        "-".join(w.replace(":", "_") for w in what),
                        "-x" + "-".join(str(e).strip("-") for e in extra) if extra else "")
    out = os.path.join(root, name + ".json")
    cmd = [sys.executable, "-I", "-B", RUNNER, "--root", root, "--out", out,
           "--golden", GOLDEN, "--engine", engine]
    if blocked:
        cmd.insert(4, "--block-agpl")
    cmd += list(extra) + list(what)
    result = {}
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=timeout, cwd=root)
        result["returncode"] = proc.returncode
        result["output_tail"] = proc.stdout[-4000:].decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        result["timed_out"] = True
        result["output_tail"] = (exc.stdout or b"")[-4000:].decode("utf-8", "replace")
    if os.path.exists(out):
        with open(out, encoding="ascii") as fh:
            result.update(json.load(fh))
    elif not result.get("timed_out"):
        result["crashed"] = True
    _SESSION[key] = result
    return result


def say(lines, limit=40):
    """Differences as one ASCII message."""
    lines = list(lines)
    text = "\n".join(lines[:limit])
    if len(lines) > limit:
        text += "\n... and %d more" % (len(lines) - limit)
    return text.encode("ascii", "backslashreplace").decode("ascii")

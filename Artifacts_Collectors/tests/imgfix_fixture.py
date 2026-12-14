"""Round IMGFIX (0.2.47): the images the IMGFIX tests run the chain over.

Every synthetic image here is made from round LIC's Windows-written disks
(lic_images/windows-images.tar.gz: partitioned, formatted and filled by
Windows' own drivers), by byte operations only - no reader under test (libyal,
dissect, Crow-Eye's own) writes or checks a byte of it:

  two-ntfs.raw   an MBR disk of two primary NTFS partitions, as a Windows
                 machine's disk with a System Reserved partition is:
                   1  win-mbr's logical NTFS "LICDATA" (Data/, no Windows
                      folder, no USN journal)
                   2  win-gpt's NTFS "LICNTFS" (the synthetic Windows tree, the
                      USN journal on)
                 Both have a $MFT and a $Secure:$SDS; only partition 2 a
                 $UsnJrnl:$J - the real image's layout (partition 1 System
                 Reserved, partition 2 Windows).

  vdl.raw        win-mbr.raw with three MFT records of partition 1 rewritten
                 (the "valid data length" case, NTFS's initialized size):
                   Windows/Prefetch/NOTEPAD.EXE-D8414F97.pf  made non-resident,
                       its 600 bytes in a free cluster, initialized size 0:
                       Windows hands back 600 zeros; the cluster holds the file
                   Windows/Prefetch/CALC.EXE-77EF9DB4.pf     made non-resident,
                       initialized size 600 (= its size): the control
                   Windows/System32/config/SOFTWARE          initialized size
                       4096 of 8192: a registry hive whose stale clusters must
                       never be read

The real image (REAL_IMAGE, READ-ONLY: the chain opens it read-only and the
tests never write to it) is used where it is present and skipped, with the
reason, where it is not (CI).

Standard library only. ASCII.
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CROW_EYE = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import lic_fixture as lic  # noqa: E402

RUNNER = os.path.join(HERE, "imgfix_runner.py")

# A Windows 10 VMware disk (partition 1 System Reserved NTFS 500 MiB,
# partition 2 Windows NTFS 63.5 GiB), never written to: its path is
# IMGFIX_REAL_IMAGE and its account IMGFIX_REAL_USER.
REAL_IMAGE = os.environ.get("IMGFIX_REAL_IMAGE", r"C:\images\test-win10.vmdk")
REAL_USER = os.environ.get("IMGFIX_REAL_USER", "testuser")
# What IMGPROOF found on it (2026-11-28, IMGPROOF_summary.md and the MFT records):
REAL_CMD_PF = "CMD.EXE-4A81B364.pf"          # real size 3082, initialized size 0
REAL_CMD_PF_SIZE = 3082
REAL_SAM_INITIALIZED = 40960                  # SAM: stale clusters past here are other data
REAL_SINGLE_PARTITION_MATCHED = 85047         # partition 2 alone: rows with an MFT record AND a USN event

# What the e19fbfe engine (0.2.46; it read stale clusters past the valid
# data length) stored for CMD.EXE-4A81B364.pf from those clusters - the bytes
# that a recovery must give back (3082 bytes, SHA-256 below) and their row.
REAL_CMD_RECOVERED_SHA256 = "a59df5b88487994ccbb849ce0393e2824caccef555ebc043a7f36037ac38c2b7"
REAL_CMD_ROW = {"filename": REAL_CMD_PF, "executable_name": "CMD.EXE", "hash": "4A81B364",
                "run_count": 6, "last_executed": "2026-10-19 01:29:13",
                "run_times": '["2026-10-19 01:29:13", "2026-10-19 01:18:37", "2026-10-19 01:11:54", '
                             '"2026-10-19 01:06:21", "2026-10-19 01:04:46", "2026-10-19 01:04:14"]'}
REAL_PREFETCH_FILES = 86
# Files whose initialized size is short of their size on the real image
# (IMGPROOF, from the image's own MFT records): never recovered.
REAL_SHORT_VDL = {"/Windows/System32/config/SAM": 40960,
                  "/Windows/System32/winevt/Logs/Security.evtx": 856064,
                  "/Windows/System32/sru/SRUDB.dat": 929792}
REAL_NEEDLES = (REAL_CMD_PF, "SAM", "Security.evtx", "SRUDB.dat")

PF_RECOVERED_COLUMN = "recovered_beyond_valid_length"
VDL_PHRASE = "valid data length"

MB = 1024 * 1024


def real_image_or_skip():
    import unittest
    if not os.path.isfile(REAL_IMAGE):
        raise unittest.SkipTest("the real test image is not on this machine (%s); set "
                                "IMGFIX_REAL_IMAGE (and IMGFIX_REAL_USER) to run these" % REAL_IMAGE)
    return REAL_IMAGE


# --------------------------------------------------------------------------
# A small NTFS record reader/writer - struct only, for building the fixtures
# --------------------------------------------------------------------------

class Ntfs(object):
    """One NTFS volume inside a file at `offset`, read and patched by bytes."""

    def __init__(self, fh, offset):
        self.fh, self.base = fh, offset
        boot = self.read(0, 512)
        if boot[3:11] != b"NTFS    ":
            raise ValueError("no NTFS boot sector at %d" % offset)
        self.bps = struct.unpack_from("<H", boot, 0x0B)[0]
        self.cluster = self.bps * boot[0x0D]
        self.mft_lcn = struct.unpack_from("<Q", boot, 0x30)[0]
        cpr = struct.unpack_from("<b", boot, 0x40)[0]
        self.rec_size = (1 << -cpr) if cpr < 0 else cpr * self.cluster
        raw0 = self._fix(bytearray(self.read(self.mft_lcn * self.cluster, self.rec_size)))
        self.mft_runs = self.runs(raw0, self.attr(raw0, 0x80))
        self.mft_size = struct.unpack_from("<Q", raw0, self.attr(raw0, 0x80) + 0x30)[0]

    def read(self, off, n):
        self.fh.seek(self.base + off)
        return self.fh.read(n)

    def write(self, off, data):
        self.fh.seek(self.base + off)
        self.fh.write(data)

    def _fix(self, rec):
        usa_off, usa_n = struct.unpack_from("<HH", rec, 4)
        usa = rec[usa_off:usa_off + usa_n * 2]
        for i in range(1, usa_n):
            end = i * self.bps
            if rec[end - 2:end] != usa[0:2]:
                raise ValueError("torn MFT record")
            rec[end - 2:end] = usa[i * 2:i * 2 + 2]
        return rec

    def _unfix(self, rec):
        rec = bytearray(rec)
        usa_off, usa_n = struct.unpack_from("<HH", rec, 4)
        usn = rec[usa_off:usa_off + 2]
        for i in range(1, usa_n):
            end = i * self.bps
            rec[usa_off + i * 2:usa_off + i * 2 + 2] = rec[end - 2:end]
            rec[end - 2:end] = usn
        return bytes(rec)

    @staticmethod
    def attrs(rec):
        off = struct.unpack_from("<H", rec, 0x14)[0]
        while off + 8 <= len(rec):
            typ, ln = struct.unpack_from("<II", rec, off)
            if typ == 0xFFFFFFFF or ln == 0:
                return
            yield typ, off, ln
            off += ln

    def attr(self, rec, typ, unnamed=True):
        for t, off, _ln in self.attrs(rec):
            if t == typ and (not unnamed or rec[off + 9] == 0):
                return off
        return None

    def runs(self, rec, off):
        """[(lcn, clusters)] of a non-resident attribute."""
        p = off + struct.unpack_from("<H", rec, off + 0x20)[0]
        out, lcn = [], 0
        while rec[p]:
            head = rec[p]
            nl, no = head & 0x0F, head >> 4
            length = int.from_bytes(rec[p + 1:p + 1 + nl], "little")
            delta = int.from_bytes(rec[p + 1 + nl:p + 1 + nl + no], "little", signed=True)
            lcn += delta
            out.append((lcn, length))
            p += 1 + nl + no
        return out

    def _record_offset(self, n):
        byte = n * self.rec_size
        for lcn, count in self.mft_runs:
            span = count * self.cluster
            if byte < span:
                return lcn * self.cluster + byte
            byte -= span
        raise IndexError(n)

    def record(self, n):
        return self._fix(bytearray(self.read(self._record_offset(n), self.rec_size)))

    def put_record(self, n, rec):
        self.write(self._record_offset(n), self._unfix(rec))

    def names(self, rec):
        out = []
        for t, off, _ln in self.attrs(rec):
            if t == 0x30 and rec[off + 8] == 0:
                c = off + struct.unpack_from("<H", rec, off + 0x14)[0]
                parent = struct.unpack_from("<Q", rec, c)[0] & 0xFFFFFFFFFFFF
                n = rec[c + 0x40]
                out.append((parent, rec[c + 0x42:c + 0x42 + n * 2].decode("utf-16-le")))
        return out

    def find(self, path):
        """The record number of a path (case-blind), walking parents by $FILE_NAME."""
        parts = [p for p in path.strip("/").split("/") if p]
        want = parts[-1].lower()
        for n in range(self.mft_size // self.rec_size):
            try:
                rec = self.record(n)
            except (ValueError, IndexError):
                continue
            if rec[:4] != b"FILE" or not (struct.unpack_from("<H", rec, 0x16)[0] & 1):
                continue
            for parent, name in self.names(rec):
                if name.lower() == want and self._is_path(parent, parts[:-1]):
                    return n
        raise KeyError(path)

    def _is_path(self, rec_no, parts):
        if not parts:
            return rec_no == 5
        rec = self.record(rec_no)
        for parent, name in self.names(rec):
            if name.lower() == parts[-1].lower() and self._is_path(parent, parts[:-1]):
                return True
        return False

    def data_of(self, n):
        rec = self.record(n)
        off = self.attr(rec, 0x80)
        if rec[off + 8] == 0:
            ln, co = struct.unpack_from("<IH", rec, off + 0x10)
            return bytes(rec[off + co:off + co + ln])
        real = struct.unpack_from("<Q", rec, off + 0x30)[0]
        out = b"".join(self.read(lcn * self.cluster, cnt * self.cluster) for lcn, cnt in self.runs(rec, off))
        return out[:real]

    def free_cluster(self):
        """A cluster $Bitmap says is free, marked used."""
        rec = self.record(6)
        runs = self.runs(rec, self.attr(rec, 0x80))
        base = 0
        for lcn, cnt in runs:
            bitmap = bytearray(self.read(lcn * self.cluster, cnt * self.cluster))
            for i, byte in enumerate(bitmap):
                if byte != 0xFF and i > 64:
                    bit = next(b for b in range(8) if not byte & (1 << b))
                    bitmap[i] = byte | (1 << bit)
                    self.write(lcn * self.cluster + i, bytes(bitmap[i:i + 1]))
                    return (base + i) * 8 + bit
            base += cnt * self.cluster
        raise RuntimeError("no free cluster")

    def make_non_resident(self, n, initialized):
        """Move record n's resident $DATA to a free cluster; set its initialized size
        (None: the whole size)."""
        rec = self.record(n)
        off = self.attr(rec, 0x80)
        if rec[off + 8] != 0:
            raise ValueError("record %d: $DATA is already non-resident" % n)
        if any(t > 0x80 for t, _o, _l in self.attrs(rec)):
            raise ValueError("record %d: attributes after $DATA" % n)
        ln, co = struct.unpack_from("<IH", rec, off + 0x10)
        data = bytes(rec[off + co:off + co + ln])
        if ln > self.cluster:
            raise ValueError("record %d: more than one cluster of data" % n)
        lcn = self.free_cluster()
        self.write(lcn * self.cluster, data + b"\0" * (self.cluster - ln))
        instance = struct.unpack_from("<H", rec, off + 0x0E)[0]
        nbytes = (lcn.bit_length() + 8) // 8
        runlist = bytes([(nbytes << 4) | 1, 1]) + lcn.to_bytes(nbytes, "little") + b"\0"
        attr = bytearray(0x40) + runlist
        attr += b"\0" * (-len(attr) % 8)
        struct.pack_into("<IIBBHHH", attr, 0, 0x80, len(attr), 1, 0, 0x40, 0, instance)
        struct.pack_into("<QQHH", attr, 0x10, 0, 0, 0x40, 0)
        struct.pack_into("<QQQ", attr, 0x28, self.cluster, ln, ln if initialized is None else initialized)
        end = off + len(attr)
        rec[off:end] = attr
        rec[end:end + 8] = struct.pack("<II", 0xFFFFFFFF, 0)
        struct.pack_into("<I", rec, 0x18, end + 8)
        self.put_record(n, rec)
        return data, lcn

    def set_initialized(self, n, initialized):
        rec = self.record(n)
        off = self.attr(rec, 0x80)
        if rec[off + 8] != 1:
            raise ValueError("record %d: $DATA is resident" % n)
        struct.pack_into("<Q", rec, off + 0x38, initialized)
        self.put_record(n, rec)


# --------------------------------------------------------------------------
# The synthetic images
# --------------------------------------------------------------------------

def _mbr(entries, disk_size):
    """Sector 0 of an MBR disk: [(type, lba, sectors, active)]."""
    mbr = bytearray(512)
    struct.pack_into("<I", mbr, 440, 0x1F2E3D4C)
    for i, (typ, lba, sectors, active) in enumerate(entries):
        e = 446 + 16 * i
        mbr[e] = 0x80 if active else 0
        mbr[e + 1:e + 4] = b"\xfe\xff\xff"
        mbr[e + 4] = typ
        mbr[e + 5:e + 8] = b"\xfe\xff\xff"
        struct.pack_into("<II", mbr, e + 8, lba, sectors)
    mbr[510:512] = b"\x55\xaa"
    return bytes(mbr)


def _copy_range(src, offset, size, dst, at):
    with open(src, "rb") as fi:
        fi.seek(offset)
        dst.seek(at)
        left = size
        while left:
            block = fi.read(min(left, MB))
            dst.write(block)
            left -= len(block)


def build(root):
    """{"two-ntfs": path, "vdl": path, "facts": {...}} under `root`."""
    imgs = {}
    gpt = lic._extract(lic.WINDOWS, ["win-gpt.vhd"], os.path.join(root, "src-gpt"))
    mbr = lic._extract(lic.WINDOWS, ["win-mbr.vhd"], os.path.join(root, "src-mbr"))
    imgs["win-gpt-raw"] = lic._strip_vhd_footer(gpt[0], os.path.join(root, "src-gpt", "win-gpt.raw"))
    imgs["win-mbr-raw"] = lic._strip_vhd_footer(mbr[0], os.path.join(root, "src-mbr", "win-mbr.raw"))
    os.remove(gpt[0])
    os.remove(mbr[0])
    facts = {}

    # two-ntfs.raw
    d_off, d_size = lic.windows_partition("win-mbr-raw", 3)     # LICDATA
    w_off, w_size = lic.windows_partition("win-gpt-raw", 2)     # LICNTFS
    p1, p2 = MB, MB + d_size
    total = p2 + w_size + MB
    two = os.path.join(root, "two-ntfs", "two-ntfs.raw")
    os.makedirs(os.path.dirname(two), exist_ok=True)
    with open(two, "wb") as out:
        out.truncate(total)
        out.write(_mbr([(0x07, p1 // 512, d_size // 512, True),
                        (0x07, p2 // 512, w_size // 512, False)], total))
        _copy_range(imgs["win-mbr-raw"], d_off, d_size, out, p1)
        _copy_range(imgs["win-gpt-raw"], w_off, w_size, out, p2)
    facts["two-ntfs"] = {"partitions": [[1, p1, d_size], [2, p2, w_size]]}

    # vdl.raw
    vdl = os.path.join(root, "vdl", "vdl.raw")
    os.makedirs(os.path.dirname(vdl), exist_ok=True)
    shutil.copyfile(imgs["win-mbr-raw"], vdl)
    off, _size = lic.windows_partition("win-mbr-raw", 1)       # LICMBR
    with open(vdl, "r+b") as fh:
        vol = Ntfs(fh, off)
        n_pf = vol.find("/Windows/Prefetch/NOTEPAD.EXE-D8414F97.pf")
        n_calc = vol.find("/Windows/Prefetch/CALC.EXE-77EF9DB4.pf")
        n_soft = vol.find("/Windows/System32/config/SOFTWARE")
        notepad, _lcn = vol.make_non_resident(n_pf, 0)
        calc, _lcn = vol.make_non_resident(n_calc, None)
        soft = vol.data_of(n_soft)
        vol.set_initialized(n_soft, 4096)
    facts["vdl"] = {"partition": 1,
                    "notepad_size": len(notepad), "notepad_sha256": hashlib.sha256(notepad).hexdigest(),
                    "calc_size": len(calc), "software_size": len(soft),
                    "software_sha256": hashlib.sha256(soft).hexdigest()}
    for p in (imgs["win-gpt-raw"], imgs["win-mbr-raw"]):
        try:
            os.remove(p)
        except OSError:
            pass
    return {"two-ntfs": two, "vdl": vdl, "facts": facts}


APPACQ_USER = "fixtureuser"
# What the regf2 machine's dirty SYSTEM holds before and after its logs are
# replayed (regf2_hives/build_machine.py, system_session1 / system_session2).
SESSION1_TZ, SESSION2_TZ = "GMT Standard Time", "W. Europe Standard Time"
SESSION2_ONLY_SERVICE = "Session2Svc"


def appacq_folder(root):
    """The folder the synthetic App Acquisition case serves as partition 2:
    Windows/System32/config/SOFTWARE is the regf2 machine's dirty SYSTEM
    (Windows-written, sequence numbers one apart) with its own logs beside it
    as SOFTWARE.LOG1 / SOFTWARE.LOG2; Users/fixtureuser/NTUSER.DAT is the
    machine's clean NTUSER.DAT with logs beside it under the lower-case names
    ntuser.dat.LOG1 / ntuser.dat.LOG2 (the real image's case). A log's base
    block names its hive by the hive's own path, not by the file name, so the
    renamed files still belong to their hives."""
    import tarfile
    folder = os.path.join(root, "appacq")
    src = {}
    with tarfile.open(os.path.join(HERE, "regf2_hives", "regf2-machine.tar.gz"), "r:gz") as tar:
        for m in tar.getmembers():
            if m.isfile():
                src[os.path.basename(m.name)] = tar.extractfile(m).read()
    layout = {
        "Windows/System32/config/SOFTWARE": src["SYSTEM"],
        "Windows/System32/config/SOFTWARE.LOG1": src["SYSTEM.LOG1"],
        "Windows/System32/config/SOFTWARE.LOG2": src["SYSTEM.LOG2"],
        "Users/%s/NTUSER.DAT" % APPACQ_USER: src["NTUSER.DAT"],
        "Users/%s/ntuser.dat.LOG1" % APPACQ_USER: src["SYSTEM.LOG1"],
        "Users/%s/ntuser.dat.LOG2" % APPACQ_USER: src["SYSTEM.LOG2"],
    }
    for rel, data in layout.items():
        path = os.path.join(folder, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
    return folder


BROKEN_PF = "BROKEN.EXE-0BADF00D.pf"


def prefetch_case(root):
    """A case folder for the parser-result check: live_acquisition/Prefetch/ with
    the two synthetic version-23 files (lic_images/make_content.py) and one file
    that is not a Prefetch file at all (no SCCA signature, not zeros)."""
    sys.path.insert(0, os.path.join(HERE, "lic_images"))
    import make_content
    case = tempfile.mkdtemp(prefix="case_pf_", dir=root)
    pf = os.path.join(case, "live_acquisition", "Prefetch")
    os.makedirs(pf)
    for exe, hash_value, count, last in make_content.PREFETCH:
        with open(os.path.join(pf, "%s-%08X.pf" % (exe, hash_value)), "wb") as fh:
            fh.write(make_content.prefetch_v23(exe, hash_value, count, last))
    with open(os.path.join(pf, BROKEN_PF), "wb") as fh:
        fh.write(b"this is not a prefetch file; " * 20)
    return case, len(make_content.PREFETCH)


# --------------------------------------------------------------------------
# Reading what a case holds (the tests' own outputs)
# --------------------------------------------------------------------------

VOLATILE = ("id", "rowid", "parsed_at", "created_at", "inserted_at", "parse_time", "run_id")


def _ro(path):
    import sqlite3
    from pathlib import Path
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def volume_rows(case, db, table, label):
    """{column tuple: Counter(rows)} of one volume's rows in a case database, the
    volatile columns left out, and the columns that hold a path into the case
    (provenance: where the copy was filed) left out as well - they name the
    case folder and the copy's file name, which differ between two runs."""
    import collections
    path = os.path.join(case, "Target_Artifacts", db)
    if not os.path.exists(path):
        return (), collections.Counter()
    con = _ro(path)
    try:
        cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % table)]
        if "volume_letter" not in cols:
            return (), collections.Counter()
        keep = [c for c in cols if c.lower() not in VOLATILE]
        rows = list(con.execute('SELECT %s FROM "%s" WHERE volume_letter = ?' % (
            ", ".join('"%s"' % c for c in keep), table), (label,)))
    finally:
        con.close()
    marks = (os.path.normcase(os.path.abspath(case)), "live_acquisition")
    drop = set()
    for i, c in enumerate(keep):
        for r in rows:
            v = r[i]
            if isinstance(v, str) and any(m in os.path.normcase(v) for m in marks):
                drop.add(i)
                break
    idx = [i for i in range(len(keep)) if i not in drop]
    return (tuple(keep[i] for i in idx),
            collections.Counter(tuple(r[i] for i in idx) for r in rows))


def labels(case, db, table):
    path = os.path.join(case, "Target_Artifacts", db)
    if not os.path.exists(path):
        return {}
    con = _ro(path)
    try:
        return dict(con.execute('SELECT volume_letter, COUNT(*) FROM "%s" GROUP BY volume_letter' % table))
    finally:
        con.close()


def compare_volume(case_a, case_b, label, tables):
    """Differences between one volume's rows in two cases, table by table."""
    diffs = []
    for db, table in tables:
        cols_a, a = volume_rows(case_a, db, table, label)
        cols_b, b = volume_rows(case_b, db, table, label)
        if cols_a != cols_b:
            diffs.append("%s %s: compared columns differ: %s vs %s" % (db, table, cols_a, cols_b))
            continue
        if a != b:
            only_a, only_b = a - b, b - a
            diffs.append("%s %s volume %s: %d row(s) only in the two-partition case, %d only in the "
                         "single-partition case (rows %d vs %d); e.g. %r / %r" % (
                             db, table, label, sum(only_a.values()), sum(only_b.values()),
                             sum(a.values()), sum(b.values()),
                             next(iter(only_a), None), next(iter(only_b), None)))
    return diffs


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def case_file(case, rel):
    return os.path.join(case, *rel.split("/"))


def collected(got, path, kind=None):
    """The collection records [type, source, dest, status, size, sha256, error] whose
    source ends with the path in the volume (`/Windows/...`), case-blind - the
    source's prefix (`image:`, a volume tag) is the collector's to choose."""
    return [c for c in got.get("collection", [])
            if str(c[1]).lower().endswith(path.lower()) and (kind is None or c[0] == kind)]


def strings_naming(got, needle):
    """Every custody-record string, and every parse-status message / detail, naming `needle`."""
    out = list((got.get("custody") or {}).get(needle, []))
    for art, o in (got.get("parse_status") or {}).items():
        if not isinstance(o, dict):
            continue
        for s in [o.get("message") or ""] + list(o.get("details") or []):
            if needle.lower() in s.lower():
                out.append("parse status %s: %s" % (art, s))
    return out


def parse_status_strings(got, artifact):
    o = (got.get("parse_status") or {}).get(artifact) or {}
    return [o.get("message") or ""] + list(o.get("details") or [])


_SESSION = {}


def session():
    """(root, images) for this process: built once, removed at exit."""
    if "root" not in _SESSION:
        import atexit
        root = tempfile.mkdtemp(prefix="imgfix_tests_")
        atexit.register(shutil.rmtree, root, True)
        _SESSION["root"] = root
        _SESSION["images"] = build(root)
    return _SESSION["root"], _SESSION["images"]


def run(what, args, needles=(), timeout=3600):
    """imgfix_runner.py in a child; cached per process. A crash or a hang is a result too."""
    key = (what, tuple(args), tuple(needles))
    if key in _SESSION:
        return _SESSION[key]
    root = _SESSION.get("root") or session()[0]
    name = hashlib.sha1(repr(key).encode()).hexdigest()[:12]
    out = os.path.join(root, "run-%s.json" % name)
    cmd = [sys.executable, "-I", "-B", RUNNER, "--engine", CROW_EYE, "--out", out]
    for n in needles:
        cmd += ["--needle", n]
    cmd += [what] + list(args)
    env = dict(os.environ, SS_NO_RENDER="1", QT_QPA_PLATFORM="offscreen")
    result = {}
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=timeout, cwd=root, env=env)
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


def chain(image, partitions, needles=()):
    """The chain over `image`, partitions e.g. "1,2", into a fresh case; once per
    process for the same image, partitions and needles."""
    key = ("chain", image, partitions, tuple(needles))
    if key not in _SESSION:
        root = _SESSION.get("root") or session()[0]
        case = tempfile.mkdtemp(prefix="case_", dir=root)
        got = run("chain", [image, case, partitions], needles)
        got["_case"] = case
        _SESSION[key] = got
    return _SESSION[key]


def parse_folder(case, needles=()):
    got = run("parse-folder", [case], needles)
    got["_case"] = case
    return got


def finished(test, got):
    test.assertFalse(got.get("timed_out"), "the chain hung")
    test.assertFalse(got.get("crashed"), "the child died: " + say(got.get("output_tail", "").splitlines()[-25:]))
    test.assertNotIn("crash", got, say((got.get("crash") or "").splitlines()[-25:]))
    test.assertNotIn("collection_error", got, say((got.get("collection_error") or "").splitlines()[-25:]))


def say(lines, limit=40):
    return lic.say(lines, limit)

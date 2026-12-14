"""Round IMGFIX revision 1 (0.2.47): the images and runs for the
review findings F1-F7 (IMGFIX-TEST-CONTRACT.md, "Revision 1").

Every image is made the way imgfix_fixture.py makes vdl.raw: from round LIC's
Windows-written win-mbr disk (lic_images/windows-images.tar.gz), partition 1
"LICMBR" (the synthetic Windows tree with Windows/Prefetch/NOTEPAD.EXE-D8414F97.pf
and CALC.EXE-77EF9DB4.pf, both 600 bytes, resident), copied by bytes into a new
MBR disk (partitions at 1 MiB, 1 MiB gaps) and its MFT records rewritten by
struct - no reader under test writes or checks a byte:

  dup.raw      two partitions, both LICMBR. Partition 1's NOTEPAD holds run
               count 2 (resident, parses); partition 2's NOTEPAD is made
               non-resident with a valid data length of 0, its own 600 bytes
               (run count 7) in its cluster. Its copy is the name-conflict copy
               NOTEPAD.EXE-D8414F97_1.pf.                                    (F1)
  calc.raw     two partitions, both LICMBR. Partition 2's CALC is made
               non-resident, valid data length 0, and its cluster holds
               NOTEPAD's 600 bytes - another file's Prefetch data. Its copy is
               CALC.EXE-77EF9DB4_1.pf.                                       (F1)
  renamed.raw  one partition: NOTEPAD renamed in place (its $FILE_NAME and its
               folder's index entry) to NOTEPAD.EXE_D8414F97.pf - a name that is
               not NAME-HASH.pf - valid data length 0, its own bytes in its
               cluster.                                                      (F1)
  evil.raw     one partition: CALC, valid data length 0, its cluster holding a
               Prefetch file of EVIL.EXE that carries CALC's hash 77EF9DB4. (F1)
  gap.raw      one partition: NOTEPAD, valid data length 0, its run pointing at
               LCN -15 - before the partition, in the gap after the MBR - where
               NOTEPAD's own 600 bytes are planted.                          (F2)
  end.raw      one partition whose table entry is 1 MiB longer than its NTFS
               volume: NOTEPAD, valid data length 0, its run pointing 16
               clusters past the volume's last cluster (inside the table's
               extent), where NOTEPAD's own 600 bytes are planted.          (F2)
  vdl2.raw     one partition: NOTEPAD, valid data length 0, its cluster
               holding a NOTEPAD Prefetch file with run count 9 (vdl.raw's has
               7): a second image whose copy has vdl.raw's copy's name.      (F7)

Nothing is committed; everything is built under the IMGFIX session folder
(imgfix_fixture.session) and removed with it.

Standard library only. ASCII.
"""
import hashlib
import json
import os
import struct
import subprocess
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import imgfix_fixture as fx  # noqa: E402
import lic_fixture as lic  # noqa: E402

sys.path.insert(0, os.path.join(HERE, "lic_images"))
import make_content as mc  # noqa: E402

MB = fx.MB
NOTEPAD = "NOTEPAD.EXE-D8414F97.pf"
CALC = "CALC.EXE-77EF9DB4.pf"
RENAMED = "NOTEPAD.EXE_D8414F97.pf"
PREFETCH_DIR = "/Windows/Prefetch/"
NOTEPAD_HASH, CALC_HASH = 0xD8414F97, 0x77EF9DB4
T7 = 1772366400            # 2026-03-01 12:00:00, NOTEPAD's own last run (make_content.PREFETCH)
T2 = 1772200000            # 2026-02-27 13:46:40
T9 = 1772452800            # 2026-03-02 12:00:00
T_EVIL = 1772539200        # 2026-03-03 12:00:00
NOTEPAD_RC2 = (2, "2026-02-27 13:46:40")
NOTEPAD_RC7 = (7, "2026-03-01 12:00:00")
NOTEPAD_RC9 = (9, "2026-03-02 12:00:00")
CALC_RC3 = (3, "2026-03-02 08:30:00")

# The words of a note that claims a row was stored from recovered bytes.
STORED_CLAIM = "stored flagged"


def notepad_pf(run_count, last):
    return mc.prefetch_v23("NOTEPAD.EXE", NOTEPAD_HASH, run_count, last)


def calc_pf():
    return mc.prefetch_v23("CALC.EXE", CALC_HASH, 3, 1772440200)


def evil_pf():
    return mc.prefetch_v23("EVIL.EXE", CALC_HASH, 5, T_EVIL)


class Vol(fx.Ntfs):
    """fx.Ntfs plus the rewrites revision 1 needs (struct only)."""

    @property
    def total_clusters(self):
        boot = self.read(0, 512)
        return struct.unpack_from("<Q", boot, 0x28)[0] // boot[0x0D]

    def set_resident_data(self, n, data):
        """Replace record n's resident $DATA by `data` of the same length."""
        rec = self.record(n)
        off = self.attr(rec, 0x80)
        if rec[off + 8] != 0:
            raise ValueError("record %d: $DATA is not resident" % n)
        ln, co = struct.unpack_from("<IH", rec, off + 0x10)
        if ln != len(data):
            raise ValueError("record %d: %d bytes resident, %d given" % (n, ln, len(data)))
        rec[off + co:off + co + ln] = data
        self.put_record(n, rec)

    def plant(self, n, data, lcn=None, initialized=0):
        """Make record n's resident $DATA non-resident: one cluster at `lcn`
        (a free one, marked used, when None; any LCN otherwise - also one
        outside the volume), holding `data` (its real size), initialized size
        `initialized`. Returns the LCN."""
        rec = self.record(n)
        off = self.attr(rec, 0x80)
        if rec[off + 8] != 0:
            raise ValueError("record %d: $DATA is already non-resident" % n)
        if any(t > 0x80 for t, _o, _l in self.attrs(rec)):
            raise ValueError("record %d: attributes after $DATA" % n)
        if len(data) > self.cluster:
            raise ValueError("more than one cluster of data")
        if lcn is None:
            lcn = self.free_cluster()
        self.write(lcn * self.cluster, data + b"\0" * (self.cluster - len(data)))
        instance = struct.unpack_from("<H", rec, off + 0x0E)[0]
        k = 1
        while True:
            try:
                enc = lcn.to_bytes(k, "little", signed=True)
                break
            except OverflowError:
                k += 1
        runlist = bytes([(len(enc) << 4) | 1, 1]) + enc + b"\0"
        attr = bytearray(0x40) + runlist
        attr += b"\0" * (-len(attr) % 8)
        struct.pack_into("<IIBBHHH", attr, 0, 0x80, len(attr), 1, 0, 0x40, 0, instance)
        struct.pack_into("<QQHH", attr, 0x10, 0, 0, 0x40, 0)
        struct.pack_into("<QQQ", attr, 0x28, self.cluster, len(data), initialized)
        end = off + len(attr)
        rec[off:end] = attr
        rec[end:end + 8] = struct.pack("<II", 0xFFFFFFFF, 0)
        struct.pack_into("<I", rec, 0x18, end + 8)
        self.put_record(n, rec)
        return lcn

    def rename(self, n, old, new):
        """Rename record n in place (same length): its $FILE_NAME attributes
        named `old`, and its folder's index entry ($INDEX_ROOT and the INDX
        blocks of $INDEX_ALLOCATION)."""
        if len(old) != len(new):
            raise ValueError("same length only")
        o16, n16 = old.encode("utf-16-le"), new.encode("utf-16-le")
        rec = self.record(n)
        parent, hits = None, 0
        for t, off, _ln in self.attrs(rec):
            if t != 0x30 or rec[off + 8] != 0:
                continue
            c = off + struct.unpack_from("<H", rec, off + 0x14)[0]
            nlen = rec[c + 0x40]
            if bytes(rec[c + 0x42:c + 0x42 + nlen * 2]) == o16:
                rec[c + 0x42:c + 0x42 + nlen * 2] = n16
                parent = struct.unpack_from("<Q", rec, c)[0] & 0xFFFFFFFFFFFF
                hits += 1
        if not hits:
            raise KeyError(old)
        self.put_record(n, rec)
        prec = self.record(parent)
        in_index = 0
        root = self.attr(prec, 0x90, unnamed=False)
        block_size = None
        if root is not None:
            co = struct.unpack_from("<H", prec, root + 0x14)[0]
            ln = struct.unpack_from("<I", prec, root + 0x10)[0]
            block_size = struct.unpack_from("<I", prec, root + co + 8)[0]
            body = bytes(prec[root + co:root + co + ln])
            in_index += body.count(o16)
            prec[root + co:root + co + ln] = body.replace(o16, n16)
            self.put_record(parent, prec)
        alloc = self.attr(prec, 0xA0, unnamed=False)
        if alloc is not None and prec[alloc + 8] == 1 and block_size:
            for lcn, cnt in self.runs(prec, alloc):
                for b in range(cnt * self.cluster // block_size):
                    at = lcn * self.cluster + b * block_size
                    raw = bytearray(self.read(at, block_size))
                    if raw[:4] != b"INDX":
                        continue
                    blk = self._fix(raw)
                    if o16 in blk:
                        in_index += bytes(blk).count(o16)
                        blk = bytearray(bytes(blk).replace(o16, n16))
                        self.write(at, self._unfix(blk))
        if not in_index:
            raise RuntimeError("%s: not found in its folder's index" % old)
        return in_index


# --------------------------------------------------------------------------
# The images
# --------------------------------------------------------------------------

def _licmbr(root):
    """(win-mbr.raw, partition 1 offset, size): round LIC's Windows-written disk."""
    raw = os.path.join(root, "rev1-src", "win-mbr.raw")
    if not os.path.exists(raw):
        vhd = lic._extract(lic.WINDOWS, ["win-mbr.vhd"], os.path.join(root, "rev1-src"))[0]
        lic._strip_vhd_footer(vhd, raw)
        os.remove(vhd)
    off, size = lic.windows_partition("win-mbr-raw", 1)
    return raw, off, size


def _disk(path, src, src_off, size, count, table_extra=0):
    """An MBR disk of `count` copies of the partition at src_off/size, at 1 MiB
    and every partition + 1 MiB after; [(offset, size)]."""
    parts, at = [], MB
    for _ in range(count):
        parts.append((at, size))
        at += size + MB
    total = at + MB + table_extra
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as out:
        out.truncate(total)
        out.write(fx._mbr([(0x07, p // 512, (s + table_extra) // 512, i == 0)
                           for i, (p, s) in enumerate(parts)], total))
        for p, _s in parts:
            fx._copy_range(src, src_off, size, out, p)
    return parts


def build(root):
    """{name: path, "facts": {...}} for the revision 1 images under root/rev1."""
    src, off, size = _licmbr(root)
    base = os.path.join(root, "rev1")
    imgs, facts = {}, {}
    rc7, rc2, rc9 = notepad_pf(7, T7), notepad_pf(2, T2), notepad_pf(9, T9)
    evil = evil_pf()
    facts["sha256"] = {"rc7": fx.sha256_bytes(rc7), "rc2": fx.sha256_bytes(rc2),
                       "rc9": fx.sha256_bytes(rc9), "evil": fx.sha256_bytes(evil)}
    facts["size"] = len(rc7)

    def image(name, count, edit, table_extra=0):
        path = os.path.join(base, name, name + ".raw")
        parts = _disk(path, src, off, size, count, table_extra)
        with open(path, "r+b") as fh:
            vols = [Vol(fh, p) for p, _s in parts]
            edit(vols)
        imgs[name] = path
        return parts

    def dup(vols):
        p1, p2 = vols
        n = p1.find(PREFETCH_DIR + NOTEPAD)
        if p1.data_of(n) != rc7:
            raise RuntimeError("LICMBR's NOTEPAD is not make_content's run-count-7 file")
        p1.set_resident_data(n, rc2)
        p2.plant(p2.find(PREFETCH_DIR + NOTEPAD), rc7)
    image("dup", 2, dup)

    def calc(vols):
        _p1, p2 = vols
        p2.plant(p2.find(PREFETCH_DIR + CALC), rc7)
    image("calc", 2, calc)

    def renamed(vols):
        (v,) = vols
        n = v.find(PREFETCH_DIR + NOTEPAD)
        v.rename(n, NOTEPAD, RENAMED)
        v.plant(n, rc7)
        if v.find(PREFETCH_DIR + RENAMED) != n:
            raise RuntimeError("the rename did not take")
    image("renamed", 1, renamed)

    def evil_edit(vols):
        (v,) = vols
        v.plant(v.find(PREFETCH_DIR + CALC), evil)
    image("evil", 1, evil_edit)

    def gap(vols):
        (v,) = vols
        if v.base < 16 * v.cluster:
            raise RuntimeError("no room before the partition")
        facts["gap_disk_offset"] = v.base - 15 * v.cluster
        v.plant(v.find(PREFETCH_DIR + NOTEPAD), rc7, lcn=-15)
    image("gap", 1, gap)

    def end(vols):
        (v,) = vols
        lcn = v.total_clusters + 16
        if (lcn + 1) * v.cluster > size + MB:
            raise RuntimeError("past the table's extent")
        facts["end_lcn"] = lcn
        facts["end_volume_clusters"] = v.total_clusters
        v.plant(v.find(PREFETCH_DIR + NOTEPAD), rc7, lcn=lcn)
    image("end", 1, end, table_extra=MB)

    def vdl2(vols):
        (v,) = vols
        n = v.find(PREFETCH_DIR + NOTEPAD)
        v.plant(n, rc9)
    image("vdl2", 1, vdl2)

    imgs["facts"] = facts
    return imgs


_REV1 = {}


def session():
    """(root, IMGFIX images, revision 1 images), built once per process."""
    root, images = fx.session()
    if "images" not in _REV1:
        _REV1["images"] = build(root)
    return root, images, _REV1["images"]


# --------------------------------------------------------------------------
# Runs: every call a run of its own (a second run into the same case is the point)
# --------------------------------------------------------------------------

def run_once(what, args, needles=(), type_filter=None, engine=None, timeout=3600):
    root = fx.session()[0]
    out = os.path.join(root, "run1-%s.json" % uuid.uuid4().hex[:12])
    cmd = [sys.executable, "-I", "-B", fx.RUNNER, "--engine", engine or fx.CROW_EYE, "--out", out]
    for n in needles:
        cmd += ["--needle", n]
    if type_filter:
        cmd += ["--filter", type_filter]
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
    return result


def new_case(tag):
    import tempfile
    return tempfile.mkdtemp(prefix="case1_%s_" % tag, dir=fx.session()[0])


def chain_into(image, case, partitions, needles=(), type_filter=None, engine=None):
    got = run_once("chain", [image, case, partitions], needles, type_filter, engine)
    got["_case"] = case
    return got


def reparse(case, needles=()):
    got = run_once("reparse", [case], needles)
    got["_case"] = case
    return got


# --------------------------------------------------------------------------
# Reading the runs
# --------------------------------------------------------------------------

def rows(got):
    pf = got.get("prefetch") or {}
    cols = pf.get("columns") or []
    return [dict(zip(cols, r)) for r in (pf.get("rows") or [])]


def rows_named(got, name):
    return [r for r in rows(got) if str(r.get("filename", "")).lower() == name.lower()]


def flagged(got):
    return sorted((r for r in rows(got) if r.get(fx.PF_RECOVERED_COLUMN) != 0),
                  key=lambda r: str(r.get("filename")))


def copies(got, name_re):
    """The successful Prefetch copies whose file name matches `name_re`:
    [(copy name, its bytes)]."""
    import re
    out = []
    for c in got.get("collection", []):
        if c[0] != "Prefetch" or c[3] != "success" or not c[2]:
            continue
        name = c[2].replace("\\", "/").rsplit("/", 1)[-1]
        if re.match(name_re, name, re.I):
            with open(fx.case_file(got["_case"], c[2]), "rb") as fh:
                out.append((name, fh.read()))
    return out


def zero_copies(got, name_re):
    return sorted(n for n, data in copies(got, name_re) if data and not data.strip(b"\0"))


def strings_about(got, name):
    """Custody strings and parse-status strings naming `name`."""
    return fx.strings_naming(got, name)


def new_custody_strings(before, after, needle):
    """Custody strings naming `needle` that `after` (a later run in the same
    case) has and `before` did not: the later run's own records."""
    old = before.get("custody_by_file") or {}
    out = []
    for path, by_needle in (after.get("custody_by_file") or {}).items():
        seen = set((old.get(path) or {}).get(needle, []))
        out += [s for s in by_needle.get(needle, []) if s not in seen]
    return out


def files_under(case, sub="live_acquisition"):
    top = os.path.join(case, sub)
    out = set()
    for d, _dirs, names in os.walk(top):
        for n in names:
            out.add(os.path.relpath(os.path.join(d, n), case).replace("\\", "/"))
    return out


def sha256_files(case):
    """{sha256: [relative paths]} of every file in the case (outputs included)."""
    out = {}
    for d, _dirs, names in os.walk(case):
        for n in names:
            p = os.path.join(d, n)
            try:
                with open(p, "rb") as fh:
                    h = hashlib.sha256(fh.read()).hexdigest()
            except OSError:
                continue
            out.setdefault(h, []).append(os.path.relpath(p, case).replace("\\", "/"))
    return out

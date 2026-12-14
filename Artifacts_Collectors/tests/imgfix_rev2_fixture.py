"""Round IMGFIX revision 2 (0.2.47): the images for N1 - journal
rows of one volume must never be moved to another volume whose journal shares
their history (IMGFIX-TEST-CONTRACT.md, "Revision 2").

Both images are partition 2 of two-ntfs.raw (win-gpt's NTFS "LICNTFS", the
synthetic Windows tree, its USN journal on: 123 entries) copied by bytes into
a new one-partition MBR disk, then rewritten by struct (imgfix_fixture.Ntfs) -
no reader under test writes or checks a byte:

  clone.raw    a clone of that volume (a cloned disk, a golden image): only
               $MFT record 0's $STANDARD_INFORMATION created time is one
               second later, so the volume has its own label
               (OFFLINE_<sha1 of record 0>, its fingerprint differs) and an
               identical journal.
  earlier.raw  the same volume captured EARLIER: record 0's $SI modified time
               one day earlier (its own label) and its $UsnJrnl:$J cut at a
               record boundary 8 entries before the end (its data size and
               valid data length lowered): its journal is a subset of
               partition 2's, more than 90% of it.

Nothing is committed; both are built under the IMGFIX session folder.
Standard library only. ASCII.
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import imgfix_fixture as fx  # noqa: E402
import imgfix_rev1_fixture as rf  # noqa: E402

CUT_ENTRIES = 8
SECOND = 10 ** 7
DAY = 86400 * SECOND


class Vol(rf.Vol):

    def shift_record0_si(self, field, delta):
        """Add `delta` (100 ns units) to one $STANDARD_INFORMATION time of
        record 0 ($MFT): field 0 created, 1 modified, 2 MFT modified, 3 accessed."""
        rec = self.record(0)
        off = self.attr(rec, 0x10)
        if off is None or rec[off + 8] != 0:
            raise ValueError("record 0: no resident $STANDARD_INFORMATION")
        co = struct.unpack_from("<H", rec, off + 0x14)[0]
        at = off + co + 8 * field
        struct.pack_into("<Q", rec, at, struct.unpack_from("<Q", rec, at)[0] + delta)
        self.put_record(0, rec)

    @staticmethod
    def _runs_sparse(rec, off):
        """[(vcn, lcn or None for sparse, clusters)] of a non-resident attribute."""
        p = off + struct.unpack_from("<H", rec, off + 0x20)[0]
        out, lcn, vcn = [], 0, struct.unpack_from("<Q", rec, off + 0x10)[0]
        while rec[p]:
            head = rec[p]
            nl, no = head & 0x0F, head >> 4
            length = int.from_bytes(rec[p + 1:p + 1 + nl], "little")
            if no:
                lcn += int.from_bytes(rec[p + 1 + nl:p + 1 + nl + no], "little", signed=True)
                out.append((vcn, lcn, length))
            else:
                out.append((vcn, None, length))
            vcn += length
            p += 1 + nl + no
        return out

    def cut_journal(self, keep_back=CUT_ENTRIES):
        """Lower $UsnJrnl:$J's data size (and valid data length) to the end of
        the entry `keep_back` entries before its last. Returns (entries before,
        entries after)."""
        n = self.find("/$Extend/$UsnJrnl")
        rec = self.record(n)
        off = None
        for t, o, _ln in self.attrs(rec):
            if t != 0x80 or rec[o + 8] != 1:
                continue
            nlen, noff = rec[o + 9], struct.unpack_from("<H", rec, o + 10)[0]
            if rec[o + noff:o + noff + 2 * nlen].decode("utf-16-le") == "$J":
                off = o
        if off is None:
            raise RuntimeError("$UsnJrnl has no non-resident $J in its own record")
        size, init = struct.unpack_from("<QQ", rec, off + 0x30)
        runs = self._runs_sparse(rec, off)
        first = next(i for i, r in enumerate(runs) if r[1] is not None)
        if any(r[1] is None for r in runs[first:]):
            raise RuntimeError("a sparse run after the journal's first allocated run")
        start = runs[first][0] * self.cluster
        data = b"".join(self.read(lcn * self.cluster, cnt * self.cluster) for _v, lcn, cnt in runs[first:])
        data = data[:max(0, size - start)]
        ends, pos = [], 0
        while pos + 8 <= len(data):
            length, major = struct.unpack_from("<IH", data, pos)
            if length == 0:
                pos = (pos // 4096 + 1) * 4096          # the rest of a journal page is zeros
                continue
            if major not in (2, 3) or length % 8 or pos + length > len(data):
                raise RuntimeError("not a USN record at $J offset %d" % (start + pos))
            pos += length
            ends.append(start + pos)
        if len(ends) <= keep_back + 10:
            raise RuntimeError("too few journal entries (%d)" % len(ends))
        cut = ends[-1 - keep_back]
        struct.pack_into("<QQ", rec, off + 0x30, cut, min(init, cut))
        self.put_record(n, rec)
        return len(ends), len(ends) - keep_back


def build(root):
    """{"clone": path, "earlier": path, "facts": {...}} under root/rev2."""
    _r, images = fx.session()
    two = images["two-ntfs"]
    _n, p2, size = images["facts"]["two-ntfs"]["partitions"][1]
    base = os.path.join(root, "rev2")
    out, facts = {}, {}

    def image(name, edit):
        path = os.path.join(base, name, name + ".raw")
        parts = rf._disk(path, two, p2, size, 1)
        with open(path, "r+b") as fh:
            edit(Vol(fh, parts[0][0]))
        out[name] = path

    image("clone", lambda v: v.shift_record0_si(0, SECOND))

    def earlier(v):
        v.shift_record0_si(1, -DAY)
        facts["journal_entries"], facts["earlier_entries"] = v.cut_journal()
    image("earlier", earlier)
    out["facts"] = facts
    return out


_REV2 = {}


def session():
    """(root, IMGFIX images, revision 2 images), built once per process."""
    root, images = fx.session()
    if "images" not in _REV2:
        _REV2["images"] = build(root)
    return root, images, _REV2["images"]


def alone(image, partitions="1"):
    """A clean single-image run (cached per process)."""
    return fx.chain(image, partitions)

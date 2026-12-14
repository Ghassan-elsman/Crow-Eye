"""Round PR-B, P6: mft_data_attributes, one
row per stream, and its synthesized attribute rows told apart by data_type.

THE CASE: a server's mft_data_attributes_MFT rejects are
`duplicate_identity_in_run` under the server's identity (volume_letter,
record_number, attribute_name):
  * `_extra_attr_rows` (Reparse:*, EA, VolumeName ...) often has an empty
    attribute_name - a volume with no label, a reparse point whose tag
    carries no target - and then claims the unnamed $DATA row's identity.
    Record 3 ($Volume) is the plain case: its VolumeName row and its Default
    row are both (C, 3, '').
  * A non-resident $DATA split into several attribute instances (a
    fragmented file: later extents start at VCN > 0, often in an extension
    record) is emitted once per instance by records_to_rows and
    _insert_data_attribute: the later extents as size 0 'Default' rows,
    which after merge_extension_records sit on the base record beside the
    true one.

THE CONTRACT (PRB-TEST-CONTRACT.md, P6):

  * An instance of a non-resident $DATA whose starting_vcn > 0 gives no row
    (records_to_rows, insert_mft_record and so the merge); the stream's row
    comes from its VCN 0 instance, with the size that instance's header
    holds. A named stream's (ADS) later extents likewise.
  * Every synthesized row is kept beside the Default row (the desktop's
    identity is the whole row; Sentinel's adds data_type, its own test).
"""

import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import unittest

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(_ROOT, "Artifacts_Collectors", "MFT and USN journal"))

import MFT_Claw as M  # noqa: E402

REC = 1024
SIZE = 9_175_040                      # the true size, in the VCN 0 header


def _resident(attr_type, content, name=""):
    name_b = name.encode("utf-16le")
    name_off = 0x18
    content_off = (name_off + len(name_b) + 7) & ~7
    body = bytearray(content_off) + content
    length = (len(body) + 7) & ~7
    body += bytes(length - len(body))
    struct.pack_into("<IIBBHHH", body, 0, attr_type, length, 0, len(name), name_off, 0, 0)
    struct.pack_into("<IH", body, 16, len(content), content_off)
    body[name_off:name_off + len(name_b)] = name_b
    return bytes(body)


def _nonresident_data(runlist, data_size, alloc, first_vcn=0, last_vcn=0, name=""):
    name_b = name.encode("utf-16le")
    name_off = 0x40
    run_off = (name_off + len(name_b) + 7) & ~7
    body = bytearray(run_off) + runlist
    length = (len(body) + 7) & ~7
    body += bytes(length - len(body))
    struct.pack_into("<IIBBHHH", body, 0, 0x80, length, 1, len(name) if name else 0,
                     name_off, 0, 1)
    struct.pack_into("<QQH", body, 0x10, first_vcn, last_vcn, run_off)
    struct.pack_into("<QQQ", body, 0x28, alloc, data_size, data_size)
    body[name_off:name_off + len(name_b)] = name_b
    return bytes(body)


def _file_name(name, parent=5):
    utf = name.encode("utf-16le")
    content = bytearray(66 + len(utf))
    struct.pack_into("<Q", content, 0, parent | (parent << 48))
    content[64] = len(name)
    content[65] = 3
    content[66:] = utf
    return _resident(0x30, bytes(content))


def _record(number, attrs, base_ref=0, seq=1):
    rec = bytearray(REC)
    rec[0:4] = b"FILE"
    struct.pack_into("<HH", rec, 4, 0x30, 3)
    struct.pack_into("<H", rec, 16, seq)
    struct.pack_into("<H", rec, 20, 0x38)
    struct.pack_into("<H", rec, 22, 1)
    struct.pack_into("<Q", rec, 32, base_ref)
    struct.pack_into("<I", rec, 0x2C, number)
    blob = b"".join(attrs)
    rec[0x38:0x38 + len(blob)] = blob
    struct.pack_into("<I", rec, 0x38 + len(blob), 0xFFFFFFFF)
    usn = b"\x01\x00"
    rec[0x30:0x32] = usn
    for i, end in enumerate((510, 1022), start=1):
        rec[0x30 + 2 * i:0x32 + 2 * i] = rec[end:end + 2]
        rec[end:end + 2] = usn
    return bytes(rec)


def _parse(number, raw):
    p = M.MFTParser.__new__(M.MFTParser)
    p.attr_registry = M.AttributeParserRegistry()
    return p._parse_mft_record(number, "C", raw)


def _data_rows(records):
    return M.records_to_rows(records)[3]


def volume_record():
    """$Volume (record 3): no label, version 3.1, an empty unnamed $DATA."""
    info = bytearray(12)
    info[8], info[9] = 3, 1
    return _parse(3, _record(3, [_file_name("$Volume"), _resident(0x60, b""),
                                 _resident(0x70, bytes(info)), _resident(0x80, b"")]))


def wof_record():
    """A WOF-compressed file: a reparse point whose tag carries no target."""
    reparse = struct.pack("<IHH", 0x80000017, 8, 0) + b"\x01\x00\x00\x00\x01\x00\x00\x00"
    return _parse(70, _record(70, [_file_name("notepad.exe"), _resident(0xC0, reparse),
                                   _resident(0x80, b"MZ" + bytes(30))]))


def fragmented_in_one_record():
    head = _nonresident_data(bytes([0x11, 4, 20, 0]), SIZE, SIZE + 4096, 0, 3)
    tail = _nonresident_data(bytes([0x11, 4, 60, 0]), 0, 0, 4, 2240)
    return _parse(200, _record(200, [_file_name("big.vhdx"), head, tail]))


class TestSynthesizedRowsBesideDefault(unittest.TestCase):
    """Passes by design on the desktop (its identity is the whole row); the
    server's identity is Sentinel's test_13_137 suite. Held here so the
    extent fix does not drop them."""

    def test_record_3_gives_its_volume_name_and_its_default_row(self):
        rows = _data_rows([volume_record()])
        kinds = sorted((r[3], r[6]) for r in rows)
        self.assertIn(("", "Default"), kinds)
        self.assertIn(("", "VolumeName"), kinds)

    def test_a_reparse_point_with_no_target_beside_its_default_row(self):
        kinds = sorted((r[3], r[6]) for r in _data_rows([wof_record()]))
        self.assertIn(("", "Default"), kinds)
        self.assertIn(("", "Reparse:WOF"), kinds)


class TestLaterExtentsGiveNoRow(unittest.TestCase):

    def test_two_extents_in_one_record_give_one_default_row_with_the_true_size(self):
        rows = [r for r in _data_rows([fragmented_in_one_record()]) if r[6] == "Default"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0][5], SIZE)

    def test_an_extension_records_extent_gives_no_row(self):
        tail = _nonresident_data(bytes([0x11, 4, 60, 0]), 0, 0, 4, 2240)
        ext = _parse(901, _record(901, [tail], base_ref=500 | (1 << 48)))
        self.assertEqual([r for r in _data_rows([ext]) if r[6] in ("Default", "ADS")], [])
        self.assertTrue(any(r[6] == "ExtensionOf" for r in _data_rows([ext])),
                        "the extension record still names its base")

    def test_a_named_streams_later_extent_gives_no_row(self):
        head = _nonresident_data(bytes([0x11, 1, 20, 0]), 70000, 73728, 0, 0, name="big.ads")
        tail = _nonresident_data(bytes([0x11, 1, 30, 0]), 0, 0, 1, 17, name="big.ads")
        rec = _parse(210, _record(210, [_file_name("host.txt"), _resident(0x80, b"x"),
                                        head, tail]))
        ads = [r for r in _data_rows([rec]) if r[3] == "big.ads"]
        self.assertEqual(len(ads), 1, ads)
        self.assertEqual(ads[0][5], 70000)

    def test_negative_a_whole_stream_is_one_row(self):
        """Passes by design: one VCN 0 instance, one row with its size."""
        whole = _nonresident_data(bytes([0x11, 4, 20, 0]), SIZE, SIZE + 4096, 0, 2240)
        rec = _parse(220, _record(220, [_file_name("one.bin"), whole]))
        rows = [r for r in _data_rows([rec]) if r[6] == "Default"]
        self.assertEqual([(r[3], r[5]) for r in rows], [("", SIZE)])


class TestThroughTheDatabase(unittest.TestCase):
    """The database paths: the bulk insert and the merge, and the single-row
    insert_mft_record."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="prb_mft_")
        cfg = M.MFTClawConfig(output_directory=self.dir, database_name="mft.db",
                              enable_console_logging=False)
        self.db = M.DatabaseManager(cfg)

    def tearDown(self):
        try:
            self.db.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _fragmented_file(self):
        alist = bytearray()
        for vcn, rec in ((0, 500), (4, 901)):
            entry = bytearray(32)
            struct.pack_into("<IHBBQQ", entry, 0, 0x80, 32, 0, 0x1A, vcn, rec | (1 << 48))
            alist += entry
        head = _nonresident_data(bytes([0x11, 4, 20, 0]), SIZE, SIZE + 4096, 0, 3)
        base = _parse(500, _record(500, [_file_name("big.vhdx"), _resident(0x20, bytes(alist)),
                                         head]))
        tail = _nonresident_data(bytes([0x11, 4, 60, 0]), 0, 0, 4, 2240)
        ext = _parse(901, _record(901, [tail], base_ref=500 | (1 << 48)))
        return base, ext

    def _defaults(self, record):
        conn = self.db.connection
        return conn.execute("SELECT attribute_name, size FROM mft_data_attributes "
                            "WHERE record_number = ? AND data_type = 'Default'",
                            (record,)).fetchall()

    def test_a_fragmented_file_has_one_default_row_after_the_merge(self):
        base, ext = self._fragmented_file()
        self.db.bulk_insert_mft_records([base, ext])
        self.db.commit()
        M.merge_extension_records(self.db.connection, "C")
        self.db.commit()
        self.assertEqual(self._defaults(500), [("", SIZE)])
        self.assertEqual(self._defaults(901), [])

    def test_the_single_row_insert_skips_a_later_extent_too(self):
        _base, ext = self._fragmented_file()
        self.db.insert_mft_record(ext)
        self.db.commit()
        self.assertEqual(self._defaults(901), [])

    def test_record_3_lands_both_rows(self):
        self.db.bulk_insert_mft_records([volume_record()])
        self.db.commit()
        kinds = sorted(r[0] for r in self.db.connection.execute(
            "SELECT data_type FROM mft_data_attributes WHERE record_number = 3"))
        self.assertIn("Default", kinds)
        self.assertIn("VolumeName", kinds)


if __name__ == "__main__":
    unittest.main()

"""Round PR-B, P1: an IndexedDB row is one raw
LevelDB record, losslessly.

THE CASE: a server's projection_rejects grew by ~3.5 M rows a day from
2026-11-14, most of them browser_indexeddb_Browsers `duplicate_identity_in_run`
and `identical_row_in_run`. Browser_Claw writes `key = _printable(key)`
(Browser_Claw.py `_parse_chromium_indexeddb`), and `_printable` turns every
non-printable byte into "." and cuts at 2048 characters, so different raw
keys collapse: the KeyPrefix's index id (a data record, index 1, and its
exists-entry, index 2), number keys (2.0 and 3.0 differ in one byte that
prints as "."), UTF-16BE string keys. Every LevelDB version of a key, deletes
included, is written without its `seq`, and `_leveldb_parse_batch` gives
every entry of a WriteBatch the batch's base sequence instead of base + i.
On the four Brave stores copied for the investigation, 32,007 rows collapse
to 6,623 identities.

THE CONTRACT (PRB-TEST-CONTRACT.md, P1):

  * browser_indexeddb gains `index_id INTEGER` (the KeyPrefix's index id),
    `key_hex TEXT` (the whole raw LevelDB user key, lower-case hex, never
    cut) and `seq INTEGER` (the entry's own LevelDB sequence). `key` stays
    the printable display.
  * iter_leveldb yields each WriteBatch entry with base + its position in
    the batch (deletes count), as LevelDB numbers them.
  * Identity: source_path, origin, database_name, object_store, index_id,
    key, key_hex, seq. Every distinct raw record has its own identity; the
    same record read twice (a .log record a compaction also copied into an
    .ldb) is one identity, rows equal.
"""

import os
import shutil
import tempfile
import unittest

from Artifacts_Collectors.tests import prb_fixture as F

BC = F.BC
TABLE = "browser_indexeddb"


class _Parsed(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp(prefix="prb_idb_")
        users, prof = F.profile(cls.base)
        cls.store = F.indexeddb(prof)
        cls.out = os.path.join(cls.base, "out")
        cls.result = F.parse(users, cls.out)
        cls.rows = F.rows(cls.out, TABLE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)


class TestTheBatchSequence(unittest.TestCase):
    """iter_leveldb, the reader every LevelDB store goes through."""

    def test_each_entry_of_a_batch_has_its_own_seq(self):
        base = tempfile.mkdtemp(prefix="prb_seq_")
        try:
            ldb = F._mkdirs(os.path.join(base, "store"))
            F.write_log(os.path.join(ldb, "000003.log"), [
                (100, [("put", b"a", b"1"), ("put", b"b", b"2"), ("del", b"a"),
                       ("put", b"c", b"3")]),
                (500, [("put", b"a", b"4")]),
            ])
            got = [(k, d, s) for k, _v, d, s in BC.iter_leveldb(ldb)]
            self.assertEqual(got, [(b"a", 0, 100), (b"b", 0, 101), (b"a", 1, 102),
                                   (b"c", 0, 103), (b"a", 0, 500)],
                             "every entry of a WriteBatch got the batch's base sequence")
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_negative_a_table_keeps_the_seq_of_its_internal_key(self):
        """Passes by design: an .ldb's sequence is in each internal key."""
        base = tempfile.mkdtemp(prefix="prb_seq_")
        try:
            ldb = F._mkdirs(os.path.join(base, "store"))
            F.write_table(os.path.join(ldb, "000004.ldb"),
                          [(b"x", 41, False, b"v"), (b"y", 42, True, b"")])
            self.assertEqual(sorted((k, d, s) for k, _v, d, s in BC.iter_leveldb(ldb)),
                             [(b"x", 0, 41), (b"y", 1, 42)])
        finally:
            shutil.rmtree(base, ignore_errors=True)


class TestIndexedDbColumns(_Parsed):

    def test_the_three_columns_are_in_the_schema(self):
        schema = BC.TABLE_SCHEMAS[TABLE]
        for col, typ in F.NEW_COLUMNS[TABLE].items():
            self.assertIn("%s %s" % (col, typ), schema,
                          "TABLE_SCHEMAS[%r] must declare %s %s (a schema reader "
                          "reads the source)" % (TABLE, col, typ))
        self.assertEqual(set(F.NEW_COLUMNS[TABLE]) - set(F.columns(self.out, TABLE)), set())

    def test_key_hex_is_the_whole_raw_key(self):
        want = {r["key"].hex() for r in self.store["records"]}
        self.assertEqual({r.get("key_hex") for r in self.rows}, want)

    def test_key_stays_the_printable_display(self):
        for r in self.rows:
            self.assertEqual(r["key"], BC._printable(bytes.fromhex(r["key_hex"])))

    def test_index_id_is_the_key_prefixs(self):
        by_hex = {r["key"].hex(): r["index_id"] for r in self.store["records"]}
        for r in self.rows:
            self.assertEqual(r.get("index_id"), by_hex[r["key_hex"]], r["key_hex"])
        self.assertTrue({1, 2} <= {r["index_id"] for r in self.rows},
                        "a data record (1) and an exists-entry (2) are both kept")

    def test_each_row_has_its_entrys_own_seq(self):
        want = sorted((r["key"].hex(), r["seq"], r["is_deleted"]) for r in self.store["records"])
        got = sorted({(r["key_hex"], r["seq"], r["is_deleted"]) for r in self.rows})
        self.assertEqual(got, want)
        self.assertEqual(sorted({r["seq"] for r in self.rows}),
                         [10, 11, 100, 101, 102, 103, 104, 105, 200, 201])


class TestIndexedDbIdentity(_Parsed):

    def test_every_distinct_raw_record_has_its_own_identity(self):
        ident = F.IDENTITY[TABLE]
        self.assertEqual(len(F.identities(self.rows, ident)), len(self.store["records"]),
                         "today the 10 raw records of this store collapse")
        self.assertEqual(F.conflicting_identities(self.rows, ident), {},
                         "two different rows claim one identity (duplicate_identity_in_run)")

    def test_a_data_record_and_its_exists_entry_are_two(self):
        n2 = F.idb_number(2.0)
        data = (F.key_prefix(1, 1, F.DATA) + n2).hex()
        exists = (F.key_prefix(1, 1, F.EXISTS) + n2).hex()
        kinds = {r["index_id"] for r in self.rows if r.get("key_hex") in (data, exists)}
        self.assertEqual(kinds, {1, 2})

    def test_three_versions_of_one_key_are_three(self):
        """A put at 100, a later put at 200 (the record rewritten), and for
        3.0 a put at 102 and its delete at 201: every version kept apart."""
        key = (F.key_prefix(1, 1, F.DATA) + F.idb_number(2.0)).hex()
        versions = {(r["seq"], r["is_deleted"]) for r in self.rows if r.get("key_hex") == key}
        self.assertEqual(versions, {(100, 0), (200, 0)})
        gone = (F.key_prefix(1, 1, F.DATA) + F.idb_number(3.0)).hex()
        versions = {(r["seq"], r["is_deleted"]) for r in self.rows if r.get("key_hex") == gone}
        self.assertEqual(versions, {(102, 0), (201, 1)})

    def test_an_identical_repeat_is_still_one_identity(self):
        """The compaction copy (same key, same seq, same value) is the same
        record: one identity, every row of it equal (identical_row_in_run on
        the server, never duplicate_identity_in_run)."""
        key = (F.key_prefix(1, 1, F.DATA) + F.idb_number(2.0)).hex()
        twins = [r for r in self.rows if r.get("key_hex") == key and r.get("seq") == 100]
        self.assertGreaterEqual(len(twins), 1)
        self.assertEqual(len(F.identities(twins, F.IDENTITY[TABLE])), 1)
        self.assertEqual(F.conflicting_identities(twins, F.IDENTITY[TABLE]), {})

    def test_the_desktop_identity_index_covers_the_identity(self):
        """`_IDENTITY_INDEX` is the index a re-parse seeks through, and the
        one Sentinel's identity mirrors: it names the identity behind
        source_path."""
        self.assertEqual(set(BC._IDENTITY_INDEX[TABLE]),
                         set(F.IDENTITY[TABLE]) - {"source_path"})


class TestIndexedDbReparse(unittest.TestCase):

    def test_a_second_parse_adds_nothing(self):
        base = tempfile.mkdtemp(prefix="prb_idb2_")
        try:
            users, prof = F.profile(base)
            F.indexeddb(prof)
            out = os.path.join(base, "out")
            F.parse(users, out)
            first = F.count(out, TABLE)
            F.parse(users, out)
            self.assertEqual(F.count(out, TABLE), first)
            self.assertGreater(first, 0)
        finally:
            shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
